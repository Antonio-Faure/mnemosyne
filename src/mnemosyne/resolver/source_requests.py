"""Structured lifecycle for resolver source requests and Atelier missions.

All state transitions are deterministic and persisted first in SQLite. A
request is active only in ``open`` or ``pr_open``; every other status is
terminal and never reopens automatically.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from mnemosyne.db import Database
from mnemosyne.logger import get_logger
from mnemosyne.util import utcnow_iso

log = get_logger("resolver.source_requests")

_PR_URL_RE = re.compile(
    r"^https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?$"
)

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


def _evidence_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {"raw": raw} if raw else {}
    return parsed


def _updated_evidence(
    raw: Any,
    *,
    proof: str,
    summary: str | None = None,
    canonical_source_id: str | None = None,
    pr_url: str | None = None,
    **extra: Any,
) -> str:
    payload = _evidence_dict(raw)
    previous = str(payload.get("evidence") or "").strip()
    if proof and proof not in previous:
        payload["evidence"] = f"{previous} — {proof}" if previous else proof
    if summary:
        payload["summary"] = summary
    elif not payload.get("summary"):
        payload["summary"] = proof
    payload.setdefault("verification", None)
    if canonical_source_id and not payload.get("canonical_source_id"):
        payload["canonical_source_id"] = canonical_source_id
    if pr_url and "pr_url" not in payload:
        payload["pr_url"] = pr_url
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
            # A new active request cancels any stale ready flag on the
            # resolution: it is parked until every linked request is terminal.
            db._conn.execute(
                "UPDATE tasks SET ready_at = NULL WHERE id = ?",
                (resolver_task_id,),
            )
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
        parent = db._conn.execute(
            "SELECT status, pr_url, pr_state, evidence FROM resolver_requests "
            "WHERE agent_task_id = ? AND status = 'pr_open' "
            "ORDER BY id DESC LIMIT 1",
            (agent_task_id,),
        ).fetchone()
        if parent is not None:
            status = "pr_open"
            pr_url = parent["pr_url"]
            pr_state = parent["pr_state"] or "open"
            evidence = parent["evidence"]
        else:
            status = "open"
            pr_url = None
            pr_state = None
            evidence = None
        try:
            cur = db._conn.execute(
                """INSERT INTO resolver_requests
                   (resolver_task_id, sentence_id, source_id, source_name,
                    agent_task_id, status, created_at, requested_source_id,
                    profile_of, api_url, verification_query, pr_url, pr_state,
                    evidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    resolver_task_id,
                    sentence_id,
                    source_id,
                    source_name,
                    agent_task_id,
                    status,
                    now,
                    requested,
                    profile_of,
                    api_url,
                    verification_query,
                    pr_url,
                    pr_state,
                    evidence,
                ),
            )
            request_id = int(cur.lastrowid)
            db._conn.commit()
        except Exception:
            db._conn.rollback()
            raise
    return request_id


