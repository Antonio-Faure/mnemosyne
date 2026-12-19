"""The heartbeat drives the agent background turn (agency job)."""

import pytest

from mnemosyne.agents import supervisor
from mnemosyne.agents.outcome import AgentOutcome
from mnemosyne.engine import Engine
from mnemosyne.heartbeat.jobs import JobContext, handle_agency, handle_warmup_worker
from mnemosyne.journal import Control, Journal
from mnemosyne.models import Job
from mnemosyne.notify import Notifier


def _ctx(config) -> JobContext:
    engine = Engine(config)
    engine.catalog.sync()
    return JobContext(
        config=config,
        engine=engine,
        journal=Journal(config.journal_path),
        control=Control(config.control_path),
        notifier=Notifier(config.notify.telegram),
    )


@pytest.mark.asyncio
async def test_agency_idle_is_free(config):
    ctx = _ctx(config)
    try:
        assert await handle_agency(ctx, Job(kind="agency", payload={})) is None
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_agency_runs_one_atelier_browser_message(config, monkeypatch):
    calls: list[str] = []

    async def fake_browser(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append(task)
        return AgentOutcome(finish="rapport ok")

    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)

    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("browser", "mission navigateur atelier")
        await handle_agency(ctx, Job(kind="agency", payload={}))
        assert len(calls) == 1 and "mission navigateur atelier" in calls[0]
        assert ctx.engine.db.get_task(1)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_worker_runs_one_pending_message(config, monkeypatch):
    calls: list[str] = []

    async def fake_coder(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append(task)
        return AgentOutcome(finish="rapport ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)

    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("coder", "corrige le connecteur")
        await handle_agency(ctx, Job(kind="agency", payload={}))
        assert len(calls) == 1 and "corrige le connecteur" in calls[0]
        assert ctx.engine.db.get_task(1)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_and_warmup_workers_run_together(config, monkeypatch):
    import asyncio

    started: list[tuple[tuple[str, ...], str, bool | None]] = []
    both = asyncio.Event()

    async def fake_run(config, *, agents, lease, warmup_only=None, **kwargs):
        started.append((agents, lease, warmup_only))
        if len(started) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=1)
        return {"agent": agents[0], "task_id": 1}

    monkeypatch.setattr("mnemosyne.agents.supervisor.run_pending_once", fake_run)
    ctx = _ctx(config)
    try:
        coder, browser = await asyncio.gather(
            handle_agency(ctx, Job(kind="agency", payload={})),
            handle_warmup_worker(ctx, Job(kind="warmup_worker", payload={})),
        )
        by_agents = {item[0]: item for item in started}
        assert set(by_agents) == {("coder", "browser"), ("browser",)}
        assert by_agents[("coder", "browser")][1:] == ("agency", False)
        assert by_agents[("browser",)][1:] == ("warmup", True)
        assert coder is not None and browser is not None
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_a_second_browser_session_is_refused(config):
    from mnemosyne.agents.supervisor import run_pending_once

    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("browser", "mission navigateur atelier")
        assert ctx.engine.db.try_lease("browser", ttl_s=60, owner="other")
        result = await run_pending_once(
            config,
            agents=("coder", "browser"),
            lease="agency",
            warmup_only=False,
        )
        assert result is None
        assert ctx.engine.db.get_task(1)["status"] == "pending"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_warmup_worker_runs_only_warmup_tasks(config, monkeypatch):
    calls: list[str] = []

    async def fake_browser(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append(task)
        return AgentOutcome(finish="warmup ok")

    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task(
            "browser", "MISSION WARMUP — lecture seule", payload={"kind": "warmup"}
        )
        # The Atelier worker must leave warmups alone...
        assert await handle_agency(ctx, Job(kind="agency", payload={})) is None
        assert ctx.engine.db.get_task(1)["status"] == "pending"
        # ...and the warmup worker runs it.
        assert (
            await handle_warmup_worker(ctx, Job(kind="warmup_worker", payload={}))
            is not None
        )
        assert len(calls) == 1 and "MISSION WARMUP" in calls[0]
        assert ctx.engine.db.get_task(1)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_runs_while_a_warmup_holds_the_browser(config, monkeypatch):
    from mnemosyne.agents.supervisor import run_pending_once

    calls: list[str] = []

    async def fake_coder(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append(task)
        return AgentOutcome(finish="coder ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("coder", "corrige le connecteur")
        assert ctx.engine.db.try_lease("browser", ttl_s=60, owner="warmup")
        result = await run_pending_once(
            config,
            agents=("coder", "browser"),
            lease="agency",
            warmup_only=False,
        )
        assert result is not None
        assert result["agent"] == "coder"
        assert len(calls) == 1
    finally:
        await ctx.engine.aclose()
