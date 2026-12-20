"""The two operator Kanbans: Le Résolveur and L'Atelier.

This is a read-only projection of the task/request tables. It does not drive
anything: the agents keep their mailbox/supervisor semantics. The board exists
to answer *where is the work?* without opening a session timeline.

Everything shown here comes from structured columns (`tasks.outcome`,
`tasks.pr_url`, `resolver_requests.status/pr_url/pr_state/evidence`). Free-text
notes are never parsed to decide an outcome.

Vocabulary (docs/NOMENCLATURE.md):
- une résolution = a resolver task (one sentence);
- une demande de source = one `resolver_requests` row;
- une mission de source = the coder/browser task referenced by that request.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from mnemosyne.db import Database
from mnemosyne.source_flags import active_flags, flag_summary

BOARDS = ("resolver", "atelier")

COLUMN_LABELS = {
    "queued": "En file",
    "running": "En cours",
    "waiting": "En attente",
    "done": "Terminé",
    "failed": "Échec",
}

RESOLVER_OUTCOMES = {
    "match": "Match",
    "partial": "Partiel",
    "no_match": "Abstention",
    "ambiguous": "Ambigu",
    "technique": "Technique",
    "budget": "Budget",
    "cancelled": "Annulé",
}

#: Terminal mission/request outcomes (shared vocabulary from the spec).
MISSION_OUTCOMES = {
    "added": "Source ajoutée",
    "covered": "Déjà couverte",
    "refused": "Refusée",
    "no_access": "Sans accès",
    "abandoned": "Abandonnée",
    "failed": "Échec",
    "cancelled": "Annulé",
}

WAITING_LABELS = {
    "operator": "Opérateur",
    "sources": "Sources",
    "email": "E-mail",
    "message": "Reprise",
}

WAITING_ORDER = ("operator", "sources", "email", "message")
RESOLVER_DONE_ORDER = ("match", "partial", "no_match", "ambiguous")
RESOLVER_FAILED_ORDER = ("technique", "budget", "cancelled")
MISSION_DONE_ORDER = ("added", "covered", "refused", "no_access", "abandoned")
MISSION_FAILED_ORDER = ("failed", "cancelled")

#: Requests still waiting on the agents or on a PR merge.
ACTIVE_REQUEST_STATES = ("open", "pr_open")


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _payload(task: dict) -> dict:
    return _json(task.get("payload"), {})


def _evidence(raw: Any) -> dict:
    """Parse the structured short evidence JSON of a request, never a note."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = raw
    if isinstance(parsed, dict):
        return parsed
    return {"summary": str(parsed)}


def _evidence_text(evidence: dict) -> str:
    if not evidence:
        return ""
    parts: list[str] = []
    summary = " ".join(str(evidence.get("summary") or "").split())
    proof = " ".join(str(evidence.get("evidence") or "").split())
    if summary:
        parts.append(summary)
    if proof and proof != summary:
        parts.append(proof)
    canonical = evidence.get("canonical_source_id")
    if canonical:
        parts.append(f"source canonique: {canonical}")
    verification = evidence.get("verification")
    if verification is not None:
        try:
            rendered = json.dumps(verification, ensure_ascii=False)
        except (TypeError, ValueError):
            rendered = str(verification)
        parts.append(f"vérification: {rendered}")
    return _short(" ; ".join(parts), 500)