def _apply_outcome(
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
    return _apply_outcome(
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
    return _apply_outcome(
        db,
        agent_task_id,
        outcome="failed",
        summary=reason or "mission en échec",
        evidence=reason or "",
        pr_url=None,
        canonical_source_id=None,
        verification=None,
    )


def cancel_request_with_status(
    db: Database,
    request_id: int,
    *,
    actor: str,
    reason: str,
) -> tuple[int, bool] | None:
    """Cancel an active request; return `(resolver_task_id, armed)`.

    `armed` is True only when the resolution really was re-armed (no other
    active source request left). Returns None when the request does not exist
    or is already terminal.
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
    armed = db.mark_resolver_ready_if_idle(resolver_task_id)
    return resolver_task_id, armed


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
    cancelled = cancel_request_with_status(
        db, request_id, actor=actor, reason=reason
    )
    return cancelled[0] if cancelled is not None else None


def mark_resolver_ready_if_idle(db: Database, resolver_task_id: int) -> bool:
    """Arm a resolution when it has no active source request left."""
    return db.mark_resolver_ready_if_idle(resolver_task_id)


def _normalized_flags(
    flags: dict[str, Any] | Iterable[str] | None,
) -> set[str]:
    if flags is None:
        try:
            from mnemosyne.source_flags import active_flags

            flags = active_flags()
        except Exception:  # noqa: BLE001 - a broken flag file must not block sync
            flags = {}
    if isinstance(flags, dict):
        keys = flags.keys()
    else:
        keys = flags
    return {str(key or "").strip().lower() for key in keys if str(key or "").strip()}


def apply_catalog_sources(
    db: Database,
    descriptors: Iterable[Any],
    flags: dict[str, Any] | Iterable[str] | None = None,
) -> list[int]:
    """Transition ``pr_open`` requests whose source is now available to ``added``.

    A source is available only when its own descriptor is enabled (no
    inheritance from ``profile_of``) and neither its id nor its alias is
    flagged. Returns the resolver task ids newly armed for wake-up.
    """
    flagged = _normalized_flags(flags)
    available: dict[str, str] = {}
    for descriptor in descriptors:
        source_id = str(getattr(descriptor, "id", "") or "").strip().lower()
        if not source_id or not bool(getattr(descriptor, "enabled", False)):
            continue
        if source_id in flagged:
            continue
        available[source_id] = source_id
        for alias in getattr(descriptor, "aliases", []) or []:
            normalized = str(alias or "").strip().lower()
            if normalized and normalized not in flagged:
                available.setdefault(normalized, source_id)

    now = utcnow_iso()
    resolver_ids: set[int] = set()
    with db._lock:
        rows = db._conn.execute(
            "SELECT id, resolver_task_id, source_id, requested_source_id, "
            "evidence, pr_url FROM resolver_requests "
            "WHERE status = 'pr_open' ORDER BY id ASC"
        ).fetchall()
        for row in rows:
            raw_id = str(
                row["source_id"] or row["requested_source_id"] or ""
            ).strip().lower()
            canonical = available.get(raw_id)
            if not canonical:
                continue
            proof = (
                f"source `{canonical}` disponible dans le catalogue "
                "(activée, non flaggée)"
            )
            evidence = _updated_evidence(
                row["evidence"],
                proof=proof,
                canonical_source_id=canonical,
                pr_url=row["pr_url"],
                catalog=proof,
            )
            db._conn.execute(
                "UPDATE resolver_requests SET status = 'added', completed_at = ?, "
                "closed_by = 'catalog', evidence = ? "
                "WHERE id = ? AND status = 'pr_open'",
                (now, evidence, int(row["id"])),
            )
            resolver_ids.add(int(row["resolver_task_id"]))
        db._conn.commit()

    armed: list[int] = []
    for resolver_id in sorted(resolver_ids):
        if db.mark_resolver_ready_if_idle(resolver_id):
            armed.append(resolver_id)
    return armed


def _github_headers(config: Any) -> dict[str, str]:
    token = os.environ.get("GITHUB_TOKEN")
    try:
        from mnemosyne.vault import Vault

        if config.vault_file.exists():
            token = Vault(config.vault_file).get("github_token") or token
    except Exception:  # noqa: BLE001 - missing/broken vault never blocks refresh
        pass
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "mnemosyne",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def _default_fetch(method: str, url: str, headers: dict[str, str]) -> Any:
    import httpx

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.request(method, url, headers=headers)
        if response.status_code >= 400:
            raise RuntimeError(f"GitHub API HTTP {response.status_code}")
        return response.json()


def _parse_pr_url(url: str) -> tuple[str, str, str] | None:
    match = _PR_URL_RE.match(str(url or "").strip())
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3)


def _touches_source(files: list[Any]) -> bool:
    for entry in files:
        if isinstance(entry, dict):
            filename = str(entry.get("filename") or "")
        else:
            filename = str(entry or "")
        path = filename.strip()
        while path.startswith("./"):
            path = path[2:]
        path = path.lstrip("/")
        if path.startswith("config/sources/") and path.endswith((".yaml", ".yml")):
            return True
        if path.startswith("src/mnemosyne/sources/") and path.endswith(".py"):
            return True
    return False


async def _call_fetch(
    fetch: Callable[[str, str, dict[str, str]], Awaitable[Any]],
    method: str,
    url: str,
    headers: dict[str, str],
) -> Any:
    result = await fetch(method, url, headers)
    if isinstance(result, dict):
        if result.get("_error"):
            raise RuntimeError(str(result["_error"]))
        if "error" in result and not any(
            key in result for key in ("state", "files", "merged")
        ):
            raise RuntimeError(str(result["error"]))
    return result


_FILES_PER_PAGE = 100
_MAX_FILES_PAGES = 20


async def _fetch_pr_files(
    fetch: Callable[[str, str, dict[str, str]], Awaitable[Any]],
    base_url: str,
    headers: dict[str, str],
) -> list[Any] | None:
    """Return every changed file of a PR, iterating bounded API pages.

    GitHub returns at most 30 files per page by default; ``per_page=100`` and
    a bounded page loop keep a descriptor/connector on page 2+ discoverable.
    Returns ``None`` when any page response is unusable (state stays unchanged).
    """
    collected: list[Any] = []
    for page in range(1, _MAX_FILES_PAGES + 1):
        url = (
            f"{base_url}/files?per_page={_FILES_PER_PAGE}&page={page}"
        )
        files_data = await _call_fetch(fetch, "GET", url, headers)
        if isinstance(files_data, dict):
            files = files_data.get("files")
        elif isinstance(files_data, list):
            files = files_data
        else:
            return None
        if not isinstance(files, list):
            return None
        collected.extend(files)
        if len(files) < _FILES_PER_PAGE:
            return collected
    return collected


def _set_pr_state(db: Database, request_ids: list[int], pr_state: str) -> None:
    if not request_ids:
        return
    with db._lock:
        for request_id in request_ids:
            db._conn.execute(
                "UPDATE resolver_requests SET pr_state = ? "
                "WHERE id = ? AND status = 'pr_open'",
                (pr_state, request_id),
            )
        db._conn.commit()


def _fail_pr_requests(
    db: Database,
    request_ids: list[int],
    *,
    pr_state: str,
    proof: str,
    now: str,
) -> set[int]:
    resolver_ids: set[int] = set()
    with db._lock:
        for request_id in request_ids:
            row = db._conn.execute(
                "SELECT id, resolver_task_id, status, evidence, pr_url "
                "FROM resolver_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            if row is None or row["status"] != "pr_open":
                continue
            evidence = _updated_evidence(
                row["evidence"],
                proof=proof,
                summary=proof,
                pr_url=row["pr_url"],
                pr_state=pr_state,
                closed_by="github",
            )
            db._conn.execute(
                "UPDATE resolver_requests SET status = 'failed', pr_state = ?, "
                "completed_at = ?, closed_by = 'github', evidence = ? "
                "WHERE id = ? AND status = 'pr_open'",
                (pr_state, now, evidence, int(request_id)),
            )
            resolver_ids.add(int(row["resolver_task_id"]))
        db._conn.commit()
    return resolver_ids


async def refresh_pr_states(
    config: Any,
    db: Database,
    *,
    fetch: Callable[[str, str, dict[str, str]], Awaitable[Any]] | None = None,
) -> list[int]:
    """Synchronize ``pr_open`` requests with GitHub PR state and files.

    Only requests with ``status = 'pr_open'`` are inspected. Network or API
    errors leave the request untouched. Returns the resolver task ids newly
    armed because their linked requests all became terminal.
    """
    fetch_fn = fetch or _default_fetch
    rows = db.pr_open_requests()
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        pr_url = str(row.get("pr_url") or "").strip()
        if pr_url:
            groups.setdefault(pr_url, []).append(row)
    if not groups:
        return []

    headers = _github_headers(config)
    armed_resolvers: set[int] = set()
    for pr_url, group in groups.items():
        parsed = _parse_pr_url(pr_url)
        if parsed is None:
            continue
        owner, repo, number = parsed
        base_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}"
        try:
            data = await _call_fetch(fetch_fn, "GET", base_url, headers)
        except Exception as exc:  # noqa: BLE001 - network failure leaves state
            log.debug("GitHub PR lookup failed for %s: %s", pr_url, exc)
            continue
        if not isinstance(data, dict) or not data.get("state"):
            continue

        state = str(data.get("state") or "").lower()
        merged = bool(data.get("merged"))
        request_ids = [int(row["id"]) for row in group]
        if state == "open":
            _set_pr_state(db, request_ids, "open")
        elif state == "closed" and not merged:
            armed_resolvers |= _fail_pr_requests(
                db,
                request_ids,
                pr_state="closed",
                proof="PR GitHub fermée sans merge",
                now=utcnow_iso(),
            )
        elif state == "merged" or (state == "closed" and merged):
            # A merged PR already verified as touching a source stays parked
            # until catalog sync: no need to re-fetch its files every tick.
            if all(str(row.get("pr_state") or "") == "merged" for row in group):
                continue
            try:
                files = await _fetch_pr_files(fetch_fn, base_url, headers)
            except Exception as exc:  # noqa: BLE001 - keep previous state
                log.debug("GitHub PR files lookup failed for %s: %s", pr_url, exc)
                continue
            if files is None:
                continue
            if _touches_source(files):
                _set_pr_state(db, request_ids, "merged")
            else:
                armed_resolvers |= _fail_pr_requests(
                    db,
                    request_ids,
                    pr_state="merged",
                    proof=(
                        "PR GitHub mergée sans descripteur de source "
                        "ni connecteur enregistré"
                    ),
                    now=utcnow_iso(),
                )

    armed: list[int] = []
    for resolver_id in sorted(armed_resolvers):
        if db.mark_resolver_ready_if_idle(resolver_id):
            armed.append(resolver_id)
    return armed
