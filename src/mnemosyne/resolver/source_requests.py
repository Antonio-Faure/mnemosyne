"""Structured lifecycle for resolver source requests and Atelier missions.

All state transitions are deterministic and persisted first in SQLite. A
request is active only in ``open`` or ``pr_open``; every other status is
terminal and never reopens automatically.
"""

from __future__ import annotations

import json
from typing import Any

from mnemosyne.db import Database
from mnemosyne.util import utcnow_iso

ACTIVE_STATES = {"open", "pr_open"}
TERMINAL_STATES = {
    "added",
    "covered",
    "refused",
    "no_access",
    "abandoned",
    "failed",
    "cancelled",
}


def _evidence_json(
    summary: str,
    evidence: str,
    *,
    verification: Any = None,
    canonical_source_id: str | None = None,
    pr_url: str | None = None,
    **extra: Any,
) -> str:
    payload: dict[str, Any] = {
        "summary": summary,
        "evidence": evidence,
        "verification": verification,
        "canonical_source_id": canonical_source_id,
        "pr_url": pr_url,
    }
    for key, value in extra.items():
        if value is not None:
            payload[key] = value
    return json.dumps(payload, ensure_ascii=False)


def create_source_mission(
    db: Database,
    *,
    resolver_task_id: int,
    sentence_id: str | None,
    source_id: str,
    source_name: str | None,
    requested_source_id: str | None = None,
    profile_of: str | None = None,
    api_url: str = "",
    verification_query: str = "",
    reason: str = "",
    agent: str = "coder",
    objective: str,
) -> tuple[int, int]:
    """Create the mission task and its resolver request in one transaction."""
    now = utcnow_iso()
    requested = requested_source_id or source_id
    payload = {
        "kind": "resolver_source",
        "resolver_task_id": resolver_task_id,
        "sentence_id": sentence_id,
        "source_id": source_id,
        "source_name": source_name,
        "requested_source_id": requested,
        "profile_of": profile_of,
        "api_url": api_url,
        "verification_query": verification_query,
        "reason": reason,
    }
    with db._lock:
        try:
            cur = db._conn.execute(
                """INSERT INTO tasks
                   (start_agent, objective, turn_cap, payload, status, created_at,
                    source_id)
                   VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
                (
                    agent,
                    objective,
                    None,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    source_id,
                ),
            )
            task_id = int(cur.lastrowid)
            db._open_task_session(task_id, agent, objective, None, payload, now)
            cur = db._conn.execute(
                """INSERT INTO resolver_requests
                   (resolver_task_id, sentence_id, source_id, source_name,
                    agent_task_id, status, created_at, requested_source_id,
                    profile_of, api_url, verification_query)
                   VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)""",
                (
                    resolver_task_id,
                    sentence_id,
                    source_id,
                    source_name,
                    task_id,
                    now,
                    requested,
                    profile_of,
                    api_url,
                    verification_query,
                ),
            )
            request_id = int(cur.lastrowid)
            db._conn.commit()
        except Exception:
            db._conn.rollback()
            raise
    return task_id, request_id


def link_existing_mission(
    db: Database,
    *,
    resolver_task_id: int,
    sentence_id: str | None,
    source_id: str,
    source_name: str | None,
    agent_task_id: int,
) -> int:
    """Link another resolution to an existing mission without a new task."""
    now = utcnow_iso()
    with db._lock:
        task_row = db._conn.execute(
            "SELECT payload FROM tasks WHERE id = ?", (agent_task_id,)
        ).fetchone()
        if task_row is None:
            raise ValueError(f"mission #{agent_task_id} introuvable")
        try:
            mission_payload = json.loads(task_row["payload"] or "{}")
        except (TypeError, ValueError):
            mission_payload = {}
        if not isinstance(mission_payload, dict):
            mission_payload = {}
        requested = mission_payload.get("requested_source_id") or source_id
        profile_of = mission_payload.get("profile_of")
        api_url = str(mission_payload.get("api_url") or "")
        verification_query = str(mission_payload.get("verification_query") or "")
        try:
            cur = db._conn.execute(
                """INSERT INTO resolver_requests
                   (resolver_task_id, sentence_id, source_id, source_name,
                    agent_task_id, status, created_at, requested_source_id,
                    profile_of, api_url, verification_query)
                   VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)""",
                (
                    resolver_task_id,
                    sentence_id,
                    source_id,
                    source_name,
                    agent_task_id,
                    now,
                    requested,
                    profile_of,
                    api_url,
                    verification_query,
                ),
            )
            request_id = int(cur.lastrowid)
            db._conn.commit()
        except Exception:
            db._conn.rollback()
            raise
    return request_id


def _apply_mission_outcome(
    db: Database,
    agent_task_id: int,
    *,
    outcome: str,
    summary: str,
    evidence: str,
    pr_url: str | None,
    canonical_source_id: str | None,
    verification: Any,
) -> list[int]:
    if outcome not in TERMINAL_STATES:
        raise ValueError(f"invalid mission outcome: {outcome!r}")
    now = utcnow_iso()
    with_pr = outcome == "added" and bool(pr_url)
    request_status = "pr_open" if with_pr else outcome
    request_pr = pr_url if with_pr else None
    evidence_blob = _evidence_json(
        summary or "",
        evidence or "",
        verification=verification,
        canonical_source_id=canonical_source_id,
        pr_url=request_pr,
    )
    with db._lock:
        rows = db._conn.execute(
            "SELECT id, resolver_task_id FROM resolver_requests "
            "WHERE agent_task_id = ? AND status IN ('open', 'pr_open') "
            "ORDER BY id ASC",
            (agent_task_id,),
        ).fetchall()
        resolver_ids = sorted({int(row["resolver_task_id"]) for row in rows})
        db._conn.execute(
            "UPDATE tasks SET outcome = ?, pr_url = ? WHERE id = ?",
            (outcome, pr_url if outcome == "added" else None, agent_task_id),
        )
        for row in rows:
            if with_pr:
                db._conn.execute(
                    "UPDATE resolver_requests SET status = ?, pr_state = 'open', "
                    "pr_url = ?, evidence = ?, completed_at = NULL WHERE id = ?",
                    (request_status, request_pr, evidence_blob, int(row["id"])),
                )
            else:
                db._conn.execute(
                    "UPDATE resolver_requests SET status = ?, pr_state = NULL, "
                    "pr_url = NULL, evidence = ?, completed_at = ? WHERE id = ?",
                    (request_status, evidence_blob, now, int(row["id"])),
                )
        db._conn.commit()
    return [
        resolver_id
        for resolver_id in resolver_ids
        if db.mark_resolver_ready_if_idle(resolver_id)
    ]


def record_mission_outcome(
    db: Database,
    agent_task_id: int,
    *,
    outcome: str,
    summary: str,
    evidence: str,
    pr_url: str | None = None,
    canonical_source_id: str | None = None,
    verification: Any = None,
) -> list[int]:
    """Record a mission's structured outcome and update linked requests.

    ``added`` with a ``pr_url`` parks the requests in ``pr_open``; every other
    outcome (and ``added`` without a PR) is terminal. Returns the resolver ids
    armed for wake-up because they have no active request left.
    """
    return _apply_mission_outcome(
        db,
        agent_task_id,
        outcome=outcome,
        summary=summary,
        evidence=evidence,
        pr_url=pr_url,
        canonical_source_id=canonical_source_id,
        verification=verification,
    )


def mark_mission_failed(
    db: Database, agent_task_id: int, reason: str
) -> list[int]:
    """Mark a mission and its active requests failed; return armed resolvers."""
    return _apply_mission_outcome(
        db,
        agent_task_id,
        outcome="failed",
        summary=reason or "mission en échec",
        evidence=reason or "",
        pr_url=None,
        canonical_source_id=None,
        verification=None,
    )


def cancel_request(
    db: Database,
    request_id: int,
    *,
    actor: str,
    reason: str,
) -> int | None:
    """Cancel an active (open/pr_open) request; returns its resolver task id.

    Returns None when the request does not exist or is already terminal.
    """
    now = utcnow_iso()
    with db._lock:
        row = db._conn.execute(
            "SELECT id, resolver_task_id, status, pr_url FROM resolver_requests "
            "WHERE id = ?",
            (request_id,),
        ).fetchone()
        if row is None or row["status"] not in ACTIVE_STATES:
            return None
        resolver_task_id = int(row["resolver_task_id"])
        evidence = _evidence_json(
            reason or "demande annulée",
            reason or "",
            pr_url=row["pr_url"],
            actor=actor,
        )
        db._conn.execute(
            "UPDATE resolver_requests SET status = 'cancelled', completed_at = ?, "
            "closed_by = ?, evidence = ? "
            "WHERE id = ? AND status IN ('open', 'pr_open')",
            (now, actor, evidence, request_id),
        )
        db._conn.commit()
    db.mark_resolver_ready_if_idle(resolver_task_id)
    return resolver_task_id


def mark_resolver_ready_if_idle(db: Database, resolver_task_id: int) -> bool:
    """Arm a resolution when it has no active source request left."""
    return db.mark_resolver_ready_if_idle(resolver_task_id)