def _fmt_time(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        return ""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _short(text: str, limit: int = 170) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _age_seconds(raw: Any, now: datetime) -> int | None:
    if not raw:
        return None
    try:
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return max(0, int((now - created.astimezone(UTC)).total_seconds()))


def _ask_waiting_item(ask: dict, now: datetime) -> dict:
    """Structured operator wait item; approval questions never expose email text."""
    kind = str(ask.get("kind") or "question")
    item: dict[str, Any] = {
        "type": "operator",
        "label": WAITING_LABELS["operator"],
        "detail": _short(ask.get("question") or "", 140),
        "kind": kind,
        "ask_id": ask.get("id"),
        "status": ask.get("status"),
        "created_at": ask.get("created_at"),
        "age_s": _age_seconds(ask.get("created_at"), now),
    }
    if kind == "email_approval":
        ref_id = ask.get("ref_id")
        item["detail"] = (
            f"Approbation e-mail — envoi #{ref_id}"
            if ref_id not in (None, "")
            else "Approbation e-mail"
        )
        item["ref_type"] = ask.get("ref_type")
        item["ref_id"] = ref_id
        try:
            send_id = int(ref_id) if ref_id not in (None, "") else None
        except (TypeError, ValueError):
            send_id = None
        item["approval"] = {
            "send_id": send_id,
            "expected_hash": ask.get("expected_hash"),
        }
    return item


def _email_wait_item(wait: dict, now: datetime) -> dict:
    item: dict[str, Any] = {
        "type": "email",
        "label": WAITING_LABELS["email"],
        "detail": _short(
            wait.get("reason") or wait.get("subject_contains") or "",
            140,
        ),
        "kind": "email_wait",
        "wait_id": wait.get("id"),
        "status": wait.get("status"),
        "created_at": wait.get("created_at"),
        "age_s": _age_seconds(wait.get("created_at"), now),
        "timeout_at": wait.get("timeout_at"),
    }
    return item


def _resolver_text(task: dict) -> tuple[str, str, float | None]:
    """(phrase, segment_id, start_s) from the frozen task payload."""
    payload = _payload(task)
    source = payload.get("corpus") or payload.get("label") or {}
    segment = source.get("segment") or {}
    text = str(source.get("text") or segment.get("text") or "").strip()
    segment_id = str(payload.get("segment_id") or source.get("id") or "")
    start_s = source.get("start_s", segment.get("start_s"))
    if not text:
        for line in str(task.get("objective") or "").splitlines():
            if line.startswith("Phrase :"):
                text = line.split(":", 1)[1].strip()
                break
    return text or "Résolution sans phrase", segment_id, start_s


def _resolver_segment(task: dict) -> str:
    return _resolver_text(task)[1]


def _task_outcome(task: dict) -> str | None:
    """Structured mission outcome; never inferred from a note or keywords."""
    outcome = str(task.get("outcome") or "").strip()
    if outcome in MISSION_OUTCOMES:
        return outcome
    status = str(task.get("status") or "")
    if status == "cancelled":
        return "cancelled"
    if status == "failed":
        return "failed"
    return None


def _request_outcome(request: dict) -> str | None:
    status = str(request.get("status") or "").strip()
    return status if status in MISSION_OUTCOMES else None


def _request_summary(request: dict) -> dict:
    evidence = _evidence(request.get("evidence"))
    return {
        "id": request.get("id"),
        "resolver_task_id": request.get("resolver_task_id"),
        "source_id": request.get("source_id"),
        "source_name": request.get("source_name"),
        "status": request.get("status"),
        "pr_url": request.get("pr_url"),
        "pr_state": request.get("pr_state"),
        "closed_by": request.get("closed_by"),
        "completed_at": request.get("completed_at"),
        "evidence": evidence,
        "evidence_summary": _evidence_text(evidence),
    }


def _has_agent_message(db: Database, task_id: int) -> bool:
    """True when a message is waiting for an agent, not an operator/email marker.

    Questions (`agent -> operator`) and e-mail wait markers (`agent -> email`)
    are parked states of their own; counting them as ``Reprise`` would show a
    spurious second wait on the board and in ``queue list``.
    """
    return any(
        recipient not in ("operator", "email")
        for recipient in db.pending_task_recipients(task_id)
    )


def _mission_waiting(db: Database, task: dict) -> tuple[list[dict], str | None]:
    waiting: list[dict] = []
    now = datetime.now(UTC)
    if str(task.get("status") or "") != "running":
        return waiting, None
    asks = db.pending_asks_for(int(task["id"]))
    if asks:
        waiting.append(_ask_waiting_item(asks[-1], now))
    email_wait = db.task_email_wait(int(task["id"]))
    if email_wait is not None:
        waiting.append(_email_wait_item(email_wait, now))
    if _has_agent_message(db, int(task["id"])):
        waiting.append(
            {
                "type": "message",
                "label": WAITING_LABELS["message"],
                "detail": "message en attente dans la boîte",
            }
        )
    return waiting, (waiting[0]["type"] if waiting else None)


def _column_for(status: str, waiting: list[dict], outcome: str | None) -> str:
    if status == "pending":
        return "queued"
    if status == "running":
        return "waiting" if waiting else "running"
    if status == "done":
        return "done"
    if status == "review":
        return "done"
    if status in ("failed", "cancelled"):
        return "failed"
    return "failed" if outcome else "running"


def _resolver_outcome(result: dict | None) -> str:
    if result is None:
        return "ambiguous"
    status = str(result.get("status") or "")
    return status if status in RESOLVER_OUTCOMES else "ambiguous"


def _resolver_agents(task: dict) -> list[str]:
    return ["resolver"]


def _mission_agents(db: Database, task: dict) -> list[str]:
    agents = db.task_activation_agents(int(task["id"]))
    start = str(task.get("start_agent") or "")
    if start and start not in agents:
        agents.insert(0, start)
    return agents or [start]


def _mission_title(task: dict, requests: list[dict]) -> str:
    payload = _payload(task)
    name = str(payload.get("source_name") or "").strip()
    if not name and requests:
        name = str(requests[0].get("source_name") or "").strip()
    if not name:
        name = str(payload.get("source_id") or "").strip()
    if not name and requests:
        name = str(requests[0].get("source_id") or "").strip()
    return f"Source : {name}" if name else f"Mission #{task['id']}"


def _mission_resolutions(
    db: Database, requests: list[dict], *, limit: int = 8
) -> list[dict]:
    out: list[dict] = []
    seen: set[int] = set()
    for request in requests:
        task_id = request.get("resolver_task_id")
        if task_id is None or int(task_id) in seen:
            continue
        seen.add(int(task_id))
        task = db.get_task(int(task_id))
        if task is None:
            continue
        text, segment_id, _ = _resolver_text(task)
        result = db.get_resolver_result(int(task_id))
        outcome = _resolver_outcome(result) if task.get("status") == "done" else None
        status = task.get("status")
        if status == "running" and (
            db.pending_asks_for(int(task_id))
            or db.pending_resolver_requests(int(task_id))
            or _has_agent_message(db, int(task_id))
        ):
            status = "waiting"
        out.append(
            {
                "task_id": int(task_id),
                "title": _short(text, 120),
                "segment_id": segment_id,
                "status": status,
                "outcome": outcome,
                "outcome_label": RESOLVER_OUTCOMES.get(outcome or ""),
            }
        )
        if len(out) >= limit:
            break
    return out


def _mission_card(
    db: Database,
    task: dict,
    requests: list[dict],
    *,
    include_resolutions: bool = True,
) -> dict:
    waiting, waiting_on = _mission_waiting(db, task)
    outcome = _task_outcome(task)
    agents = _mission_agents(db, task)
    resolutions = _mission_resolutions(db, requests) if include_resolutions else []
    request_views = [_request_summary(request) for request in requests]
    if request_views:
        # Structured request status is the fallback when the task row predates
        # `tasks.outcome`; free-text notes are still never read. It also wins
        # over an `added` task outcome once the request has terminally failed
        # or been cancelled (e.g. PR closed unmerged after finish_source).
        request_status = str(request_views[-1].get("status") or "")
        if request_status in MISSION_OUTCOMES:
            if outcome is None or (
                outcome == "added" and request_status != "added"
            ):
                outcome = request_status
    column = _column_for(str(task.get("status") or ""), waiting, outcome)
    source_id = next(
        (str(request.get("source_id")) for request in requests if request.get("source_id")),
        str(_payload(task).get("source_id") or ""),
    )
    latest_request = request_views[-1] if request_views else None
    pr_url = task.get("pr_url") or (
        latest_request.get("pr_url") if latest_request else None
    )
    pr_state = next(
        (view.get("pr_state") for view in reversed(request_views) if view.get("pr_state")),
        None,
    )
    evidence = latest_request.get("evidence") if latest_request else {}
    evidence_summary = (
        latest_request.get("evidence_summary") if latest_request else ""
    )
    resolution_count = len({r.get("resolver_task_id") for r in requests})
    return {
        "id": f"mission:{task['id']}",
        "kind": "mission",
        "task_id": int(task["id"]),
        "title": _mission_title(task, requests),
        "subtitle": (
            f"demandée par {resolution_count} résolution"
            + ("s" if resolution_count > 1 else "")
            if requests
            else "aucune résolution liée"
        ),
        "source_id": source_id,
        "agent": task.get("start_agent"),
        "current_agent": agents[-1] if agents else task.get("start_agent"),
        "agents": agents,
        "status": task.get("status"),
        "column": column,
        "waiting_on": waiting_on,
        "waiting": waiting,
        "outcome": outcome,
        "outcome_label": MISSION_OUTCOMES.get(outcome or ""),
        "pr_url": pr_url,
        "pr_state": pr_state,
        "evidence": evidence,
        "evidence_summary": evidence_summary,
        "requests": request_views,
        "created_at": task.get("created_at"),
        "updated_at": task.get("last_activation_at")
        or task.get("finished_at")
        or task.get("created_at"),
        "request_count": resolution_count,
        "resolutions": resolutions,
        "missions": [],
        "source_count": None,
        "links": {
            "session": f"task:{task['id']}",
            "resolver_requests": [request["id"] for request in requests if request.get("id")],
            "resolutions": [r["task_id"] for r in resolutions],
        },
    }


def _resolver_card(
    db: Database,
    task: dict,
    *,
    mission_cards: dict[int, dict],
) -> dict:
    text, segment_id, start_s = _resolver_text(task)
    requests = db.resolver_requests(int(task["id"]))
    active_requests = [
        request
        for request in requests
        if str(request.get("status") or "") in ACTIVE_REQUEST_STATES
    ]
    waiting: list[dict] = []
    now = datetime.now(UTC)
    status = str(task.get("status") or "")
    if status == "running":
        asks = db.pending_asks_for(int(task["id"]))
        if asks:
            waiting.append(_ask_waiting_item(asks[-1], now))
    if active_requests:
        detail_parts: list[str] = []
        pr_urls: list[str] = []
        pr_states: list[str] = []
        pr_open = False
        for request in active_requests:
            mission = mission_cards.get(int(request.get("agent_task_id") or 0))
            mission_label = f"mission #{request.get('agent_task_id')}"
            if mission is None:
                detail_parts.append(mission_label)
            else:
                suffix = ""
                if mission["waiting_on"] == "email":
                    suffix = " — e-mail"
                elif mission["waiting_on"] == "operator":
                    suffix = " — opérateur"
                detail_parts.append(f"{mission_label}{suffix}")
            if str(request.get("status") or "") == "pr_open":
                pr_open = True
                pr_url = str(request.get("pr_url") or "").strip()
                if pr_url:
                    pr_urls.append(pr_url)
                pr_state = str(request.get("pr_state") or "").strip()
                if pr_state:
                    pr_states.append(pr_state)
                bit = f"{mission_label} — PR en revue"
                if pr_url:
                    bit += f" ({pr_url})"
                detail_parts[-1] = bit
        item: dict[str, Any] = {
            "type": "sources",
            "label": WAITING_LABELS["sources"],
            "detail": " ; ".join(detail_parts),
        }
        if pr_open:
            item["pr_open"] = True
            item["pr_url"] = pr_urls[0] if pr_urls else None
            item["pr_state"] = pr_states[0] if pr_states else None
            item["badge"] = "PR en revue"
        waiting.append(item)
    if status == "running" and _has_agent_message(db, int(task["id"])):
        waiting.append(
            {
                "type": "message",
                "label": WAITING_LABELS["message"],
                "detail": "message en attente dans la boîte",
            }
        )

    result = db.get_resolver_result(int(task["id"]))
    outcome = _resolver_outcome(result) if status == "done" else None
    if status == "failed":
        outcome = "technique"
    elif status == "cancelled":
        outcome = "cancelled"
    column = _column_for(status, waiting, outcome)

    missions = []
    for request in requests:
        mission = mission_cards.get(int(request.get("agent_task_id") or 0))
        request_outcome = _request_outcome(request)
        outcome_key = (
            mission["outcome"] if mission is not None else request_outcome
        )
        evidence = _evidence(request.get("evidence"))
        missions.append(
            {
                "task_id": request.get("agent_task_id"),
                "request_id": request.get("id"),
                "source_id": request.get("source_id"),
                "status": mission["status"] if mission else request.get("status"),
                "request_status": request.get("status"),
                "column": mission["column"] if mission else None,
                "waiting_on": mission["waiting_on"] if mission else None,
                "outcome": outcome_key,
                "outcome_label": MISSION_OUTCOMES.get(outcome_key or ""),
                "pr_url": request.get("pr_url")
                or (mission.get("pr_url") if mission else None),
                "pr_state": request.get("pr_state")
                or (mission.get("pr_state") if mission else None),
                "evidence": evidence,
                "evidence_summary": _evidence_text(evidence),
                "agent": mission["current_agent"] if mission else None,
            }
        )

    pr_request = next(
        (request for request in reversed(requests) if request.get("pr_url")), None
    )

    subtitle = segment_id
    if start_s is not None:
        subtitle = f"{segment_id} · {_fmt_time(start_s)}" if segment_id else _fmt_time(start_s)

    return {
        "id": f"resolution:{task['id']}",
        "kind": "resolution",
        "task_id": int(task["id"]),
        "title": _short(text),
        "subtitle": subtitle,
        "source_id": None,
        "agent": "resolver",
        "current_agent": "resolver",
        "agents": _resolver_agents(task),
        "status": status,
        "column": column,
        "waiting_on": waiting[0]["type"] if waiting else None,
        "waiting": waiting,
        "outcome": outcome,
        "outcome_label": RESOLVER_OUTCOMES.get(outcome or ""),
        "pr_url": pr_request.get("pr_url") if pr_request else None,
        "pr_state": pr_request.get("pr_state") if pr_request else None,
        "created_at": task.get("created_at"),
        "updated_at": task.get("last_activation_at")
        or task.get("finished_at")
        or task.get("created_at"),
        "request_count": None,
        "source_count": len(requests),
        "missions": missions,
        "resolutions": [],
        "links": {
            "session": f"task:{task['id']}",
            "resolver_requests": [request["id"] for request in requests if request.get("id")],
            "missions": [mission["task_id"] for mission in missions if mission.get("task_id")],
        },
    }


def _columns(board: str) -> list[dict]:
    return [
        {"id": column, "label": label}
        for column, label in COLUMN_LABELS.items()
    ]


def _summarise(column: dict, cards: list[dict]) -> dict:
    column = dict(column)
    column["cards"] = cards
    column["count"] = len(cards)
    if column["id"] == "waiting":
        counts: dict[str, int] = {}
        for card in cards:
            for item in card.get("waiting") or []:
                key = item.get("type")
                if key:
                    counts[key] = counts.get(key, 0) + 1
        keys = list(WAITING_ORDER) + sorted(set(counts) - set(WAITING_ORDER))
        column["summary"] = [
            {"key": key, "label": WAITING_LABELS.get(key, key), "count": counts[key]}
            for key in keys
            if counts.get(key)
        ]
    elif column["id"] in ("done", "failed"):
        counts = {}
        for card in cards:
            key = card.get("outcome")
            if key:
                counts[key] = counts.get(key, 0) + 1
        kind = cards[0].get("kind") if cards else "resolution"
        if column["id"] == "done":
            order = MISSION_DONE_ORDER if kind == "mission" else RESOLVER_DONE_ORDER
        else:
            order = MISSION_FAILED_ORDER if kind == "mission" else RESOLVER_FAILED_ORDER
        labels = MISSION_OUTCOMES if kind == "mission" else RESOLVER_OUTCOMES
        keys = list(order) + sorted(set(counts) - set(order))
        column["summary"] = [
            {
                "key": key,
                "label": next(
                    (card.get("outcome_label") for card in cards if card.get("outcome") == key),
                    labels.get(key, key),
                ),
                "count": counts[key],
            }
            for key in keys
            if counts.get(key)
        ]
    else:
        column["summary"] = []
    return column


def _source_states(db: Database, flags: dict[str, Any]) -> list[dict]:
    """Structured catalog state (identity/health/flags) from the DB."""
    out: list[dict] = []
    for record in sorted(db.list_sources(), key=lambda row: str(row.get("id") or "")):
        source_id = str(record.get("id") or "")
        descriptor = record.get("descriptor") or {}
        flag = flags.get(source_id)
        out.append(
            {
                "id": source_id,
                "name": descriptor.get("name"),
                "enabled": bool(descriptor.get("enabled")),
                "aliases": list(descriptor.get("aliases") or []),
                "profile_of": descriptor.get("profile_of"),
                "state": record.get("state"),
                "failure_count": int(record.get("failure_count") or 0),
                "last_error": record.get("last_error"),
                "temporary_flag": (
                    flag_summary(source_id, flag) if flag is not None else None
                ),
            }
        )
    return out


def build_board(db: Database, board: str) -> dict:
    """Build one of the two read-only boards."""
    if board not in BOARDS:
        raise ValueError(f"unknown board: {board}")
    requests = db.all_resolver_requests()
    groups: dict[int, list[dict]] = {}
    for request in requests:
        task_id = request.get("agent_task_id")
        if task_id is None:
            continue
        groups.setdefault(int(task_id), []).append(request)

    mission_cards: dict[int, dict] = {}
    for task_id, task_requests in groups.items():
        task = db.get_task(task_id)
        if task is None:
            continue
        mission_cards[task_id] = _mission_card(db, task, task_requests)

    if board == "resolver":
        tasks = [
            task
            for task in db.list_tasks(limit=2000)
            if task.get("start_agent") == "resolver"
            and task.get("status") != "archived"
        ]
        cards = [_resolver_card(db, task, mission_cards=mission_cards) for task in tasks]
    else:
        tasks = [
            task
            for task in db.list_tasks(limit=2000)
            if task.get("start_agent") in ("coder", "browser")
            and task.get("status") != "archived"
            # Warmups are browser sessions, not Atelier missions: they have no
            # source, no resolver request and no outcome to show on this board.
            and _payload(task).get("kind") != "warmup"
        ]
        cards = [
            _mission_card(db, task, groups.get(int(task["id"]), []))
            for task in tasks
        ]

    columns = _columns(board)
    by_column = {column["id"]: [] for column in columns}
    for card in cards:
        by_column.setdefault(card["column"], []).append(card)
    for column in columns:
        column_cards = by_column.get(column["id"], [])
        column_cards.sort(
            key=lambda card: str(card.get("updated_at") or ""), reverse=True
        )

    flags = active_flags()
    records = {str(record["id"]): record for record in db.list_sources()}
    return {
        "board": board,
        "generated_at": datetime.now(UTC).isoformat(),
        "temporary_flags": [
            {
                **flag_summary(source_id, flag),
                "name": (records.get(source_id, {}).get("descriptor") or {}).get("name"),
            }
            for source_id, flag in sorted(flags.items())
        ],
        "sources": _source_states(db, flags),
        "columns": [
            _summarise(column, by_column.get(column["id"], [])) for column in columns
        ],
        "cards": cards,
    }
