"""The heartbeat drives the agent background turn (agency job)."""

import pytest

from mnemosyne.agents import supervisor
from mnemosyne.agents.outcome import AgentOutcome
from mnemosyne.engine import Engine
from mnemosyne.heartbeat.jobs import (
    JobContext,
    handle_agency,
    handle_resolver,
    handle_source_requests,
    handle_warmup,
    handle_warmup_worker,
)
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
async def test_operator_question_parks_task_frees_queue_and_resumes_on_answer(
    config, monkeypatch
):
    """Integration: registered question parks task 1, task 2 runs, answer wakes 1."""
    from mnemosyne.operator import telegram

    calls: list[tuple[int, str]] = []
    asks: list[str] = []

    async def fake_coder(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append((task_id, task))
        if task_id == 1 and len(asks) == 0:
            response = telegram.register_ask(
                mailbox.db,
                agent="coder",
                task_id=task_id,
                question="Valide ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
            asks.append(response["ask_id"])
            return AgentOutcome(finish="question enregistrée")
        return AgentOutcome(finish="ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("coder", "tâche un")
        ctx.engine.db.enqueue_task("coder", "tâche deux")

        await handle_agency(ctx, Job(kind="agency", payload={}))
        assert ctx.engine.db.get_task(1)["status"] == "running"
        assert ctx.engine.db.get_task(2)["status"] == "pending"
        assert len(ctx.engine.db.pending_asks_for(1)) == 1

        await handle_agency(ctx, Job(kind="agency", payload={}))
        assert calls[-1][0] == 2
        assert ctx.engine.db.get_task(2)["status"] == "done"
        assert ctx.engine.db.get_task(1)["status"] == "running"

        telegram.handle_update(
            ctx.engine.db,
            "coder",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{asks[0]}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        await handle_agency(ctx, Job(kind="agency", payload={}))
        assert calls[-1][0] == 1
        assert "Oui" in calls[-1][1]
        assert ctx.engine.db.get_task(1)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_and_warmup_workers_run_together(config, monkeypatch):
    import asyncio

    config.reputation.account_created_at = "2026-01-01"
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
async def test_browser_activation_is_skipped_when_cdp_is_unavailable(config, monkeypatch):
    from mnemosyne.agents.supervisor import run_pending_once
    from mnemosyne.browser import session as browser_session

    calls: list[str] = []

    async def fake_browser(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        calls.append(task)
        return AgentOutcome(finish="ok")

    async def cdp_down(timeout_s: float = 3.0) -> bool:
        return False

    monkeypatch.setattr(browser_session, "cdp_ready", cdp_down)
    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("browser", "mission navigateur atelier")
        result = await run_pending_once(
            config,
            agents=("coder", "browser"),
            lease="agency",
            warmup_only=False,
        )
        assert result is None
        assert calls == []
        task = ctx.engine.db.get_task(1)
        assert task["status"] == "pending", "CDP down must not consume the task"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_browser_activation_holds_then_releases_cdp_lock(config, monkeypatch):
    from mnemosyne.agents.supervisor import run_pending_once
    from mnemosyne.browser import session as browser_session
    from mnemosyne.browser.session import cdp_activation_lock

    async def cdp_up(timeout_s: float = 3.0) -> bool:
        return True

    monkeypatch.setattr(browser_session, "cdp_ready", cdp_up)
    lock_state = {"busy_inside": False}

    async def fake_browser(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None, **kwargs
    ):
        try:
            async with cdp_activation_lock(cfg.data_path, timeout_s=0.05):
                lock_state["busy_inside"] = False
        except TimeoutError:
            lock_state["busy_inside"] = True
        return AgentOutcome(finish="rapport ok")

    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        ctx.engine.db.enqueue_task("browser", "mission navigateur atelier")
        result = await run_pending_once(
            config,
            agents=("coder", "browser"),
            lease="agency",
            warmup_only=False,
        )
        assert result is not None and result["agent"] == "browser"
        assert lock_state["busy_inside"] is True, "activation must hold the CDP lock"
        # released after the activation
        async with cdp_activation_lock(config.data_path, timeout_s=0.05):
            pass
        assert ctx.engine.db.get_task(1)["status"] == "done"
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
    config.reputation.account_created_at = "2026-01-01"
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
async def test_source_requests_job_does_not_run_without_pr_open(config, monkeypatch):
    calls: list[str] = []

    async def fake_refresh(cfg, db, *, fetch=None):
        calls.append("refresh")
        return []

    monkeypatch.setattr(
        "mnemosyne.resolver.source_requests.refresh_pr_states", fake_refresh
    )
    ctx = _ctx(config)
    try:
        result = await handle_source_requests(
            ctx, Job(kind="source_requests", payload={"interval_s": 60})
        )
        assert calls == []
        assert not result or result.get("interval_s") is None
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_source_requests_job_refreshes_and_reschedules_with_pr_open(
    config, monkeypatch
):
    from mnemosyne.resolver.source_requests import (
        create_source_mission,
        record_mission_outcome,
    )

    calls: list[str] = []

    async def fake_refresh(cfg, db, *, fetch=None):
        calls.append("refresh")
        return []

    monkeypatch.setattr(
        "mnemosyne.resolver.source_requests.refresh_pr_states", fake_refresh
    )
    ctx = _ctx(config)
    try:
        db = ctx.engine.db
        resolver = db.enqueue_task("resolver", "illustrer une phrase")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, _ = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="unknown_pr_source",
            source_name="Unknown PR",
            verification_query='"Citroën" 1933',
            reason="photos",
            objective="Intégrer Unknown PR",
        )
        record_mission_outcome(
            db,
            mission,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur",
            pr_url="https://github.com/example/mnemosyne/pull/4",
            verification={"query": '"Citroën" 1933', "assets": 1},
        )
        result = await handle_source_requests(
            ctx, Job(kind="source_requests", payload={"interval_s": 60})
        )
        assert calls == ["refresh"]
        assert result is not None and result.get("interval_s") == 60
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_bootstrap_schedules_source_requests_only_with_pr_open(config):
    from mnemosyne.heartbeat.scheduler import Heartbeat
    from mnemosyne.resolver.source_requests import (
        create_source_mission,
        record_mission_outcome,
    )

    config.resolver.enabled = False
    hb = Heartbeat(config)
    try:
        hb.bootstrap()
        assert hb.engine.db.has_open_job("source_requests") is False
        assert hb.engine.db.has_open_job("resolver") is False

        db = hb.engine.db
        resolver = db.enqueue_task("resolver", "illustrer une phrase")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, _ = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="unknown_pr_source_2",
            source_name="Unknown PR 2",
            verification_query='"Citroën" 1933',
            reason="photos",
            objective="Intégrer Unknown PR 2",
        )
        record_mission_outcome(
            db,
            mission,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur",
            pr_url="https://github.com/example/mnemosyne/pull/5",
            verification={"query": '"Citroën" 1933', "assets": 1},
        )
        hb.bootstrap()
        assert hb.engine.db.has_open_job("source_requests") is True
        assert hb.engine.db.has_open_job("resolver") is False
    finally:
        await hb.aclose()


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


@pytest.mark.asyncio
async def test_browser_activation_rechecks_cdp_after_lock(config, monkeypatch):
    from mnemosyne.agents.supervisor import run_pending_once
    from mnemosyne.browser import session as browser_session

    checks = iter([True, False])

    async def flaky_cdp(timeout_s: float = 3.0) -> bool:
        return next(checks)

    async def fake_browser(cfg, task, mailbox, journal, vault_get, **kwargs):
        raise AssertionError("must not activate when CDP dies before lock")

    monkeypatch.setattr(browser_session, "cdp_ready", flaky_cdp)
    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        task_id = ctx.engine.db.enqueue_task("browser", "mission navigateur")
        result = await run_pending_once(
            config,
            agents=("browser",),
            lease="agency",
            warmup_only=False,
        )
        assert result is None
        assert ctx.engine.db.get_task(task_id)["status"] == "pending"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_runs_when_browser_head_task_is_blocked(config, monkeypatch):
    from mnemosyne.agents.supervisor import run_pending_once
    from mnemosyne.browser import session as browser_session

    calls: list[tuple[int, str]] = []

    async def fake_coder(cfg, task, mailbox, journal, vault_get, **kwargs):
        calls.append((kwargs.get("task_id"), task))
        return AgentOutcome(finish="coder ok")

    async def fake_browser(cfg, task, mailbox, journal, vault_get, **kwargs):
        calls.append((kwargs.get("task_id"), task))
        return AgentOutcome(finish="browser ok")

    async def cdp_down(timeout_s: float = 3.0) -> bool:
        return False

    monkeypatch.setattr(browser_session, "cdp_ready", cdp_down)
    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        browser_id = ctx.engine.db.enqueue_task("browser", "mission navigateur")
        coder_id = ctx.engine.db.enqueue_task("coder", "corrige le connecteur")
        result = await run_pending_once(
            config,
            agents=("coder", "browser"),
            lease="agency",
            warmup_only=False,
        )
        assert result is not None and result["agent"] == "coder"
        assert [task_id for task_id, _ in calls] == [coder_id]
        assert ctx.engine.db.get_task(browser_id)["status"] == "pending"
        assert ctx.engine.db.get_task(coder_id)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_coder_runs_when_browser_head_task_hits_busy_cdp_lock(
    config, monkeypatch
):
    from mnemosyne.agents.supervisor import run_pending_once
    from mnemosyne.browser.session import cdp_activation_lock

    calls: list[str] = []

    async def fake_coder(cfg, task, mailbox, journal, vault_get, **kwargs):
        calls.append("coder")
        return AgentOutcome(finish="coder ok")

    async def fake_browser(cfg, task, mailbox, journal, vault_get, **kwargs):
        calls.append("browser")
        return AgentOutcome(finish="browser ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    ctx = _ctx(config)
    try:
        browser_id = ctx.engine.db.enqueue_task("browser", "mission navigateur")
        coder_id = ctx.engine.db.enqueue_task("coder", "corrige le connecteur")
        async with cdp_activation_lock(config.data_path, timeout_s=0.05):
            result = await run_pending_once(
                config,
                agents=("coder", "browser"),
                lease="agency",
                warmup_only=False,
            )
        assert result is not None and result["agent"] == "coder"
        assert calls == ["coder"]
        assert ctx.engine.db.get_task(browser_id)["status"] == "pending"
        assert ctx.engine.db.get_task(coder_id)["status"] == "done"
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_disabled_resolver_job_drains_instead_of_rescheduling(config):
    ctx = _ctx(config)
    try:
        ctx.config.resolver.enabled = False
        result = await handle_resolver(ctx, Job(kind="resolver", payload={}))
        assert result == {"interval_s": None}
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_disabled_warmup_job_drains_instead_of_posting_a_task(config):
    ctx = _ctx(config)
    try:
        ctx.config.reputation.account_created_at = None
        result = await handle_warmup(ctx, Job(kind="warmup", payload={}))
        assert result == {"interval_s": None}
        assert ctx.engine.db.list_tasks() == []
    finally:
        await ctx.engine.aclose()


@pytest.mark.asyncio
async def test_disabled_warmup_worker_job_drains(config):
    ctx = _ctx(config)
    try:
        ctx.config.reputation.account_created_at = None
        result = await handle_warmup_worker(
            ctx, Job(kind="warmup_worker", payload={"interval_s": 90})
        )
        assert result == {"interval_s": None}
    finally:
        await ctx.engine.aclose()


def test_bootstrap_prunes_jobs_for_disabled_features(config):
    from mnemosyne.heartbeat import Heartbeat
    from mnemosyne.models import Job

    config.resolver.enabled = False
    config.reputation.account_created_at = None
    hb = Heartbeat(config)
    try:
        for kind in ("resolver", "warmup", "warmup_worker"):
            hb.engine.db.enqueue(Job(kind=kind, payload={"interval_s": 300}))
        hb.bootstrap()
        assert hb.engine.db.has_open_job("resolver") is False
        assert hb.engine.db.has_open_job("warmup") is False
        assert hb.engine.db.has_open_job("warmup_worker") is False
    finally:
        import asyncio

        asyncio.run(hb.aclose())


@pytest.mark.asyncio
async def test_operator_wake_accelerates_the_scheduled_job_not_a_parallel_call(
    config, monkeypatch
):
    from mnemosyne.heartbeat import Heartbeat
    from mnemosyne.models import Job
    from mnemosyne.util import utcnow_iso

    async def forbidden(*args, **kwargs):
        raise AssertionError("operator wake must go through the heartbeat job")

    monkeypatch.setattr("mnemosyne.agents.supervisor.run_pending_once", forbidden)
    hb = Heartbeat(config)
    try:
        job_id = hb.engine.db.enqueue(
            Job(
                kind="agency",
                payload={"interval_s": 300},
                run_at="2099-01-01T00:00:00+00:00",
            )
        )
        hb._wake_from_operator({"ask": {"agent": "browser"}})
        job = hb.engine.db.get_job(job_id)
        assert job is not None
        assert job.run_at <= utcnow_iso()
        assert job.state.value == "pending"
    finally:
        await hb.aclose()


def test_disabled_resolver_wake_is_ignored(config):
    from mnemosyne.heartbeat import Heartbeat
    from mnemosyne.models import Job

    config.resolver.enabled = False
    hb = Heartbeat(config)
    try:
        job_id = hb.engine.db.enqueue(
            Job(
                kind="resolver",
                payload={"interval_s": 300},
                run_at="2099-01-01T00:00:00+00:00",
            )
        )
        hb._wake_from_operator({"ask": {"agent": "resolver"}})
        job = hb.engine.db.get_job(job_id)
        assert job is not None
        assert job.run_at == "2099-01-01T00:00:00+00:00"
    finally:
        import asyncio

        asyncio.run(hb.aclose())


def test_legacy_telegram_job_handler_is_gone():
    from mnemosyne.heartbeat.jobs import HANDLERS

    assert "telegram" not in HANDLERS
