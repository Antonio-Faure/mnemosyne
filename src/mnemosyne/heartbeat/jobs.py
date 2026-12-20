"""Heartbeat job handlers.

A handler returns an optional dict of payload updates used when the job recurs.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mnemosyne.config import Config
from mnemosyne.engine import Engine
from mnemosyne.journal import Control, Journal
from mnemosyne.logger import get_logger
from mnemosyne.models import Job
from mnemosyne.notify import Notifier
from mnemosyne.vault import Vault

log = get_logger("heartbeat")


def _vault_get(ctx: JobContext):
    if not ctx.config.vault_file.exists():
        return None
    vault = Vault(ctx.config.vault_file)
    return vault.get


async def _browser_ready(ctx: JobContext) -> bool:
    """True when the dedicated Chrome CDP endpoint responds."""
    import httpx

    from mnemosyne.browser import cdp_url

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(cdp_url().rstrip("/") + "/json/version")
        return resp.status_code == 200
    except Exception:  # noqa: BLE001
        return False


@dataclass
class JobContext:
    config: Config
    engine: Engine
    journal: Journal
    control: Control
    notifier: Notifier


Handler = Callable[[JobContext, Job], Awaitable[dict | None]]

HANDLERS: dict[str, Handler] = {}


def handler(kind: str):
    def wrap(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return wrap


@handler("verify")
async def handle_verify(ctx: JobContext, job: Job) -> dict | None:
    source_id = job.payload["source_id"]
    from mnemosyne.source_flags import active_source_ids

    if source_id in active_source_ids():
        log.debug("verify %s skipped (temporary flag)", source_id)
        return None
    ok = await ctx.engine.verify(source_id)
    db = ctx.engine.db
    record = db.get_source(source_id) or {}
    state = str(record.get("state") or "")
    now = datetime.now(UTC)
    db.set_kv(f"verify_at:{source_id}", now.isoformat())
    if ok is None:
        # Local cooldown: do not count it as a source failure.
        db.set_kv(
            f"verify_retry_at:{source_id}",
            (now + timedelta(minutes=30)).isoformat(),
        )
        ctx.journal.append(
            f"source `{source_id}` : vérification reportée (cooldown)",
            source="verify",
        )
        return {"_activity": f"verify {source_id} → reporté"}
    if ok:
        db.delete_kv(f"verify_retry_at:{source_id}")
        return None
    if state == "degraded":
        retry_at = now + timedelta(minutes=60)
        db.set_kv(f"verify_retry_at:{source_id}", retry_at.isoformat())
        detail = str(record.get("last_error") or "échec de vérification")[:240]
        ctx.journal.append(
            f"source `{source_id}` dégradée : {detail}",
            level="warn",
            source="verify",
        )
        await ctx.notifier.send(
            f"source `{source_id}` dégradée : {detail}", "warn"
        )
        return {"_activity": f"verify {source_id} → degraded"}
    # A single 403/429/timeout is not a verdict: keep the state, retry soon.
    retry_at = now + timedelta(minutes=30)
    db.set_kv(f"verify_retry_at:{source_id}", retry_at.isoformat())
    ctx.journal.append(
        f"source `{source_id}` : échec transitoire, état conservé, nouvelle "
        "vérification dans 30 min",
        level="warn",
        source="verify",
    )
    return {"_activity": f"verify {source_id} → échec transitoire"}


@handler("warmup")
async def handle_warmup(ctx: JobContext, job: Job) -> dict | None:
    """The mission cycle: 1 warmup → 1 source connection, alternating.

    Both legs are ordinary TASKS in the operator's queue (start=browser) —
    never mixed into one session. This job only decides *when* and which leg
    to post; a connexion leg with no candidate falls back to a warmup (the
    daily quota applies to warmup legs only). The session itself runs under
    the agency job. Connexion legs exist only when `agents.auto_connect` is on
    (opt-in: they cost tokens in both agents); otherwise the cycle is warmups.
    """
    from mnemosyne.agents.warmup_schedule import (
        daily_session_target,
        pick_goal,
        seconds_until_next_slot,
        seconds_until_next_window,
    )

    cfg = ctx.config
    now = datetime.now()
    today = now.date().isoformat()
    key = f"warmup:{today}"
    count = ctx.engine.db.get_counter(key)
    target = daily_session_target(
        today, cfg.agents.warmup_per_day_min, cfg.agents.warmup_per_day_max
    )

    in_window = cfg.agents.warmup_window_start <= now.hour < cfg.agents.warmup_window_end
    if not in_window:
        # outside human hours: sleep until the next window
        return {"interval_s": seconds_until_next_window(now, cfg.agents.warmup_window_start)}

    db = ctx.engine.db
    if db.has_open_task(kind="warmup"):
        # a warmup session is still open: never stack a second one (the session
        # runs under the agency job; this tick just waits)
        return {"interval_s": 1800}
    cycle = db.get_kv("mission_cycle", 0)
    candidate = (
        _connexion_candidate(ctx) if cycle % 2 == 1 and cfg.agents.auto_connect else None
    )
    if candidate is not None and not ctx.engine.governor.allowed("outbound"):
        # the warmup phases cap outbound actions (0 during the first days):
        # a registration is outbound, so the cycle falls back to a warmup
        ctx.journal.append(
            "cycle : connexion reportée (quota outbound du warmup atteint)",
            source="warmup",
        )
        candidate = None
    if candidate is None and count >= target:
        # warmup quota reached and nothing to connect: sleep until tomorrow
        return {"interval_s": seconds_until_next_window(now, cfg.agents.warmup_window_start)}

    if not await _browser_ready(ctx):
        ctx.journal.append("cycle : Chrome injoignable, reporté", level="warn", source="warmup")
        return {"interval_s": 1800}

    minutes = random.uniform(cfg.agents.warmup_session_min, cfg.agents.warmup_session_max)

    if candidate is not None:
        mission = (
            f"MISSION CONNEXION DE SOURCE (~{minutes:.0f} min) — "
            f"objectif « {candidate.name} ».\n"
            f"Portail : {candidate.base_url} (auth={candidate.auth.value}).\n"
            f"Obtiens un accès légitime pour le compte archivist "
            f"({ctx.config.identity.agent_email}) : inscris-toi ou connecte-toi, "
            f"récupère la clé ou le jeton nécessaire, puis "
            f"remember('{candidate.id}_api_key', …) et écris au codeur pour "
            "brancher le connecteur si besoin.\n"
            "Règles : UNIQUEMENT l'objectif de cette mission — pas d'autre "
            "inscription, pas d'envoi sortant. Termine par finish avec un bilan "
            "factuel (ce qui a été obtenu, où, sous quel nom)."
        )
        db.enqueue_task(
            "browser", mission, turn_cap=cfg.agents.warmup_max_turns,
            payload={"kind": "connexion", "source_id": candidate.id},
        )
        ctx.engine.governor.record("outbound")  # a registration is an outbound action
        note = f"connexion « {candidate.name} » postée au navigateur (cycle {cycle + 1})"
    else:
        # humans don't do it on schedule every single time
        if random.random() < cfg.agents.warmup_skip_probability:
            ctx.journal.append("cycle : session sautée (au hasard)", source="warmup")
            return {
                "interval_s": seconds_until_next_slot(
                    now, cfg.agents.warmup_window_start, cfg.agents.warmup_window_end
                )
            }
        goal = pick_goal()
        sites = goal.get("sites") or cfg.agents.warmup_sites
        mission = (
            f"MISSION WARMUP (~{minutes:.0f} min, lecture seule) — "
            f"objectif « {goal['name']} ».\n"
            f"Sites : {', '.join(sites)}\n"
            f"{goal.get('instruction', 'Parcourt ces sites comme un curieux.')}\n"
            "\nRègles : navigation lente et humaine (attentes de 5 à 20 s, "
            "défilement par petites pages, une recherche ou deux, suivi d'un "
            "lien ou deux). AUCUNE action sortante : pas de compte, pas de "
            "formulaire, pas d'e-mail. Ne crée aucun helper, n'écris à "
            "personne. Termine par finish avec un bilan factuel."
        )
        db.enqueue_task(
            "browser", mission, turn_cap=cfg.agents.warmup_max_turns,
            payload={"kind": "warmup"},
        )
        db.incr_counter(key)
        note = (
            f"warmup « {goal['name']} » ~{minutes:.0f} min posté au navigateur "
            f"(session {count + 1}/{target})"
        )
    db.set_kv("mission_cycle", cycle + 1)
    log.info(note)
    ctx.journal.append(note, source="warmup")
    return {
        "interval_s": seconds_until_next_slot(
            now, cfg.agents.warmup_window_start, cfg.agents.warmup_window_end
        ),
        "_activity": note,
    }


def _connexion_candidate(ctx: JobContext):
    """A source that needs an access the vault does not hold, with no task open."""
    from mnemosyne.models import AuthKind

    if ctx.config.dev.sources_freeze:
        return None  # master switch: no onboarding of any kind
    db = ctx.engine.db
    vault = _vault_get(ctx)
    for descriptor in ctx.engine.catalog.sync():
        if descriptor.auth == AuthKind.NONE:
            continue
        if db.has_open_task(source_id=descriptor.id):
            continue
        if vault and vault(f"{descriptor.id}_api_key"):
            continue  # access already obtained
        return descriptor
    return None


@handler("agency")
async def _run_agent_family(
    ctx: JobContext,
    *,
    agents: tuple[str, ...],
    lease: str,
    warmup_only: bool | None = None,
) -> dict | None:
    from mnemosyne.agents.supervisor import run_pending_once

    ran = await run_pending_once(
        ctx.config,
        journal=ctx.journal,
        vault_get=_vault_get(ctx),
        agents=agents,
        lease=lease,
        warmup_only=warmup_only,
    )
    if ran:
        log.info("agency background ran agent: %s", ran.get("agent"))
        return {
            "_activity": f"activation {ran.get('agent')} — tâche #{ran.get('task_id')}"
        }
    return None


@handler("agency")
async def handle_agency(ctx: JobContext, _job: Job) -> dict | None:
    """Atelier worker: one coder/browser session at a time (lease `agency`)."""
    return await _run_agent_family(
        ctx,
        agents=("coder", "browser"),
        lease="agency",
        warmup_only=False,
    )


@handler("warmup_worker")
async def handle_warmup_worker(ctx: JobContext, _job: Job) -> dict | None:
    """Warmup worker: browser-only, can run beside an Atelier coder session."""
    return await _run_agent_family(
        ctx,
        agents=("browser",),
        lease="warmup",
        warmup_only=True,
    )


@handler("resolver")
async def handle_resolver(ctx: JobContext, job: Job) -> dict | None:
    """Second permanent loop: one resolver activation per tick.

    Before running, wake at most one resolution whose linked source missions are
    terminal. This is the progressive re-queue: a new source is retested by one
    resolution per tick, not by every linked resolution at once.
    """
    from mnemosyne.agents.mailbox import Mailbox
    from mnemosyne.agents.supervisor import run_pending_once, wake_next_resolver
    from mnemosyne.db import Database

    if not ctx.config.resolver.enabled:
        return {"interval_s": 300}
    db = Database(ctx.config.db_file())
    try:
        woke = wake_next_resolver(db, Mailbox(db))
    finally:
        db.close()
    if woke:
        log.info("resolver wake: task #%s", woke)
    ran = await run_pending_once(
        ctx.config,
        journal=ctx.journal,
        vault_get=_vault_get(ctx),
        agents=("resolver",),
        lease="resolver",
    )
    if ran:
        log.info("resolver background ran: %s", ran.get("task_id"))
        return {"_activity": f"résolveur — tâche #{ran.get('task_id')}"}
    if not ctx.config.resolver.auto_feed:
        return None
    return _feed_resolver(ctx)


@handler("source_requests")
async def handle_source_requests(ctx: JobContext, job: Job) -> dict | None:
    """Poll GitHub for ``pr_open`` source requests; stop when none remain."""
    from mnemosyne.db import Database
    from mnemosyne.resolver.source_requests import refresh_pr_states

    db = Database(ctx.config.db_file())
    try:
        if not db.has_pr_open_requests():
            return {"interval_s": None}
        try:
            woke = await refresh_pr_states(ctx.config, db)
        except Exception as exc:  # noqa: BLE001 - network errors never kill the job
            log.warning("source request PR refresh failed: %s", exc)
            woke = []
        if woke:
            log.info("source request wake: %s resolution(s)", len(woke))
        if not db.has_pr_open_requests():
            return {"interval_s": None}
        return {"interval_s": 60}
    finally:
        db.close()


def _feed_resolver(ctx: JobContext) -> dict | None:
    """Idle resolver: queue the next corpus sentence nobody has processed yet.

    The loop is permanent on its own: without this, a human had to run
    `resolve enqueue` after every verdict.
    """
    from mnemosyne.db import Database
    from mnemosyne.resolver.queue import enqueue_sentence

    db = Database(ctx.config.db_file())
    try:
        entry = db.next_corpus_sentence()
        if entry is None:
            return None
        segment_id = str(entry.get("id") or "")
        task_id, reason = enqueue_sentence(db, segment_id)
    finally:
        db.close()
    if not task_id:
        log.debug("resolver feeder skipped %s: %s", segment_id, reason)
        return None
    log.info("resolver feeder queued task #%s for %s", task_id, segment_id)
    return {"_activity": f"résolveur : phrase suivante #{task_id} en file"}


@handler("telegram")
async def handle_telegram(ctx: JobContext, job: Job) -> dict | None:
    """Legacy job: the live bridge is the long-poll listener in Heartbeat.

    Kept so an old pending `telegram` job drains harmlessly after an upgrade.
    """
    return {"interval_s": 0}


@handler("email_watch")
async def handle_email_watch(ctx: JobContext, job: Job) -> dict | None:
    """IMAP watcher: wake tasks parked on a matching email.

    ``poll_once`` also processes wait timeouts when IMAP is unavailable or the
    feature was disabled after the wait was registered, so it must run every
    tick regardless of ``email.enabled``.
    """
    from mnemosyne.mailwatch import poll_once

    handled = await poll_once(ctx.config, ctx.engine.db, _vault_get(ctx))
    if handled:
        log.info("email watch: %d attente(s) traitée(s)", handled)
    if not ctx.config.email.enabled:
        return {"interval_s": 300}
    return {"interval_s": max(10, ctx.config.email.poll_interval_s)}


@handler("discover")
async def handle_discover(ctx: JobContext, job: Job) -> dict | None:
    """P3: find candidate providers and store the new ones."""
    from mnemosyne.discovery import host_of, run_discovery

    cfg = ctx.config
    if not cfg.discovery.enabled or cfg.dev.sources_freeze:
        # scan OFF (or frozen): return without rescheduling — the scheduler
        # re-arms the job at boot when `discovery.enabled` is true again
        return {"interval_s": None}
    records = await run_discovery(ctx.engine.http, limit=cfg.discovery.limit)

    known = {host_of(d.base_url) for d in ctx.engine.catalog.list()}
    known.discard("")

    def is_known(host: str) -> bool:
        return any(
            host == k or host.endswith("." + k) or k.endswith("." + host) for k in known
        )

    fresh = [r for r in records if not is_known(r.host)]
    added = ctx.engine.db.save_discoveries(fresh)
    total = ctx.engine.db.count_discoveries()
    note = f"discovery: {len(records)} candidats, {added} nouveaux (total {total})"
    log.info(note)
    ctx.journal.append(note, source="discover")
    if added:
        top = sorted(fresh, key=lambda r: r.item_count or 0, reverse=True)[:8]
        await ctx.notifier.send(
            "discovery — nouvelles sources : "
            + ", ".join(f"{r.host} ({r.item_count})" for r in top),
            "info",
        )
    return {"_activity": note}


@handler("watchdog")
async def handle_watchdog(ctx: JobContext, job: Job) -> dict | None:
    """Check the invariants and log one line, every 5 minutes.

    Runs inside the service (not as a side process), so it survives a restart
    and cannot be forgotten. Alerts are information only: nothing is stopped.
    """
    from mnemosyne.monitor import report

    out = Path(ctx.config.data_path) / "outbox" / "soak.log"
    out.parent.mkdir(parents=True, exist_ok=True)
    line, alerts = report(ctx.config, out)
    if alerts:
        log.warning("watchdog: %d alerte(s)\n  %s", len(alerts), "\n  ".join(alerts))
        # `_activity` is consumed by the scheduler (never merged into the job
        # payload): it titles the job's observatory session.
        return {"_activity": f"{len(alerts)} alerte(s) : {alerts[0]}"}
    # No other return: a silent run stays silent.
    return None


@handler("journal")
async def handle_journal(ctx: JobContext, job: Job) -> dict | None:
    """Periodic status digest written to the daily journal."""
    status = ctx.engine.status()
    ctx.journal.append(
        f"status: {len(status['sources'])} sources, "
        f"pressure {status['governor']['pressure']}",
        source="digest",
    )
    return None
