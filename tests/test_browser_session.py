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
    BrowserFetchResult,
    browser_fetch,
    browser_fetch_preferred,
    cdp_activation_lock,
    cdp_ready,
    cookies_for,
    invalidate,
    is_challenge_response,
    is_challenge_text,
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


def test_challenge_detection_prefers_structured_markers_over_broad_text():
    assert is_challenge_text(
        "<html><title>Just a moment...</title></html>", ""
    )
    assert is_challenge_text(
        "<title>Making sure you're not a bot!</title>"
        "<script src='/.within.website/x/cmd/anubis/static/main.mjs'></script>"
    )
    assert is_challenge_response(
        BrowserFetchResult(
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<title>V\xc3\xa9rification que vous n'\xc3\xaates pas un robot !</title>",
        )
    )
    assert is_challenge_response(
        BrowserFetchResult(
            status_code=200,
            headers={
                "content-type": "text/html",
                "cf-mitigated": "challenge",
            },
            content=b"<html><body>Please wait</body></html>",
        )
    )
    assert not is_challenge_text("Citroën annonce son plan de remboursement.")
    # A long article containing the words "just a moment" is not a challenge.
    long_article = (
        "<html><title>Le Temps — 20 mai 1929</title><body>"
        + "Citroën et General Motors. " * 300
        + "Just a moment, disait le banquier. </body></html>"
    )
    assert not is_challenge_text(long_article)
    assert is_challenge_text(
        "<html><body><script>window.location.href='/redirect_ABC123====/';"
        "</script><noscript>This website requires JS enabled and cookies"
        "</noscript></body></html>"
    )
    assert not is_challenge_response(
        BrowserFetchResult(
            status_code=200,
            headers={"content-type": "application/xml"},
            content=b"<results><item>Citroen</item></results>",
        )
    )


@pytest.mark.asyncio
async def test_browser_fetch_returns_challenge_without_marking_host_preferred(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIE_HOSTS", "archives.example.org")

    async def fake_page(host, url, *, headers=None, timeout_s=20.0):
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "text/html"},
            content=b"<title>V\xc3\xa9rification que vous n'\xc3\xaates pas un robot !</title>",
        )

    monkeypatch.setattr(browser_session, "_browser_fetch_page", fake_page)
    url = "https://archives.example.org/notice/42"
    result = await browser_fetch(url, data_path=tmp_path)

    assert result is not None and is_challenge_response(result)
    assert browser_fetch_preferred(url) is False


def test_page_info_ready_rejects_challenge_pages_and_accepts_redirects():
    info = {
        "state": "complete",
        "title": "Vérification que vous n'êtes pas un robot !",
        "href": "https://archives.example.org/notice/42",
        "text": "Vérification que vous n'êtes pas un robot !",
    }
    assert browser_session._page_info_ready(
        info, "archives.example.org"
    ) is False
    info["title"] = "Notice descriptive"
    info["text"] = "Notice descriptive — Archives"
    assert browser_session._page_info_ready(
        info, "archives.example.org"
    ) is True
    info["href"] = "https://www.archives.example.org/notice/42"
    assert browser_session._page_info_ready(
        info, "archives.example.org"
    ) is True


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
async def test_concurrent_cookies_for_share_one_harvest(tmp_path, monkeypatch):
    """Concurrent 403 retries must share the CDP harvest, not race the lock."""
    import asyncio

    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    harvested = {"n": 0}

    async def fake_harvest(host: str) -> BrowserCookieSession:
        harvested["n"] += 1
        await asyncio.sleep(0.05)
        return _session()

    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)
    url = "https://gallica.bnf.fr/page"
    sessions = await asyncio.gather(
        *(cookies_for(url, data_path=tmp_path) for _ in range(4))
    )
    assert harvested["n"] == 1
    assert all(session is sessions[0] and session is not None for session in sessions)
    assert browser_session._IN_FLIGHT == {}


@pytest.mark.asyncio
async def test_browser_fetch_marks_the_host_preferred_after_success(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    calls: list[tuple[str, str, dict | None]] = []

    async def fake_page(host, url, *, headers=None, timeout_s=20.0):
        calls.append((host, url, headers))
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "text/xml"},
            content=b"<ok/>",
        )

    monkeypatch.setattr(browser_session, "_browser_fetch_page", fake_page)
    url = "https://gallica.bnf.fr/SRU?operation=searchRetrieve"
    result = await browser_fetch(
        url, headers={"Accept": "application/xml"}, data_path=tmp_path
    )
    assert result is not None and result.text == "<ok/>"
    assert calls == [("gallica.bnf.fr", url, {"Accept": "application/xml"})]
    assert browser_fetch_preferred("https://gallica.bnf.fr/other") is True
    assert await browser_fetch("https://example.org/x", data_path=tmp_path) is None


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



@pytest.mark.asyncio
async def test_cookies_for_uses_explicit_data_path_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(other))
    configured = tmp_path / "configured"
    configured.mkdir()
    harvested: list[str] = []

    async def fake_harvest(host: str) -> BrowserCookieSession:
        harvested.append(host)
        return _session()

    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)
    url = "https://gallica.bnf.fr/page"
    async with cdp_activation_lock(configured, timeout_s=0.1):
        assert (
            await cookies_for(url, lease_timeout_s=0.05, data_path=configured)
            is None
        )
        assert harvested == []
    assert await cookies_for(url, data_path=configured) is not None
    assert harvested == ["gallica.bnf.fr"]


