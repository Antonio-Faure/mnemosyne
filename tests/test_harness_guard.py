"""One canonical click path: the harness guard refuses redundant/parallel clicks,
fails closed when a required helper is missing, and records capture paths."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("stirrup")
pytest.importorskip("openai")

from mnemosyne.agents.browser_agent import _HARNESS_GUARD  # noqa: E402

_REQUIRED_HELPERS = (
    "click_at_xy",
    "js",
    "cdp",
    "capture_screenshot",
    "goto_url",
    "wait_for_load",
)


@pytest.fixture(autouse=True)
def _clean_guard_env(monkeypatch):
    monkeypatch.delenv("MNEMOSYNE_CLICK_STATE", raising=False)
    monkeypatch.delenv("MNEMOSYNE_SCREENSHOT_STATE", raising=False)


def _new_calls() -> dict:
    return {"click": 0, "js": 0, "cdp": 0, "capture": 0, "goto": 0, "wait": 0}


def _helpers_ns(calls: dict) -> dict:
    def click_at_xy(x, y, button="left", clicks=1):
        calls["click"] += 1
        return "clicked"

    def js(expression, target_id=None):
        calls["js"] += 1
        return "js"

    def cdp(method, *args, **kwargs):
        calls["cdp"] += 1
        return "cdp"

    def capture_screenshot(*args, **kwargs):
        calls["capture"] += 1
        return "shot.png"

    def goto_url(url):
        calls["goto"] += 1
        return ("goto", url)

    def wait_for_load(timeout=15.0):
        calls["wait"] += 1
        return "loaded"

    return {
        "click_at_xy": click_at_xy,
        "js": js,
        "cdp": cdp,
        "capture_screenshot": capture_screenshot,
        "goto_url": goto_url,
        "wait_for_load": wait_for_load,
    }


def _env(*, overrides: dict | None = None) -> tuple[dict, dict]:
    calls = _new_calls()
    ns = _helpers_ns(calls)
    if overrides:
        ns.update(overrides)
    exec(_HARNESS_GUARD, ns)  # noqa: S102 - execute the guard exactly as shipped
    return ns, calls


def test_first_click_passes():
    ns, calls = _env()
    assert ns["click_at_xy"](100, 200) == "clicked"
    assert calls["click"] == 1


def test_repeat_click_same_spot_is_refused():
    ns, _ = _env()
    ns["click_at_xy"](100, 200)
    with pytest.raises(RuntimeError, match="double clic"):
        ns["click_at_xy"](101, 199)


def test_click_elsewhere_is_allowed():
    ns, calls = _env()
    ns["click_at_xy"](100, 200)
    ns["click_at_xy"](400, 700)
    assert calls["click"] == 2


def test_js_can_read_but_not_submit():
    ns, _ = _env()
    assert ns["js"]("document.title") == "js"
    with pytest.raises(RuntimeError, match=r"js\(\) interdit"):
        ns["js"]("document.querySelector('button').click()")
    with pytest.raises(RuntimeError):
        ns["js"]("form.requestSubmit()")
    with pytest.raises(RuntimeError):
        ns["js"]("el.dispatchEvent(new MouseEvent('click'))")


def test_cdp_can_observe_but_not_click():
    ns, _ = _env()
    assert ns["cdp"]("Runtime.evaluate", expression="1") == "cdp"
    with pytest.raises(RuntimeError, match=r"cdp\(\) interdit"):
        ns["cdp"]("Input.dispatchMouseEvent", type="mousePressed")


def test_goto_url_settles_the_page():
    ns, calls = _env()
    assert ns["goto_url"]("https://example.org") == ("goto", "https://example.org")
    assert calls["goto"] == 1
    assert calls["wait"] == 1


@pytest.mark.parametrize("name", _REQUIRED_HELPERS)
def test_missing_required_helper_fails_closed(name):
    calls = _new_calls()
    ns = _helpers_ns(calls)
    ns.pop(name)
    with pytest.raises(RuntimeError) as exc:
        exec(_HARNESS_GUARD, ns)  # noqa: S102
    assert name in str(exc.value)


def test_clicks_persist_across_harness_processes(tmp_path, monkeypatch):
    """Each snippet runs in a fresh process: the state file carries the guard."""
    monkeypatch.setenv("MNEMOSYNE_CLICK_STATE", str(tmp_path / "clicks.json"))
    first, _ = _env()
    first["click_at_xy"](100, 200)

    second, _ = _env()  # fresh namespace = fresh harness process
    with pytest.raises(RuntimeError, match="double clic"):
        second["click_at_xy"](101, 199)


def test_click_state_records_wall_clock_timestamp(tmp_path, monkeypatch):
    state = tmp_path / "clicks.json"
    monkeypatch.setenv("MNEMOSYNE_CLICK_STATE", str(state))
    before = time.time()
    ns, _ = _env()
    ns["click_at_xy"](100, 200)
    after = time.time()

    entries = json.loads(state.read_text(encoding="utf-8"))
    assert len(entries) == 1
    px, py, ts = entries[0]
    assert (px, py) == (100.0, 200.0)
    assert before - 1.0 <= ts <= after + 1.0
    assert ts > 1_000_000_000  # time.time(), never monotonic


@pytest.mark.parametrize("offset_s", [-30.0, 30.0])
def test_stale_or_future_timestamp_does_not_block(tmp_path, monkeypatch, offset_s):
    state = tmp_path / "clicks.json"
    monkeypatch.setenv("MNEMOSYNE_CLICK_STATE", str(state))
    state.write_text(
        json.dumps([[100.0, 200.0, time.time() + offset_s]]), encoding="utf-8"
    )
    ns, calls = _env()
    ns["click_at_xy"](100, 200)
    assert calls["click"] == 1


def test_click_state_drops_stale_and_future_entries(tmp_path, monkeypatch):
    state = tmp_path / "clicks.json"
    monkeypatch.setenv("MNEMOSYNE_CLICK_STATE", str(state))
    now = time.time()
    state.write_text(
        json.dumps([[50, 50, now - 30.0], [60, 60, now + 30.0]]), encoding="utf-8"
    )
    ns, calls = _env()
    ns["click_at_xy"](100, 200)
    assert calls["click"] == 1
    entries = json.loads(state.read_text(encoding="utf-8"))
    assert len(entries) == 1
    assert entries[0][:2] == [100.0, 200.0]


@pytest.mark.parametrize("kind", ["str", "path", "dict"])
def test_capture_screenshot_records_resolved_path_and_preserves_return(
    tmp_path, monkeypatch, kind
):
    marker = tmp_path / "shot.marker"
    monkeypatch.setenv("MNEMOSYNE_SCREENSHOT_STATE", str(marker))
    monkeypatch.chdir(tmp_path)
    raw = "nested/shot.png"
    returns = {
        "str": raw,
        "path": Path(raw),
        "dict": {"path": raw},
    }
    expected = returns[kind]
    ns, _ = _env(overrides={"capture_screenshot": lambda *a, **k: expected})

    result = ns["capture_screenshot"](raw, max_dim=1800)

    assert result is expected
    assert marker.read_text(encoding="utf-8").strip() == os.path.realpath(
        tmp_path / raw
    )


def test_capture_screenshot_without_marker_still_returns():
    ns, calls = _env()
    assert ns["capture_screenshot"]("shot.png") == "shot.png"
    assert calls["capture"] == 1
