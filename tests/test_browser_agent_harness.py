"""Browser-agent harness hardening: env allowlist, task-scoped click state,
screenshot marker attachment and battery adaptation."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import re
import time
from pathlib import Path

import pytest

pytest.importorskip("stirrup")
pytest.importorskip("openai")

from mnemosyne.agents import browser_agent  # noqa: E402
from mnemosyne.agents.browser_agent import (  # noqa: E402
    _HARNESS_ENV_ALLOWED,
    _HARNESS_GUARD,
    BrowserAgentToolProvider,
    BrowserCodeParams,
    _harness_env,
)
from mnemosyne.agents.mailbox import Mailbox  # noqa: E402
from mnemosyne.db import Database  # noqa: E402

_REQUIRED_ENV = {
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "DISPLAY",
    "TMPDIR",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "PYTHONPATH",
    "VIRTUAL_ENV",
    "BU_CDP_URL",
    "BH_HOME",
    "CHROME_PROFILE_DIR",
    "MNEMOSYNE_CLICK_STATE",
    "MNEMOSYNE_SCREENSHOT_STATE",
}

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

_SECRET_ENV = {
    "OPENCODE_API_KEY": "sk-opencode-secret",
    "MNEMOSYNE_VAULT_KEY": "vault-secret",
    "OPENROUTER_API_KEY": "sk-openrouter-secret",
    "GITHUB_TOKEN": "ghp-secret",
    "TELEGRAM_BOT_TOKEN": "telegram-secret",
    "MNEMOSYNE_EMAIL_PASSWORD": "app-password",
    "AWS_SECRET_ACCESS_KEY": "aws-secret",
}


def _provider(config, db, task_id=None):
    return BrowserAgentToolProvider(config, Mailbox(db), task_id=task_id)


def _browser_tool(provider):
    return {tool.name: tool for tool in provider._tools()}["browser"]


def _exec_guard(click_state: Path):
    calls = {"click": 0}

    def click_at_xy(x, y, button="left", clicks=1):
        calls["click"] += 1
        return "clicked"

    ns = {
        "click_at_xy": click_at_xy,
        "js": lambda expression, target_id=None: "js",
        "cdp": lambda method, *args, **kwargs: "cdp",
        "capture_screenshot": lambda *args, **kwargs: "shot.png",
        "goto_url": lambda url: "goto",
        "wait_for_load": lambda timeout=15.0: "loaded",
    }
    old = os.environ.get("MNEMOSYNE_CLICK_STATE")
    os.environ["MNEMOSYNE_CLICK_STATE"] = str(click_state)
    try:
        exec(_HARNESS_GUARD, ns)  # noqa: S102
    finally:
        if old is None:
            os.environ.pop("MNEMOSYNE_CLICK_STATE", None)
        else:
            os.environ["MNEMOSYNE_CLICK_STATE"] = old
    return ns, calls


def test_harness_env_allowlist_excludes_secrets_and_keeps_expected(monkeypatch):
    for name in _REQUIRED_ENV:
        monkeypatch.setenv(name, f"value-{name.lower()}")
    for name, value in _SECRET_ENV.items():
        monkeypatch.setenv(name, value)

    env = _harness_env()

    assert _REQUIRED_ENV <= set(_HARNESS_ENV_ALLOWED)
    assert _REQUIRED_ENV <= set(env)
    for name in _REQUIRED_ENV:
        assert env[name] == f"value-{name.lower()}"
    assert set(env) <= set(_HARNESS_ENV_ALLOWED)
    for secret in _SECRET_ENV:
        assert secret not in env
    assert not any(
        re.search(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", key, re.I)
        for key in env
    )


def test_run_harness_uses_allowlist_and_clears_screenshot_marker(config, monkeypatch):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        provider.screenshot_state.write_text("/stale/shot.png", encoding="utf-8")
        seen: dict = {}

        class _Result:
            stdout = "ok"
            stderr = ""

        def fake_run(cmd, **kwargs):
            seen["env"] = kwargs["env"]
            seen["marker_existed"] = provider.screenshot_state.exists()
            return _Result()

        monkeypatch.setenv("OPENCODE_API_KEY", "super-secret")
        monkeypatch.setenv("MNEMOSYNE_VAULT_KEY", "vault-secret")
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        monkeypatch.setattr(browser_agent.subprocess, "run", fake_run)

        assert provider._run_harness("print(1)") == "ok"
    finally:
        db.close()

    env = seen["env"]
    assert "OPENCODE_API_KEY" not in env
    assert "MNEMOSYNE_VAULT_KEY" not in env
    assert env["MNEMOSYNE_CLICK_STATE"] == str(provider.click_state)
    marker = Path(env["MNEMOSYNE_SCREENSHOT_STATE"])
    assert marker.parent == provider.screenshot_state.parent
    assert marker != provider.screenshot_state
    assert marker.name.startswith("screenshots-") and marker.suffix == ".txt"
    assert set(env) <= set(_HARNESS_ENV_ALLOWED)
    assert seen["marker_existed"] is False


def test_click_state_is_scoped_per_task_and_absent_is_none(config):
    db = Database(config.db_file())
    try:
        task1 = db.enqueue_task("browser", "mission 1")
        task2 = db.enqueue_task("browser", "mission 2")
        provider1 = _provider(config, db, task_id=task1)
        provider2 = _provider(config, db, task_id=task2)
        provider_none = _provider(config, db, task_id=None)

        assert provider1.click_state.name == f"clicks-{task1}.json"
        assert provider2.click_state.name == f"clicks-{task2}.json"
        assert provider_none.click_state.name == "clicks-none.json"
        assert provider1.click_state != provider2.click_state
        assert provider1.click_state.parent == (
            Path(config.data_path) / "agent-workspace"
        )

        provider1.click_state.write_text(
            json.dumps([[100.0, 200.0, time.time()]]), encoding="utf-8"
        )
        # another task's state file never blocks this task
        other, other_calls = _exec_guard(provider2.click_state)
        other["click_at_xy"](100, 200)
        assert other_calls["click"] == 1
        # the task's own recent click still blocks
        own, _ = _exec_guard(provider1.click_state)
        with pytest.raises(RuntimeError, match="double clic"):
            own["click_at_xy"](101, 199)
    finally:
        db.close()


def test_screenshot_marker_attaches_image_then_consumes(config, monkeypatch, tmp_path):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        config.agents.force_vision = False
        png = _PNG
        shot = tmp_path / "shot.png"
        shot.write_bytes(png)

        def fake_run(code):
            provider.screenshot_state.write_text(str(shot), encoding="utf-8")
            return "captured"

        monkeypatch.setattr(provider, "_run_harness", fake_run)
        tool = _browser_tool(provider)
        result = asyncio.run(tool.executor(BrowserCodeParams(code="capture_screenshot()")))

        assert isinstance(result.content, list)
        assert result.content[0] == "captured"
        assert result.content[1].data == png
        assert not provider.screenshot_state.exists()
        assert not shot.exists()

        # consumed: the next step never re-attaches the previous PNG
        monkeypatch.setattr(provider, "_run_harness", lambda code: "plain")
        second = asyncio.run(tool.executor(BrowserCodeParams(code="pass")))
        assert second.content == "plain"
    finally:
        db.close()


def test_screenshot_marker_missing_file_is_consumed_without_attach(
    config, monkeypatch, tmp_path
):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        config.agents.force_vision = False
        missing = tmp_path / "gone.png"

        def fake_run(code):
            provider.screenshot_state.write_text(str(missing), encoding="utf-8")
            return "captured"

        monkeypatch.setattr(provider, "_run_harness", fake_run)
        result = asyncio.run(
            _browser_tool(provider).executor(BrowserCodeParams(code="capture_screenshot()"))
        )

        assert result.content == "captured"
        assert not provider.screenshot_state.exists()
    finally:
        db.close()


def test_force_vision_fallback_uses_the_same_marker(config, monkeypatch, tmp_path):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        config.agents.force_vision = True
        png = _PNG
        shot = tmp_path / "forced.png"
        calls: list[str] = []

        def fake_run(code):
            calls.append(code)
            if len(calls) == 2:
                shot.write_bytes(png)
                provider.screenshot_state.write_text(str(shot), encoding="utf-8")
                return "forced"
            return "first"

        monkeypatch.setattr(provider, "_run_harness", fake_run)
        result = asyncio.run(
            _browser_tool(provider).executor(BrowserCodeParams(code="pass"))
        )

        assert len(calls) == 2
        assert _HARNESS_GUARD in calls[1]
        assert "capture_screenshot" in calls[1]
        assert result.content[0] == "first"
        assert result.content[1].data == png
        assert not provider.screenshot_state.exists()
        assert not shot.exists()
    finally:
        db.close()


def test_battery_guard_scenario_runs_with_fail_closed_guard(capsys):
    path = Path(__file__).resolve().parents[1] / "scripts" / "battery.py"
    spec = importlib.util.spec_from_file_location("battery_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    module.scenario_guard_double_click()

    output = capsys.readouterr().out
    assert "SCENARIO guard_double_click: OK" in output
    source = path.read_text(encoding="utf-8")
    assert "_fresh_screenshot" not in source
    assert "screenshot_state" in source or "_consume_screenshot" in source


def test_screenshot_marker_rejects_bad_encoding_non_png_and_oversized(
    config, monkeypatch, tmp_path
):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        provider.screenshot_state.write_bytes(b"\xff\xfe\x00")
        assert provider._consume_screenshot() is None
        assert not provider.screenshot_state.exists()

        bad = tmp_path / "bad.png"
        bad.write_bytes(b"not a png")
        provider.screenshot_state.write_text(str(bad), encoding="utf-8")
        assert provider._consume_screenshot() is None
        assert not provider.screenshot_state.exists()

        monkeypatch.setattr(browser_agent, "_MAX_SCREENSHOT_BYTES", 16)
        big = tmp_path / "big.png"
        big.write_bytes(_PNG + b"padding")
        provider.screenshot_state.write_text(str(big), encoding="utf-8")
        assert provider._consume_screenshot() is None
        monkeypatch.setattr(browser_agent, "_MAX_SCREENSHOT_BYTES", 1024)

        ok = tmp_path / "ok.png"
        ok.write_bytes(_PNG)
        provider.screenshot_state.write_text(str(ok), encoding="utf-8")
        assert provider._consume_screenshot() == ok.resolve()
    finally:
        db.close()


def test_provider_prunes_old_click_and_screenshot_state(config):
    workspace = Path(config.data_path) / "agent-workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    old_click = workspace / "clicks-1.json"
    old_shot = workspace / "screenshots-1.txt"
    recent = workspace / "clicks-2.json"
    for path in (old_click, old_shot, recent):
        path.write_text("[]", encoding="utf-8")
    old_ts = time.time() - 8 * 86400
    os.utime(old_click, (old_ts, old_ts))
    os.utime(old_shot, (old_ts, old_ts))
    db = Database(config.db_file())
    try:
        _provider(config, db, task_id=3)
        assert not old_click.exists()
        assert not old_shot.exists()
        assert recent.exists()
    finally:
        db.close()


def test_run_harness_uses_unique_screenshot_marker_per_run(config, monkeypatch):
    db = Database(config.db_file())
    try:
        provider = _provider(config, db)
        seen: list[str] = []

        class _Result:
            stdout = "ok"
            stderr = ""

        def fake_run(cmd, **kwargs):
            seen.append(kwargs["env"]["MNEMOSYNE_SCREENSHOT_STATE"])
            return _Result()

        monkeypatch.setattr(browser_agent.subprocess, "run", fake_run)
        assert provider._run_harness("print(1)") == "ok"
        assert provider._run_harness("print(2)") == "ok"
        assert len(seen) == 2
        assert seen[0] != seen[1]
        assert all(Path(path).name.startswith("screenshots-") for path in seen)
        assert all(Path(path) != provider.screenshot_state for path in seen)
    finally:
        db.close()