@pytest.mark.asyncio
async def test_cookies_for_degrades_when_lock_path_is_unwritable(monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", "/tmp/mnemosyne-unused")
    monkeypatch.setattr(
        browser_session.os,
        "open",
        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("ro")),
    )
    assert await cookies_for("https://gallica.bnf.fr/page") is None


@pytest.mark.asyncio
async def test_cookies_for_negative_caches_cdp_down(monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "1")
    calls = {"cdp": 0, "harvest": 0}

    async def cdp_down(timeout_s: float = 3.0) -> bool:
        calls["cdp"] += 1
        return False

    async def fake_harvest(host: str) -> BrowserCookieSession:
        calls["harvest"] += 1
        return _session()

    monkeypatch.setattr(browser_session, "cdp_ready", cdp_down)
    monkeypatch.setattr(browser_session, "_harvest", fake_harvest)
    url = "https://gallica.bnf.fr/page"
    assert await cookies_for(url) is None
    assert calls == {"cdp": 1, "harvest": 0}
    # Negative hit: CDP is not polled again until the TTL expires.
    assert await cookies_for(url) is None
    assert calls == {"cdp": 1, "harvest": 0}


@pytest.mark.asyncio
async def test_retry_without_cookie_does_not_invalidate_other_session(monkeypatch):
    calls: list[str] = []

    async def no_session(url, **kwargs):
        return None

    monkeypatch.setattr(browser_session, "cookies_for", no_session)
    monkeypatch.setattr(
        browser_session,
        "invalidate",
        lambda url: calls.append(url),
    )
    seen: list[BrowserCookieSession | None] = []

    async def request_fn(session):
        seen.append(session)
        return _Response(403)

    result = await with_cookie_retry(
        "https://gallica.bnf.fr/page", request_fn, retry_without_cookie=True
    )
    assert result.status_code == 403
    assert len(seen) == 2 and seen[0] is None and seen[1] is None
    assert calls == []


@pytest.mark.asyncio
async def test_with_cookie_retry_threads_data_path_to_cookies_for(tmp_path, monkeypatch):
    seen: dict = {}

    async def fake_cookies(url, **kwargs):
        seen.update(kwargs)
        return _session()

    monkeypatch.setattr(browser_session, "cookies_for", fake_cookies)
    calls = {"n": 0}

    async def request_fn(session):
        calls["n"] += 1
        return _Response(403 if calls["n"] == 1 else 200)

    result = await with_cookie_retry(
        "https://gallica.bnf.fr/page", request_fn, data_path=tmp_path
    )
    assert result.status_code == 200
    assert seen.get("data_path") == tmp_path


@pytest.mark.asyncio
async def test_cdp_activation_lock_releases_on_exception_and_cancellation(tmp_path):
    with pytest.raises(RuntimeError, match="boom"):
        async with cdp_activation_lock(tmp_path, timeout_s=0.05):
            raise RuntimeError("boom")
    async with cdp_activation_lock(tmp_path, timeout_s=0.05):
        pass

    import asyncio

    acquired = False

    async def waiter():
        nonlocal acquired
        async with cdp_activation_lock(tmp_path, timeout_s=None):
            acquired = True

    async with cdp_activation_lock(tmp_path, timeout_s=0.05):
        task = asyncio.create_task(waiter())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with cdp_activation_lock(tmp_path, timeout_s=0.05):
        pass
    assert acquired is False


def _run_supervisor_script(script: str, env: dict, until, timeout_s: float = 5.0):
    proc = subprocess.Popen(
        ["bash", str(script)],
        env={**os.environ, **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if until():
                break
            time.sleep(0.05)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    return proc


def test_chrome_supervisor_rotates_log_while_chrome_runs(tmp_path):
    root = Path(__file__).resolve().parents[1]
    supervisor = root / "docker" / "chrome-supervisor.sh"
    profile = tmp_path / "profile"
    profile.mkdir()
    fake_chrome = tmp_path / "fake-chrome"
    fake_chrome.write_text(
        "#!/usr/bin/env bash\n"
        "while true; do\n"
        "  printf '%0500d' 1\n"
        "  sleep 0.02\n"
        "done\n",
        encoding="utf-8",
    )
    fake_chrome.chmod(fake_chrome.stat().st_mode | stat.S_IXUSR)
    log_file = tmp_path / "chrome.log"
    env = {
        "CHROME_BIN": str(fake_chrome),
        "CHROME_PROFILE_DIR": str(profile),
        "CHROME_LOG": str(log_file),
        "CHROME_LOG_MAX_BYTES": "300",
        "CHROME_LOG_ROTATE_INTERVAL": "0.05",
        "CHROME_RESTART_DELAY": "0.05",
    }
    _run_supervisor_script(
        supervisor,
        env,
        lambda: log_file.exists() and log_file.stat().st_size >= 4000,
        timeout_s=2.0,
    )
    assert log_file.exists()
    assert log_file.stat().st_size <= 2500


def test_entrypoint_does_not_keep_unused_supervisor_pid():
    root = Path(__file__).resolve().parents[1]
    text = (root / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "CHROME_SUPERVISOR_PID" not in text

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
