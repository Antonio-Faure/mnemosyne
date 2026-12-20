"""Single Chrome/CDP session layer: readiness, activation lock, cookie cache and
shared 403 retry, plus the supervised Chrome shell script."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from mnemosyne.browser import session as browser_session
from mnemosyne.browser.session import (
    BrowserCookieSession,
    cdp_activation_lock,
    cdp_ready,
    cookies_for,
    invalidate,
    with_cookie_retry,
)

# conftest stubs browser_session.cdp_ready to True for the whole suite; these
# tests exercise the real implementation through the imported function object.
_REAL_CDP_READY = cdp_ready


def _session() -> BrowserCookieSession:
    return BrowserCookieSession(
        host="gallica.bnf.fr",
        user_agent="Chrome-test",
        cookies={"cf_clearance": "token"},
        fetched_at=0.0,
    )


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


@pytest.mark.asyncio
async def test_cdp_ready_true_uses_version_endpoint_without_env_proxy(monkeypatch):
    seen: dict = {}
    urls: list[str] = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json={"Browser": "Chrome/1"}, request=request)

    def factory(*args, **kwargs):
        seen.update(kwargs)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(browser_session.httpx, "AsyncClient", factory)
    assert await _REAL_CDP_READY(timeout_s=1.5) is True
    assert seen["trust_env"] is False
    assert seen["timeout"] == 1.5
    assert urls and urls[0].endswith("/json/version")


@pytest.mark.asyncio
async def test_cdp_ready_is_false_when_cdp_refuses_or_is_down(monkeypatch):
    real_client = httpx.AsyncClient

    def refusing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(refusing)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(browser_session.httpx, "AsyncClient", factory)
    assert await _REAL_CDP_READY(timeout_s=0.5) is False

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def down_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(down)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(browser_session.httpx, "AsyncClient", down_factory)
    assert await _REAL_CDP_READY(timeout_s=0.5) is False


@pytest.mark.asyncio
async def test_cdp_lock_busy_skips_cdp_and_harvests_once_released(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path))
    harvested: list[str] = []

    async def fake_harvest(host: str) -> BrowserCookieSession:
        harvested.append(host)
        return _session()

    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)

    async with cdp_activation_lock(tmp_path):
        assert (
            await cookies_for("https://gallica.bnf.fr/page", lease_timeout_s=0.05)
            is None
        )
        assert harvested == [], "busy lock must return None without touching CDP"

    session = await cookies_for("https://gallica.bnf.fr/page")
    assert session is not None and session.cookies == {"cf_clearance": "token"}
    assert harvested == ["gallica.bnf.fr"]

    # positive cache: a second lookup does not harvest again
    assert await cookies_for("https://gallica.bnf.fr/other") is session
    assert harvested == ["gallica.bnf.fr"]


@pytest.mark.asyncio
async def test_cdp_activation_lock_is_exclusive_in_process_and_across_processes(tmp_path):
    lock_file = tmp_path / ".browser-cdp.lock"
    script = (
        "import fcntl, sys\n"
        "f = open(sys.argv[1], 'a+')\n"
        "try:\n"
        "    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "except BlockingIOError:\n"
        "    sys.exit(3)\n"
        "sys.exit(0)\n"
    )

    async def try_take(timeout: float) -> bool:
        try:
            async with cdp_activation_lock(tmp_path, timeout_s=timeout):
                return True
        except TimeoutError:
            return False

    async with cdp_activation_lock(tmp_path, timeout_s=0.1):
        assert lock_file.exists()
        assert await try_take(0.05) is False
        blocked = subprocess.run(
            [sys.executable, "-c", script, str(lock_file)],
            capture_output=True,
            timeout=5,
        )
        assert blocked.returncode == 3

    assert await try_take(0.05) is True
    freed = subprocess.run(
        [sys.executable, "-c", script, str(lock_file)],
        capture_output=True,
        timeout=5,
    )
    assert freed.returncode == 0


@pytest.mark.asyncio
async def test_invalidate_and_clear_force_fresh_harvest(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path))
    harvested = {"n": 0}

    async def fake_harvest(host: str) -> BrowserCookieSession:
        harvested["n"] += 1
        return _session()

    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)
    url = "https://gallica.bnf.fr/page"

    assert await cookies_for(url) is not None
    assert harvested["n"] == 1
    invalidate(url)
    assert await cookies_for(url) is not None
    assert harvested["n"] == 2
    browser_session.clear()
    assert await cookies_for(url) is not None
    assert harvested["n"] == 3
    assert await cookies_for(url, force=True) is not None
    assert harvested["n"] == 4


@pytest.mark.asyncio
async def test_with_cookie_retry_retries_once_then_invalidates_on_second_403(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path))
    harvested = {"n": 0}

    async def fake_harvest(host: str) -> BrowserCookieSession:
        harvested["n"] += 1
        return _session()

    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)
    url = "https://gallica.bnf.fr/page"
    assert await cookies_for(url) is not None  # populate the cache
    assert harvested["n"] == 1

    seen: list[BrowserCookieSession | None] = []

    async def request_fn(session):
        seen.append(session)
        return _Response(403)

    result = await with_cookie_retry(url, request_fn)
    assert result.status_code == 403
    assert len(seen) == 2
    assert seen[0] is None and seen[1] is not None
    assert seen[1].cookies == {"cf_clearance": "token"}
    # second 403 invalidated the cached session: next harvest is fresh
    assert await cookies_for(url) is not None
    assert harvested["n"] == 2


@pytest.mark.asyncio
async def test_with_cookie_retry_returns_success_and_respects_custom_predicate(
    monkeypatch,
):
    seen: list[BrowserCookieSession | None] = []

    async def fake_cookies_for(url, *, force=False, lease_timeout_s=0.5):
        return _session()

    monkeypatch.setattr(browser_session, "cookies_for", fake_cookies_for)

    async def request_fn(session):
        seen.append(session)
        return _Response(403 if len(seen) == 1 else 200)

    result = await with_cookie_retry("https://gallica.bnf.fr/page", request_fn)
    assert result.status_code == 200
    assert len(seen) == 2 and seen[0] is None and seen[1] is not None

    seen.clear()

    async def custom_fn(session):
        seen.append(session)
        return {"blocked": len(seen) == 1}

    result = await with_cookie_retry(
        "https://gallica.bnf.fr/page",
        custom_fn,
        is_403=lambda item: bool(item.get("blocked")),
    )
    assert result == {"blocked": False}
    assert len(seen) == 2 and seen[0] is None and seen[1] is not None


def test_chrome_supervisor_script_restarts_and_cleans_locks(tmp_path):
    root = Path(__file__).resolve().parents[1]
    supervisor = root / "docker" / "chrome-supervisor.sh"
    entrypoint = root / "docker" / "entrypoint.sh"

    for script in (supervisor, entrypoint):
        checked = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True, timeout=5
        )
        assert checked.returncode == 0, checked.stderr

    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "SingletonLock").write_text("stale", encoding="utf-8")
    count_file = tmp_path / "starts.log"
    fake_chrome = tmp_path / "fake-chrome"
    fake_chrome.write_text(
        "#!/usr/bin/env bash\n"
        'if [ -e "$CHROME_PROFILE_DIR/SingletonLock" ]; then\n'
        '    echo dirty >> "$FAKE_CHROME_COUNT"\n'
        "else\n"
        '    echo start >> "$FAKE_CHROME_COUNT"\n'
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_chrome.chmod(fake_chrome.stat().st_mode | stat.S_IXUSR)
    log_file = tmp_path / "chrome.log"
    env = {
        **os.environ,
        "CHROME_BIN": str(fake_chrome),
        "CHROME_PROFILE_DIR": str(profile),
        "CHROME_LOG": str(log_file),
        "CHROME_RESTART_DELAY": "0.05",
        "CHROME_LOG_MAX_BYTES": "200",
        "FAKE_CHROME_COUNT": str(count_file),
    }
    proc = subprocess.Popen(
        ["bash", str(supervisor)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5.0
        lines: list[str] = []
        while time.monotonic() < deadline:
            if count_file.exists():
                lines = count_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2:
                    break
            time.sleep(0.05)
        assert len(lines) >= 2, f"supervisor did not restart Chrome: {lines!r}"
        assert all(line == "start" for line in lines), lines
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)

    assert log_file.exists()
    assert log_file.stat().st_size <= 400
