"""Session end uses Stirrup's native `finish` (plus `finish_source` on source missions).

Our first `task_done` was an ordinary tool, so Stirrup never saw a finish signal
and sessions kept running (the model called it ten times in a row on the Gallica
treasure hunt). The native `finish` tool is injected by Stirrup itself; nothing
of ours may shadow it, and the instructions must name it. Source missions get
`finish_source` as a second finish tool only when their payload asks for it.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("stirrup")
pytest.importorskip("openai")

from mnemosyne.agents.browser_agent import (  # noqa: E402
    BeginEmailSendParams,
    BrowserAgentToolProvider,
    DraftEmailParams,
    MarkEmailSendFailedParams,
    RecordEmailSentParams,
    RequestEmailApprovalParams,
)
from mnemosyne.agents.mailbox import Mailbox  # noqa: E402
from mnemosyne.agents.source_mission import (  # noqa: E402
    FinishSourceParams,
    mission_finish_tools,
)
from mnemosyne.db import Database  # noqa: E402
from mnemosyne.dev.tools import DevToolProvider  # noqa: E402


def test_coder_has_no_homemade_finish_tool(config, tmp_path):
    provider = DevToolProvider(tmp_path, config.dev, None)
    names = {t.name for t in provider._tools()}
    assert "task_done" not in names
    assert "ask_operator" not in names
    assert "finish_source" not in names
    assert not hasattr(provider, "finish_tool")
    assert provider.ask_operator_tool().name == "ask_operator"


def test_browser_has_no_homemade_finish_tool(config):
    db = Database(config.db_file())
    try:
        provider = BrowserAgentToolProvider(config, Mailbox(db))
        names = {t.name for t in provider._tools()}
        assert "task_done" not in names
        assert "ask_operator" not in names
        assert "wait_for_email" not in names
        assert "request_email_approval" not in names
        assert "finish_source" not in names
        assert not hasattr(provider, "finish_tool")
        assert provider.ask_operator_tool().name == "ask_operator"
        assert provider.wait_for_email_tool().name == "wait_for_email"
        approval_tool = provider.request_email_approval_tool()
        assert approval_tool.name == "request_email_approval"
        assert approval_tool.parameters is RequestEmailApprovalParams
        tools = {t.name: t for t in provider._tools()}
        assert tools["draft_email"].parameters is DraftEmailParams
        assert tools["begin_email_send"].parameters is BeginEmailSendParams
        assert tools["record_email_sent"].parameters is RecordEmailSentParams
        assert tools["mark_email_send_failed"].parameters is MarkEmailSendFailedParams
    finally:
        db.close()


def test_prompts_name_the_native_finish_tool():
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    for name in ("coder.md", "browser.md"):
        text = (repo / "agents" / name).read_text(encoding="utf-8")
        assert "finish(reason" in text, f"{name} does not document finish()"
        assert "task_done" not in text, f"{name} still mentions task_done"


def test_resolver_wait_for_sources_and_ask_operator_are_finish_tools(config):
    """The resolver stops cleanly for sources and parks its operator question."""
    from stirrup import Agent
    from stirrup.tools.finish import SIMPLE_FINISH_TOOL

    from mnemosyne.operator.models import AskOperatorParams
    from mnemosyne.resolver.agent import ResolverToolProvider

    class FakeClient:
        context_window_tokens = 100_000

    db = Database(config.db_file())
    try:
        task = db.enqueue_task("resolver", "wait for a source")
        db.set_task_status(task, "running", agent="resolver")
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task)
        names = {tool.name for tool in provider._tools()}
        assert "wait_for_sources" not in names
        assert "ask_operator" not in names
        ask_tool = provider.ask_operator_tool()
        assert ask_tool.name == "ask_operator"
        assert ask_tool.parameters is AskOperatorParams
        agent = Agent(
            client=FakeClient(),
            name="resolver_finish_test",
            tools=[],
            finish_tool=[
                SIMPLE_FINISH_TOOL,
                provider.wait_for_sources_tool(),
                ask_tool,
            ],
        )
        assert set(agent.finish_tools) == {
            "finish",
            "wait_for_sources",
            "ask_operator",
        }
    finally:
        db.close()


def test_runtime_prompts_require_french():
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    for name in ("resolver.md", "coder.md", "browser.md"):
        text = (repo / "agents" / name).read_text(encoding="utf-8")
        assert "LANGUE — FRANÇAIS" in text, f"{name} lacks the French directive"
        assert "français" in text
        assert "TU ANNONCES CE QUE TU FAIS" in text, f"{name} lacks the status directive"
        assert "**Maintenant**" in text
        assert "**Ensuite**" in text


def test_mission_finish_tools_only_for_source_missions(config):
    from stirrup.tools.finish import SIMPLE_FINISH_TOOL

    db = Database(config.db_file())
    try:
        ordinary = db.enqueue_task("coder", "mission ordinaire")
        source = db.enqueue_task(
            "coder",
            "mission de source",
            payload={"kind": "resolver_source", "source_id": "source_x"},
        )
        assert mission_finish_tools(config, db, ordinary) is None
        assert mission_finish_tools(config, db, None) is None
        tools = mission_finish_tools(config, db, source)
        assert tools is not None
        assert [tool.name for tool in tools] == ["finish", "finish_source"]
        assert tools[0] is SIMPLE_FINISH_TOOL
        assert tools[1].parameters is FinishSourceParams
    finally:
        db.close()


class _FakeUsage:
    def summary(self) -> dict:
        return {"calls": 1}


class _FakeClient:
    def __init__(self, *args, **kwargs):
        self.usage = _FakeUsage()

    async def close(self) -> None:
        pass


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def run(self, task):
        return None, [], {}


def _capturing_agent(captured: list[dict]):
    class _FakeAgent:
        def __init__(self, **kwargs):
            captured.append(kwargs)

        def session(self, **kwargs):
            return _FakeSession()

    return _FakeAgent


def test_coder_gets_finish_source_only_on_a_source_mission(config, monkeypatch):
    from mnemosyne.dev import agent as dev_agent

    captured: list[dict] = []
    monkeypatch.setattr(dev_agent, "Agent", _capturing_agent(captured))
    monkeypatch.setattr(dev_agent, "build_agent_client", lambda *a, **k: _FakeClient())
    monkeypatch.setattr(dev_agent, "_ensure_clean", lambda *a, **k: None)
    monkeypatch.setattr(dev_agent, "persist_session", lambda *a, **k: None)

    db = Database(config.db_file())
    try:
        ordinary = db.enqueue_task("coder", "mission ordinaire")
        source = db.enqueue_task(
            "coder",
            "mission de source",
            payload={"kind": "resolver_source", "source_id": "source_x"},
        )
        mailbox = Mailbox(db)
        asyncio.run(
            dev_agent.run_dev_agent(
                config, "mission ordinaire", mailbox=mailbox, task_id=ordinary
            )
        )
        tools = captured[-1]["finish_tool"]
        assert [tool.name for tool in tools] == ["finish", "ask_operator"]

        asyncio.run(
            dev_agent.run_dev_agent(
                config, "mission de source", mailbox=mailbox, task_id=source
            )
        )
        tools = captured[-1]["finish_tool"]
        assert [tool.name for tool in tools] == [
            "finish",
            "ask_operator",
            "finish_source",
        ]
        assert tools[2].parameters is FinishSourceParams
    finally:
        db.close()


def test_browser_gets_finish_source_only_on_a_source_mission(config, monkeypatch):
    from mnemosyne.agents import browser_agent

    captured: list[dict] = []
    monkeypatch.setattr(browser_agent, "Agent", _capturing_agent(captured))
    monkeypatch.setattr(
        browser_agent, "build_agent_client", lambda *a, **k: _FakeClient()
    )
    monkeypatch.setattr(
        "mnemosyne.agents.session_cache.persist_session", lambda *a, **k: None
    )

    db = Database(config.db_file())
    try:
        ordinary = db.enqueue_task("browser", "mission ordinaire")
        source = db.enqueue_task(
            "browser",
            "mission de source",
            payload={"kind": "resolver_source", "source_id": "source_x"},
        )
        mailbox = Mailbox(db)
        asyncio.run(
            browser_agent.run_browser_agent(
                config, "mission ordinaire", mailbox=mailbox, task_id=ordinary
            )
        )
        tools = captured[-1]["finish_tool"]
        assert [tool.name for tool in tools] == [
            "finish",
            "ask_operator",
            "wait_for_email",
            "request_email_approval",
        ]

        asyncio.run(
            browser_agent.run_browser_agent(
                config, "mission de source", mailbox=mailbox, task_id=source
            )
        )
        tools = captured[-1]["finish_tool"]
        assert [tool.name for tool in tools] == [
            "finish",
            "ask_operator",
            "wait_for_email",
            "request_email_approval",
            "finish_source",
        ]
        assert tools[3].parameters is RequestEmailApprovalParams
        assert tools[4].parameters is FinishSourceParams
    finally:
        db.close()


def test_resolver_gets_finish_wait_and_ask_tools(config, monkeypatch):
    from mnemosyne.resolver import agent as resolver_agent

    captured: list[dict] = []
    monkeypatch.setattr(resolver_agent, "Agent", _capturing_agent(captured))
    monkeypatch.setattr(
        resolver_agent, "build_agent_client", lambda *a, **k: _FakeClient()
    )
    monkeypatch.setattr(resolver_agent, "persist_session", lambda *a, **k: None)
    monkeypatch.setattr(resolver_agent, "cache_base_dir", lambda *a, **k: None)
    monkeypatch.setattr(
        resolver_agent, "watch_provider", lambda provider, watch, label: provider
    )

    db = Database(config.db_file())
    try:
        task = db.enqueue_task("resolver", "mission")
        asyncio.run(
            resolver_agent.run_resolver_agent(
                config, "mission", mailbox=Mailbox(db), task_id=task
            )
        )
        tools = captured[-1]["finish_tool"]
        assert [tool.name for tool in tools] == [
            "finish",
            "wait_for_sources",
            "ask_operator",
        ]
    finally:
        db.close()
