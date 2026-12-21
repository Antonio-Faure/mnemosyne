"""Deterministic supervisor for the agents: the TASK QUEUE.

The operator touches only the queue (add, list, cancel). Everything else is a
task's internal life: each task owns a temporary mailbox and at most one live
session per agent. A task spawns ONE session if its starting agent never
writes to the other, TWO sessions when the ping-pong starts — and the
ping-pong is UNLIMITED: every reply reopens the agent's existing session
(stirrup cache), so each agent keeps the full context of its part. The only
case of more than two sessions is stirrup's own context compaction.

No LLM manager: a simple state machine, one activation at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from mnemosyne.agents.mailbox import WORKERS, Mailbox
from mnemosyne.agents.session_cache import (
    drop_session_cache,
    inject_reply,
)
from mnemosyne.browser import session as browser_session
from mnemosyne.config import Config
from mnemosyne.db import LEASE_TTL_S, NOTE_MAX_CHARS, Database
from mnemosyne.journal import Journal
from mnemosyne.logger import get_logger
from mnemosyne.util import finish_text

log = get_logger("supervisor")

#: words that route an initial task to the browser agent
_BROWSER_HINTS = (
    "http://",
    "https://",
    "www.",
    "gmail",
    "mail",
    "navig",
    "site",
    "compte",
    "signup",
    "s'inscrire",
    "formulaire",
    "wetransfer",
    "we transfer",
    "télécharg",
    "upload",
    "vidéo",
    "capture",
    "screenshot",
    "warmup",
)


def pick_agent(task: str) -> str:
    """Route an operator task to 'browser' or 'coder' (heuristic)."""
    low = task.lower()
    return "browser" if any(h in low for h in _BROWSER_HINTS) else "coder"


def model_for_task(config: Config, task: dict) -> str | None:
    """Per-task model override: warmup sessions run on the cheap model."""
    try:
        payload = json.loads(task.get("payload") or "{}")
    except (TypeError, ValueError):
        return None
    if payload.get("kind") == "warmup":
        return config.agents.warmup_model or None
    return None


@dataclass
class AgencyResult:
    start: str
    turns: list[dict] = field(default_factory=list)
    stop_reason: str = "no_pending"


async def _run_coder(
    config: Config,
    task: str,
    mailbox: Mailbox,
    journal,
    vault_get,
    task_id: int,
    max_turns: int | None = None,
):
    from mnemosyne.dev.agent import run_dev_agent
    from mnemosyne.dev.worktree import ensure_worktree, remove_worktree, worktree_is_reusable

    repo = Path(config.dev.repo_path or config.root)
    worktree_path = Path(config.data_path) / "agent-worktree"
    resumed = worktree_is_reusable(worktree_path, task_id)
    worktree = ensure_worktree(repo, worktree_path, config.dev.base_branch, task_id)
    failed = False
    try:
        return await run_dev_agent(
            config,
            task,
            vault_get=vault_get,
            journal=journal,
            repo=worktree,
            mailbox=mailbox,
            task_id=task_id,
            max_turns=max_turns,
            allow_dirty=resumed,
        )
    except BaseException:
        # keep the worktree (with its uncommitted work) for the next activation:
        # the session cache will resume as if nothing happened
        failed = True
        raise
    finally:
        if not failed:
            remove_worktree(repo, worktree)


async def _run_browser(
    config: Config,
    task: str,
    mailbox: Mailbox,
    journal,
    vault_get,
    task_id: int,
    max_turns: int | None = None,
    model: str | None = None,
):
    from mnemosyne.agents.browser_agent import run_browser_agent

    return await run_browser_agent(
        config,
        task,
        mailbox=mailbox,
        journal=journal,
        vault_get=vault_get,
        task_id=task_id,
        max_turns=max_turns,
        model=model,
    )


_RUNNERS = {"coder": _run_coder, "browser": _run_browser}


async def _run_resolver(
    config: Config,
    task: str,
    mailbox: Mailbox,
    journal,
    vault_get,
    task_id: int,
    max_turns: int | None = None,
):
    from mnemosyne.resolver.agent import run_resolver_agent

    return await run_resolver_agent(
        config,
        task,
        mailbox=mailbox,
        journal=journal,
        vault_get=vault_get,
        task_id=task_id,
        max_turns=max_turns,
    )


_RUNNERS["resolver"] = _run_resolver

#: a browser session may run long (up to 400 turns); the HOLDER renews the
#: lease every minute while it works (`db.renew_own`), so a crashed generation
#: frees the driver after ~5 min while a live one never loses it
BROWSER_LEASE_S = LEASE_TTL_S

#: One coder and one browser activation may run together; the per-agent
#: `coder`/`browser` leases still prevent two sessions of the same kind. The
#: worker lease (agency:coder / agency:browser) only serialises a family.
AGENCY_LEASE_S = LEASE_TTL_S


def _branch_has_commits(config: Config, branch: str) -> bool:
    """True if the branch has commits not in the base (origin when available).

    Compare against `origin/<base>` first: agents branch from origin/main while
    the local `<base>` ref can lag behind — a stale local main made a branch cut
    from origin/main look 'ahead' and settled a discovery as connected while it
    held no work (Hammer task #55).
    """
    repo = Path(config.dev.repo_path or config.root)
    base = config.dev.base_branch
    for ref in (f"origin/{base}", base):
        res = subprocess.run(
            ["git", "rev-list", "--count", f"{ref}..{branch}"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            return int(res.stdout.strip()) > 0
    return False


def _onboarding_task(task: dict) -> bool:
    """True for a queue task that onboards a source (connect/connexion kinds)."""
    try:
        payload = json.loads(task.get("payload") or "{}")
    except ValueError:
        return False
    return payload.get("kind") in ("connect", "connexion", "resolver_source")


def _settle_discovery(config: Config, db: Database, task: dict, branch: str | None) -> None:
    """Close the discovery lifecycle of a connect task, like `connect-next` does.

    'connected' = a branch with commits exists — not a source that works (the
    human reviews the PR); 'failed' = no branch, so the host stays replayable.
    Non-connect tasks (and tasks posted outside the queue) are left alone.
    """
    try:
        payload = json.loads(task.get("payload") or "{}")
    except ValueError:
        return
    source_id = payload.get("source_id")
    if payload.get("kind") != "connect" or not source_id:
        return
    status = "connected" if branch and _branch_has_commits(config, branch) else "failed"
    db.set_discovery_status(source_id, status)
    log.info("découverte %s → %s (tâche #%s)", source_id, status, task["id"])


#: consecutive transient provider failures tolerated before a task is failed
_TRANSIENT_MAX_ATTEMPTS = 5


def _is_transient_provider_error(exc: BaseException) -> bool:
    """True for retryable LLM/network failures: 5xx, 429, timeouts, drops.

    A provider blip must not kill a 20-minute session: the activation is
    interrupted, the task stays open, and the next tick resumes it.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        try:
            from openai import (
                APIConnectionError,
                APIStatusError,
                APITimeoutError,
                RateLimitError,
            )

            if isinstance(current, (APIConnectionError, APITimeoutError, RateLimitError)):
                return True
            if isinstance(current, APIStatusError) and current.status_code >= 500:
                return True
        except ImportError:  # the agent extra is optional
            pass
        if isinstance(
            current,
            (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.RemoteProtocolError,
            ),
        ):
            return True
        if re.search(r"Error code: 5\d\d\b|Connection error|timed out", str(current)):
            return True
        current = current.__cause__ or current.__context__
    return False


def _acquire_agent_lease(db: Database, agent: str) -> bool | None:
    """True = lease held, False = not needed, None = needed but taken.

    Coder and browser have SEPARATE exclusive leases: one coder session and one
    browser session may run at the same time, but never two of the same kind.
    """
    if agent not in ("browser", "coder"):
        return False
    if db.try_lease(agent, ttl_s=BROWSER_LEASE_S):
        return True
    log.info("%s lease held elsewhere; skipping this activation", agent)
    return None


#: consecutive failed CDP readiness checks before journaling an alert
_CDP_ALERT_THRESHOLD = 3
_CDP_UNAVAILABLE_KEY = "browser_cdp_unavailable"


async def _browser_cdp_ready(db: Database, journal, task_id: int) -> bool:
    """Gate a browser activation on a live CDP endpoint; leave the task queued
    when Chrome is down and raise visibility after a few consecutive ticks."""
    if await browser_session.cdp_ready():
        db.delete_kv(_CDP_UNAVAILABLE_KEY)
        return True
    attempts = int(db.get_kv(_CDP_UNAVAILABLE_KEY, 0) or 0) + 1
    db.set_kv(_CDP_UNAVAILABLE_KEY, attempts)
    message = (
        f"tâche #{task_id} : Chrome CDP injoignable — activation navigateur reportée"
    )
    if attempts >= _CDP_ALERT_THRESHOLD:
        log.error("%s (%d essais consécutifs)", message, attempts)
        if journal and attempts == _CDP_ALERT_THRESHOLD:
            journal.append(
                f"{message} ({attempts} essais consécutifs)",
                level="error",
                source="agency",
            )
    else:
        log.warning("%s (%d/%d)", message, attempts, _CDP_ALERT_THRESHOLD)
    return False


def _turns_of(outcome: object) -> int | None:
    """Turn count of a finished activation (attribute or outcome dict)."""
    turns = getattr(outcome, "turns", None)
    if isinstance(turns, int):
        return turns
    extra = getattr(outcome, "outcome", None)
    if isinstance(extra, dict) and isinstance(extra.get("turns"), int):
        return extra["turns"]
    return None


async def _activate_session(
    config: Config,
    db: Database,
    mailbox: Mailbox,
    journal: Journal | None,
    vault_get,
    agent: str,
    task: dict,
    messages: list[dict],
) -> dict:
    """One activation of (task, agent): reopen the session, feed it any reply,
    run it to its finish. The task closes when its mailbox comes out empty."""
    task_id = task["id"]
    if messages:
        reply_text = "\n\n".join(
            (
                f"--- réponse de l'opérateur ({m['created_at']}) ---\n{m['body']}"
                if m["sender"] == "operator"
                else f"--- message de {m['sender']} ({m['created_at']}) ---\n{m['body']}"
            )
            for m in messages
        )
        task_text = inject_reply(config, agent, task, reply_text)
        # consumed: they now live in the session history (no duplicate on resume)
        for message in messages:
            mailbox.mark(message["id"], "handled")
    else:
        task_text = inject_reply(config, agent, task)
    db.touch_task_activation(task_id)
    transient_key = f"transient:{task_id}"
    if (
        agent == "resolver"
        and not messages
        and task["status"] == "running"
        and int(db.get_kv(transient_key, 0) or 0) == 0
    ):
        # A process restart killed the previous activation: the counters were
        # for that attempt, not for a new one. Keep the assets, reset the caps.
        # A transient provider retry is not a new attempt: keep its counters.
        db.reset_resolver_budgets(task_id)
        log.info(
            "resolver #%s : budgets réinitialisés après reprise interrompue",
            task_id,
        )

    outcome = None
    error: str | None = None
    error_exc: BaseException | None = None
    runner_kwargs: dict = {}
    if agent == "browser":
        model = model_for_task(config, task)
        if model:
            runner_kwargs["model"] = model
    try:
        outcome = await _RUNNERS[agent](
            config,
            task_text,
            mailbox,
            journal,
            vault_get,
            task_id=task_id,
            max_turns=task["turn_cap"],
            **runner_kwargs,
        )
    except Exception as exc:  # noqa: BLE001 - one agent must not kill the agency
        error = str(exc)
        error_exc = exc
        log.error("agent %s failed: %s", agent, exc)

    finish = finish_text(getattr(outcome, "finish", None)) or ""
    # the operator may have cancelled the task while this session was running:
    # never resurrect it — a non-'running' row is left exactly as the operator set it
    task_now = db.get_task(task_id)
    if task_now is None or task_now["status"] != "running":
        log.info(
            "tâche #%s déjà fermée côté opérateur (%s) — fermeture annulée",
            task_id,
            task_now["status"] if task_now else "absente",
        )
        db.delete_kv(f"transient:{task_id}")
        return {"agent": agent, "task_id": task_id, "finish": finish, "turns": _turns_of(outcome),
                "branch": getattr(outcome, "branch", None), "error": error}

    if error:
        if error_exc is not None and _is_transient_provider_error(error_exc):
            attempts = int(db.get_kv(transient_key, 0)) + 1
            if attempts <= _TRANSIENT_MAX_ATTEMPTS:
                db.set_kv(transient_key, attempts)
                log.warning(
                    "tâche #%s : erreur provider transitoire (%s) — reprise au prochain "
                    "tick (%d/%d)",
                    task_id,
                    error[:80],
                    attempts,
                    _TRANSIENT_MAX_ATTEMPTS,
                )
                if journal:
                    journal.append(
                        f"tâche #{task_id} : erreur provider transitoire — tentative "
                        f"{attempts}/{_TRANSIENT_MAX_ATTEMPTS}, reprise au prochain tick",
                        level="warn",
                        source="agency",
                    )
                return {"agent": agent, "task_id": task_id, "finish": "",
                        "turns": _turns_of(outcome),
                        "branch": getattr(outcome, "branch", None), "error": error}
            error = f"{error} — abandon après {attempts} tentatives transitoires"
        db.delete_kv(transient_key)
        drop_session_cache(config, task)
        _settle_discovery(config, db, task, getattr(outcome, "branch", None))
        close_status = _finalize_source_mission(
            config, db, task_id, close_status="failed", note=error
        )
        if journal:
            journal.append(
                f"tâche #{task_id} échouée : {error[:160]}", level="error", source="agency"
            )
        return {"agent": agent, "task_id": task_id, "finish": "", "turns": _turns_of(outcome),
                "branch": getattr(outcome, "branch", None), "error": error,
                # emitted by _run_task AFTER activation.end: the agent stops,
                # then the orchestrator closes the task (logical order)
                "close_status": close_status, "close_note": error[:NOTE_MAX_CHARS]}

    # a completed activation (even one parking on operator/email/sources) ends
    # the transient-retry streak: the next interruption starts a fresh count
    db.delete_kv(transient_key)

    if (
        mailbox.pending_count(task_id) == 0
        and not db.task_waiting_on_email(task_id)
        and not db.task_waiting_on_sources(task_id)
    ):
        status = "done" if finish else "review"
        close_note = finish[:NOTE_MAX_CHARS] or None
        drop_session_cache(config, task)
        _settle_discovery(config, db, task, getattr(outcome, "branch", None))
        status = _finalize_source_mission(
            config, db, task_id, close_status=status, note=finish
        )
        if journal:
            journal.append(
                f"tâche #{task_id} — {status} (agent {agent})"
                + (f" : {finish[:160]}" if finish else ""),
                source="agency",
            )
        return {"agent": agent, "task_id": task_id, "finish": finish, "turns": _turns_of(outcome),
                "branch": getattr(outcome, "branch", None), "error": None,
                "close_status": status, "close_note": close_note}
    return {"agent": agent, "task_id": task_id, "finish": finish, "turns": _turns_of(outcome),
            "branch": getattr(outcome, "branch", None), "error": None}


def _finalize_source_mission(
    config: Config,
    db: Database,
    task_id: int,
    *,
    close_status: str,
    note: str | None = None,
) -> str:
    """Close a source mission from its structured outcome, never from text.

    A mission whose `payload.kind` is `resolver_source` must record its issue
    through the `finish_source` finish tool (which writes ``tasks.outcome`` and
    transitions the linked requests). If it closes without one, mark it failed
    with proof instead of guessing `review`/`done` from a note. When an outcome
    is already written, nothing is reclassified. Returns the close status to
    apply to the task row.
    """
    task = db.get_task(task_id)
    if task is None:
        return close_status
    try:
        payload = json.loads(task.get("payload") or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict) or payload.get("kind") != "resolver_source":
        return close_status
    if task.get("outcome"):
        return close_status

    detail = " ".join(str(note or "").split())[:300]
    proof = (
        f"mission source #{task_id} terminée sans finish_source "
        f"(statut de fermeture {close_status}, tasks.outcome vide)"
    )
    if detail:
        proof += f" : {detail}"
    from mnemosyne.resolver.source_requests import (
        mark_mission_failed,
        record_mission_outcome,
    )

    if close_status == "cancelled":
        summary = "mission annulée par l'opérateur"
        evidence = f"mission source #{task_id} annulée par l'opérateur"
        if detail and detail not in evidence:
            evidence += f" : {detail}"
        record_mission_outcome(
            db,
            task_id,
            outcome="cancelled",
            summary=summary,
            evidence=evidence,
        )
        log.info("mission source #%s annulée par l'opérateur → cancelled", task_id)
        return "cancelled"

    mark_mission_failed(db, task_id, proof)
    log.warning(
        "mission source #%s fermée sans finish_source → failed (%s)",
        task_id,
        close_status,
    )
    return "failed"


def _request_evidence_summary(request: dict) -> str:
    raw = request.get("evidence")
    try:
        evidence = json.loads(raw or "{}") if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        evidence = None
    if not isinstance(evidence, dict):
        return ""
    parts: list[str] = []
    summary = " ".join(str(evidence.get("summary") or "").split())
    proof = " ".join(str(evidence.get("evidence") or "").split())
    if summary:
        parts.append(summary)
    if proof and proof != summary:
        parts.append(f"preuve: {proof}")
    canonical = evidence.get("canonical_source_id")
    if canonical:
        parts.append(f"source canonique: {canonical}")
    verification = evidence.get("verification")
    if verification is not None:
        try:
            rendered = json.dumps(verification, ensure_ascii=False)
        except (TypeError, ValueError):
            rendered = str(verification)
        parts.append(f"vérification: {rendered[:200]}")
    actor = evidence.get("actor")
    if actor:
        parts.append(f"acteur: {actor}")
    return " ; ".join(parts)[:500]


def wake_next_resolver(db: Database, mailbox: Mailbox) -> int | None:
    """Post `[SOURCES READY]` to the oldest ready resolution, one per tick."""
    task = db.next_ready_resolver()
    if task is None:
        return None
    resolver_id = int(task["id"])
    requests = db.resolver_requests(resolver_id)
    lines = [
        "[SOURCES READY]",
        f"Les {len(requests)} source(s) demandée(s) sont terminales.",
    ]
    for request in requests:
        label = request.get("source_name") or request.get("source_id") or "source"
        line = f"- {label}: {request.get('status')}"
        pr_url = request.get("pr_url")
        if pr_url:
            pr_state = request.get("pr_state")
            line += (
                f" [PR {pr_url}"
                + (f", état {pr_state}" if pr_state else "")
                + "]"
            )
        details = _request_evidence_summary(request)
        if details:
            line += f" — {details}"
        elif request.get("note"):
            line += f" ({request.get('note')})"
        lines.append(line)
    lines.append("Relance le test de la phrase avec la meta API à jour.")
    mailbox.post("system", "resolver", "\n".join(lines), resolver_id)
    db.clear_resolver_ready(resolver_id)
    return resolver_id


async def _renew_own_loop(db: Database, interval_s: float = 60.0) -> None:
    """Keep our leases and job locks fresh for the whole activation.

    An activation has no wall cap: without renewal a long one would let another
    pilot (or the stale-job recovery) take over mid-flight.
    """
    while True:
        await asyncio.sleep(interval_s)
        try:
            db.renew_own()
        except Exception as exc:  # noqa: BLE001 - renewal must not kill the turn
            log.warning("lease renewal failed: %s", exc)


async def run_pending_once(
    config: Config,
    *,
    journal=None,
    vault_get=None,
    agents: tuple[str, ...] = ("coder", "browser"),
    lease: str = "agency",
    warmup_only: bool | None = None,
) -> dict | None:
    """Background activation: the running task continues first, else the oldest
    pending task starts. Called by the heartbeat. Idle => no agent, no cost.

    Returns the activation record (agent, task_id, finish, turns, branch) so
    callers can act on it — e.g. connect-next reads the branch to close the
    discovery lifecycle.

    Ping-pong is unlimited BY DESIGN: each activation is one job; the task
    stays 'running' until one of its sessions finishes with an empty mailbox.
    """
    db = Database(config.db_file())
    mailbox = Mailbox(db)
    if not db.try_lease(lease, ttl_s=AGENCY_LEASE_S, owner=f"heartbeat:{os.getpid()}"):
        return None
    held_agent: bool | None = False
    renew: asyncio.Task | None = None
    activation_lock = contextlib.AsyncExitStack()
    try:
        skipped: set[int] = set()
        while True:
            task = db.next_task(
                agents=agents, warmup=warmup_only, exclude_ids=skipped
            )
            if task is None:
                return None
            if task["status"] == "pending":
                agent = task["start_agent"]
                recipients = [r for r in mailbox.recipients(task["id"]) if r in WORKERS]
                agent = recipients[0] if recipients else agent
                messages = mailbox.pending_for(task["id"], agent)
            else:
                recipients = [r for r in mailbox.recipients(task["id"]) if r in WORKERS]
                if not recipients:
                    # no reply waiting: either the last activation ended cleanly and
                    # is about to close, or the process died mid-activation — either
                    # way, RESUME the starting agent's session (stirrup cache
                    # restores the exact state; the agent closes or continues).
                    agent = task["start_agent"]
                    messages = []
                else:
                    agent = recipients[0]
                    messages = mailbox.pending_for(task["id"], agent)
            held_agent = _acquire_agent_lease(db, agent)
            if held_agent is None:
                skipped.add(int(task["id"]))
                continue
            if agent == "coder" and not config.dev.enabled:
                # safety switch: the coder stays parked (the task keeps its place)
                log.warning(
                    "tâche #%s : codeur désactivé (dev.enabled=false) — activation reportée",
                    task["id"],
                )
                skipped.add(int(task["id"]))
                if held_agent:
                    db.release_own_lease(agent)
                    held_agent = False
                continue
            if config.dev.sources_freeze and _onboarding_task(task):
                # master switch: a source-onboarding task stays parked, whoever
                # posted it (queue, connexion leg leftovers, old `connect-next`)
                log.warning(
                    "tâche #%s : onboarding gelé (dev.sources_freeze) — activation reportée",
                    task["id"],
                )
                skipped.add(int(task["id"]))
                if held_agent:
                    db.release_own_lease(agent)
                    held_agent = False
                continue
            if agent == "browser":
                if not await _browser_cdp_ready(db, journal, task["id"]):
                    skipped.add(int(task["id"]))
                    if held_agent:
                        db.release_own_lease(agent)
                        held_agent = False
                    continue
                try:
                    await activation_lock.enter_async_context(
                        browser_session.cdp_activation_lock(
                            config.data_path, timeout_s=0.0
                        )
                    )
                except TimeoutError:
                    log.warning(
                        "tâche #%s : verrou CDP déjà tenu — activation navigateur reportée",
                        task["id"],
                    )
                    skipped.add(int(task["id"]))
                    if held_agent:
                        db.release_own_lease(agent)
                        held_agent = False
                    continue
                if not await _browser_cdp_ready(db, journal, task["id"]):
                    await activation_lock.aclose()
                    activation_lock = contextlib.AsyncExitStack()
                    skipped.add(int(task["id"]))
                    if held_agent:
                        db.release_own_lease(agent)
                        held_agent = False
                    continue
            break
        if task["status"] == "pending":
            # only now is the task really being worked on: a refused lease must
            # not leave a lying 'running' status behind
            db.set_task_status(task["id"], "running", agent=agent)
        note = (
            f"agency (fond) → agent {agent} : tâche #{task['id']} : "
            f"{len(messages)} message(s)"
        )
        log.info(note)
        if journal:
            journal.append(note, source="agency")
        renew = asyncio.create_task(_renew_own_loop(db))
        from mnemosyne.observatory import events

        token = events.use_context(db, events.task_session_id(task["id"]), agent)
        started = time.monotonic()
        events.record(
            "activation.start",
            {
                "agent": agent,
                "messages": len(messages),
                "task_id": task["id"],
                "objective": events.clip(task.get("objective"), 2000),
                "turn_cap": task.get("turn_cap"),
            },
        )
        try:
            result = await _activate_session(
                config, db, mailbox, journal, vault_get, agent, task, messages
            )
            events.record(
                "activation.end",
                {
                    "agent": agent,
                    "turns": result.get("turns"),
                    "branch": result.get("branch"),
                    "error": events.preview(result.get("error"), 400) or None,
                    "finish": events.clip(result.get("finish"), 2000),
                    "duration_s": round(time.monotonic() - started, 1),
                },
            )
            # The task closes AFTER the agent's activation.end: the observatory
            # then shows "fin d'activation" (browser) → "statut" (orchestrator).
            close_status = result.get("close_status")
            if close_status:
                db.set_task_status(
                    task["id"],
                    str(close_status),
                    note=result.get("close_note"),
                    agent=agent,
                )
            task_now = db.get_task(task["id"])
            events.record(
                "activation.returned",
                {
                    "agent": agent,
                    "task_id": task["id"],
                    "status": (task_now or {}).get("status"),
                },
                actor="orchestrator",
            )
            return result
        except BaseException as exc:
            events.record(
                "activation.end",
                {
                    "agent": agent,
                    "error": events.preview(exc, 400),
                    "duration_s": round(time.monotonic() - started, 1),
                },
            )
            task_now = db.get_task(task["id"])
            events.record(
                "activation.returned",
                {
                    "agent": agent,
                    "task_id": task["id"],
                    "status": (task_now or {}).get("status"),
                    "error": True,
                },
                actor="orchestrator",
            )
            raise
        finally:
            events.reset_context(token)
    finally:
        with contextlib.suppress(Exception):
            await activation_lock.aclose()
        if renew is not None:
            renew.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renew
        if held_agent:
            db.release_own_lease(agent)
        db.release_own_lease(lease)
        db.close()


async def drain_queue(
    config: Config,
    *,
    journal: Journal | None = None,
    vault_get=None,
) -> AgencyResult:
    """Run activations until the queue is empty. No handoff budget — the
    ping-pong runs to its end; Ctrl+C caches the open sessions, a later run
    resumes them."""
    result = AgencyResult(start="queue")
    while True:
        info = await run_pending_once(config, journal=journal, vault_get=vault_get)
        if info is None:
            break
        result.turns.append(info)
    return result


async def run_agency(
    config: Config,
    task: str,
    *,
    start: str | None = None,
    journal: Journal | None = None,
    vault_get=None,
) -> AgencyResult:
    """CLI pilot: enqueue the operator task, then drain the queue."""
    db = Database(config.db_file())
    target = start or pick_agent(task)
    db.enqueue_task(target, task)
    db.close()
    result = await drain_queue(config, journal=journal, vault_get=vault_get)
    result.start = target
    return result
