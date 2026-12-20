"""Durable outgoing email sends: canonical hash, approvals and transitions.

One active send per task (``draft``, ``pending_approval``, ``approved`` or
``sending``) is enforced by the partial unique index on ``email_sends``.  Every
write helper takes ``commit: bool = True`` so callers (the operator question
lifecycle) can compose several writes in one SQLite transaction with
``commit=False`` and commit/rollback once.

Rows returned by `get_send`/`active_send` and the write helpers are plain dicts
of the ``email_sends`` row; ``to_addresses``/``cc_addresses`` are JSON arrays.
No event payload ever carries the body or recipient addresses.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from mnemosyne.db import Database
from mnemosyne.observatory import events
from mnemosyne.util import utcnow_iso

EMAIL_ACTIVE_STATUSES = frozenset({"draft", "pending_approval", "approved", "sending"})
EMAIL_TERMINAL_STATUSES = frozenset(
    {"sent", "bounced", "failed", "rejected", "cancelled"}
)

#: statuses where `edit_draft` may rewrite the message
_EDITABLE_STATUSES = frozenset({"draft", "pending_approval", "rejected"})


def _normalize_line_endings(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _normalize_address(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"adresse e-mail invalide : {value!r}")
    address = value.strip().lower()
    local, sep, domain = address.partition("@")
    if (
        not address
        or not sep
        or not local
        or not domain
        or "@" in domain
        or any(ch.isspace() or ch in "<>,;\"()" for ch in address)
    ):
        raise ValueError(f"adresse e-mail invalide : {value!r}")
    return address


def _normalize_addresses(
    value: Any, *, field: str, allow_empty: bool
) -> list[str]:
    if value is None:
        if allow_empty:
            return []
        raise ValueError(f"{field} ne peut pas être vide")
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{field} doit être une liste d'adresses e-mail")
    addresses = [_normalize_address(item) for item in value]
    if not addresses and not allow_empty:
        raise ValueError(f"{field} ne peut pas être vide")
    return addresses


def canonical_message_hash(
    to: Sequence[str], cc: Sequence[str], subject: str, body: str
) -> str:
    """SHA-256 of the canonical outgoing message ``{to, cc, subject, body}``.

    Addresses are stripped/lowercased, line endings normalised to ``\\n`` and
    recipient order preserved.  Any change to any field changes the hash and
    therefore invalidates a previous approval.
    """
    to_norm = _normalize_addresses(to, field="to", allow_empty=False)
    cc_norm = _normalize_addresses(cc, field="cc", allow_empty=True)
    payload = {
        "to": to_norm,
        "cc": cc_norm,
        "subject": _normalize_line_endings(subject),
        "body": _normalize_line_endings(body),
    }
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _transaction(db: Database, commit: bool) -> Iterator[None]:
    """Run write statements atomically; only `commit=True` commits.

    If the caller already opened a transaction (composition with
    ``commit=False``), a SAVEPOINT isolates this function's partial writes so a
    failure rolls them back without discarding the caller's earlier work.
    """
    with db._lock:
        nested = db._conn.in_transaction
        if nested:
            db._conn.execute("SAVEPOINT email_store")
        try:
            yield
        except Exception:
            if nested:
                db._conn.execute("ROLLBACK TO SAVEPOINT email_store")
                db._conn.execute("RELEASE SAVEPOINT email_store")
                raise
            if db._conn.in_transaction:
                db._conn.rollback()
            raise
        else:
            if nested:
                db._conn.execute("RELEASE SAVEPOINT email_store")
            if commit:
                db._conn.commit()


def _fetch_send(db: Database, send_id: int):
    return db._conn.execute(
        "SELECT * FROM email_sends WHERE id = ?", (send_id,)
    ).fetchone()


def _require_send(db: Database, send_id: int):
    row = _fetch_send(db, send_id)
    if row is None:
        raise ValueError(f"envoi e-mail #{send_id} introuvable")
    return row


def _emit(kind: str, send: dict, **extra: Any) -> None:
    payload = {
        "send_id": int(send["id"]),
        "task_id": int(send["task_id"]),
        "status": send["status"],
        "message_hash": send["message_hash"],
    }
    payload.update(extra)
    events.record(kind, payload, actor=send.get("agent"))


def _close_email_approval_asks(
    db: Database, send: dict, *, now: str, reason: str
) -> list[dict[str, Any]]:
    """Close pending `email_approval` asks of a send and mark their markers.

    Runs inside the caller's transaction so editing a draft can never leave an
    open approval question (or its agent -> operator marker) behind. Returns
    the closed rows so the caller can emit ``ask.closed`` after commit.
    """
    rows = db._conn.execute(
        """SELECT id, message_id, agent, kind, ref_type, ref_id
           FROM operator_asks
           WHERE kind = 'email_approval' AND status = 'pending'
             AND (CAST(ref_id AS TEXT) = ? OR id = ?)""",
        (str(send["id"]), str(send["approval_ask_id"] or "")),
    ).fetchall()
    closed: list[dict[str, Any]] = []
    for ask in rows:
        cur = db._conn.execute(
            """UPDATE operator_asks
               SET status = 'cancelled', closed_at = ?, closed_by = ?,
                   close_reason = ?
               WHERE id = ? AND status = 'pending'""",
            (now, "draft", reason, ask["id"]),
        )
        if not cur.rowcount:
            continue
        marker_id = ask["message_id"]
        if marker_id is not None:
            db._conn.execute(
                """UPDATE messages
                   SET status = 'handled', handled_at = ?, note = ?
                   WHERE id = ? AND status = 'pending'""",
                (now, "question fermée — brouillon modifié", int(marker_id)),
            )
        closed.append(dict(ask))
    return closed


def create_draft(
    db: Database,
    *,
    task_id: int,
    agent: str,
    account: str,
    to: Sequence[str],
    cc: Sequence[str],
    subject: str,
    body: str,
    commit: bool = True,
) -> dict:
    """Create the task's single active outgoing email draft."""
    to_norm = _normalize_addresses(to, field="to", allow_empty=False)
    cc_norm = _normalize_addresses(cc, field="cc", allow_empty=True)
    account_norm = _normalize_address(account)
    subject_norm = _normalize_line_endings(subject)
    body_norm = _normalize_line_endings(body)
    message_hash = canonical_message_hash(
        to_norm, cc_norm, subject_norm, body_norm
    )
    now = utcnow_iso()
    with _transaction(db, commit):
        cur = db._conn.execute(
            """INSERT INTO email_sends
               (task_id, agent, account, to_addresses, cc_addresses, subject,
                body, message_hash, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)""",
            (
                int(task_id),
                str(agent),
                account_norm,
                json.dumps(to_norm, ensure_ascii=False),
                json.dumps(cc_norm, ensure_ascii=False),
                subject_norm,
                body_norm,
                message_hash,
                now,
                now,
            ),
        )
        send = dict(_require_send(db, int(cur.lastrowid)))
    if commit:
        _emit("email.draft", send)
    return send


def edit_draft(
    db: Database,
    send_id: int,
    *,
    to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    subject: str | None = None,
    body: str | None = None,
    commit: bool = True,
) -> dict:
    """Rewrite an editable draft and recompute its hash.

    Allowed on ``draft``, ``pending_approval`` and ``rejected``.  Editing a
    draft awaiting approval closes that approval question and its marker in
    the same transaction, then resets the send to ``draft``.  Approved,
    sending, sent, bounced, failed and cancelled sends are refused.
    """
    new_to = (
        _normalize_addresses(to, field="to", allow_empty=False)
        if to is not None
        else None
    )
    new_cc = (
        _normalize_addresses(cc, field="cc", allow_empty=True)
        if cc is not None
        else None
    )
    new_subject = (
        _normalize_line_endings(subject) if subject is not None else None
    )
    new_body = _normalize_line_endings(body) if body is not None else None
    now = utcnow_iso()
    closed_asks: list[dict[str, Any]] = []
    with _transaction(db, commit):
        row = _require_send(db, send_id)
        status = str(row["status"])
        if status not in _EDITABLE_STATUSES:
            raise ValueError(
                f"envoi #{send_id} non modifiable au statut {status}"
            )
        send = dict(row)
        if status in ("pending_approval", "rejected"):
            closed_asks = _close_email_approval_asks(
                db, send, now=now, reason="draft_modified"
            )
        to_norm = new_to if new_to is not None else json.loads(row["to_addresses"])
        cc_norm = new_cc if new_cc is not None else json.loads(row["cc_addresses"])
        subject_norm = new_subject if new_subject is not None else row["subject"]
        body_norm = new_body if new_body is not None else row["body"]
        message_hash = canonical_message_hash(
            to_norm, cc_norm, subject_norm, body_norm
        )
        db._conn.execute(
            """UPDATE email_sends
               SET to_addresses = ?, cc_addresses = ?, subject = ?, body = ?,
                   message_hash = ?, status = 'draft',
                   approval_ask_id = NULL, approved_at = NULL,
                   approved_hash = NULL, send_started_at = NULL,
                   failure_reason = NULL, closed_at = NULL,
                   closed_by = NULL, close_reason = NULL, updated_at = ?
               WHERE id = ?""",
            (
                json.dumps(to_norm, ensure_ascii=False),
                json.dumps(cc_norm, ensure_ascii=False),
                subject_norm,
                body_norm,
                message_hash,
                now,
                int(send_id),
            ),
        )
        send = dict(_require_send(db, send_id))
    if commit:
        _emit("email.draft", send, edited=True)
        for closed_ask in closed_asks:
            events.record_for(
                db,
                events.task_session_id(int(send["task_id"])),
                "ask.closed",
                {
                    "ask_id": closed_ask["id"],
                    "task_id": int(send["task_id"]),
                    "agent": closed_ask.get("agent"),
                    "kind": closed_ask.get("kind"),
                    "status": "cancelled",
                    "reason": "draft_modified",
                    "closed_by": "draft",
                    "ref_type": closed_ask.get("ref_type"),
                    "ref_id": closed_ask.get("ref_id"),
                },
                actor="draft",
            )
    return send


def set_pending_approval(
    db: Database, send_id: int, *, commit: bool = True
) -> dict:
    """Move a ``draft`` to ``pending_approval`` (before registering the ask)."""
    now = utcnow_iso()
    with _transaction(db, commit):
        row = _require_send(db, send_id)
        if row["status"] != "draft":
            raise ValueError(
                f"envoi #{send_id} ne peut pas demander approbation au statut "
                f"{row['status']}"
            )
        db._conn.execute(
            """UPDATE email_sends
               SET status = 'pending_approval', updated_at = ?
               WHERE id = ?""",
            (now, int(send_id)),
        )
        send = dict(_require_send(db, send_id))
    if commit:
        _emit("email.submitted", send)
    return send


def _approval_decision(decision: Any) -> str | None:
    text = str(decision or "").strip().lower()
    if not text:
        return None
    compact = text.replace("—", "-").replace("–", "-").strip()
    if compact.startswith("valide") or compact in {
        "approve",
        "approved",
        "yes",
        "oui",
        "ok",
    }:
        return "approve"
    # any other non-empty decision (e.g. "Refuse", custom text) is a refusal
    return "reject"


def apply_approval(
    db: Database,
    send_id: int,
    *,
    ask_id: str,
    expected_hash: str,
    decision: str,
    commit: bool = True,
) -> bool:
    """Apply the operator's decision to the exact draft awaiting approval.

    Returns False (leaving the row untouched) when the send is not
    ``pending_approval``, the expected hash differs from the current message
    hash, the ask id is missing or the decision is unrecognised.  An approval
    records ``approval_ask_id``/``approved_hash``; any rejection decision moves
    the draft to ``rejected``.
    """
    outcome = _approval_decision(decision)
    ask = str(ask_id or "").strip()
    if outcome is None or not ask or not expected_hash:
        return False
    now = utcnow_iso()
    send: dict | None = None
    with _transaction(db, commit):
        row = _fetch_send(db, send_id)
        if row is None or row["status"] != "pending_approval":
            return False
        if row["message_hash"] != expected_hash:
            return False
        if outcome == "approve":
            db._conn.execute(
                """UPDATE email_sends
                   SET status = 'approved', approval_ask_id = ?,
                       approved_at = ?, approved_hash = ?, updated_at = ?
                   WHERE id = ? AND status = 'pending_approval'""",
                (ask, now, row["message_hash"], now, int(send_id)),
            )
        else:
            db._conn.execute(
                """UPDATE email_sends
                   SET status = 'rejected', approval_ask_id = NULL,
                       approved_at = NULL, approved_hash = NULL,
                       closed_at = ?, closed_by = 'operator',
                       close_reason = 'rejected', updated_at = ?
                   WHERE id = ? AND status = 'pending_approval'""",
                (now, now, int(send_id)),
            )
        send = dict(_require_send(db, send_id))
    if commit and send is not None:
        _emit(
            "email.approved" if outcome == "approve" else "email.rejected",
            send,
            ask_id=ask,
        )
    return True


def begin_send(
    db: Database, send_id: int, *, commit: bool = True
) -> dict:
    """Mark the approved email as being sent (before clicking Gmail send)."""
    now = utcnow_iso()
    with _transaction(db, commit):
        row = _require_send(db, send_id)
        if row["status"] != "approved":
            raise ValueError(
                f"envoi #{send_id} non approuvé (statut {row['status']})"
            )
        if not row["approved_hash"] or row["approved_hash"] != row["message_hash"]:
            raise ValueError(
                f"envoi #{send_id} : le brouillon ne correspond plus à l'approbation"
            )
        other = db._conn.execute(
            "SELECT id FROM email_sends WHERE status = 'sending' AND id != ? LIMIT 1",
            (int(send_id),),
        ).fetchone()
        if other is not None:
            raise ValueError(
                f"un autre envoi e-mail est déjà en cours (#{other['id']})"
            )
        cur = db._conn.execute(
            """UPDATE email_sends
               SET status = 'sending', send_started_at = ?, updated_at = ?
               WHERE id = ? AND status = 'approved'""",
            (now, now, int(send_id)),
        )
        if cur.rowcount != 1:
            raise ValueError(
                f"envoi #{send_id} : transition approved → sending impossible "
                "(statut modifié concurremment)"
            )
        send = dict(_require_send(db, send_id))
    return send


def record_sent(
    db: Database,
    send_id: int,
    *,
    message_id: str | None = None,
    commit: bool = True,
) -> dict:
    """Attest that the email was actually sent from Gmail."""
    cleaned_id = (
        str(message_id).strip() if message_id is not None else None
    ) or None
    now = utcnow_iso()
    with _transaction(db, commit):
        row = _require_send(db, send_id)
        if row["status"] != "sending":
            raise ValueError(
                f"envoi #{send_id} n'est pas en cours d'envoi "
                f"(statut {row['status']})"
            )
        cur = db._conn.execute(
            """UPDATE email_sends
               SET status = 'sent', message_id = ?, sent_at = ?, updated_at = ?
               WHERE id = ? AND status = 'sending'""",
            (cleaned_id, now, now, int(send_id)),
        )
        if cur.rowcount != 1:
            raise ValueError(
                f"envoi #{send_id} : attestation impossible "
                "(statut modifié concurremment)"
            )
        send = dict(_require_send(db, send_id))
    if commit:
        _emit("email.sent", send, has_message_id=cleaned_id is not None)
    return send


def mark_send_failed(
    db: Database,
    send_id: int,
    *,
    reason: str,
    status: str = "failed",
    commit: bool = True,
) -> dict:
    """Mark an in-flight send as failed/cancelled after checking Gmail Sent."""
    if status not in ("failed", "cancelled"):
        raise ValueError(f"statut d'échec invalide : {status!r}")
    cleaned_reason = str(reason or "").strip() or None
    now = utcnow_iso()
    with _transaction(db, commit):
        row = _require_send(db, send_id)
        if row["status"] != "sending":
            raise ValueError(
                f"envoi #{send_id} n'est pas en cours d'envoi "
                f"(statut {row['status']})"
            )
        cur = db._conn.execute(
            """UPDATE email_sends
               SET status = ?, failure_reason = ?, updated_at = ?
               WHERE id = ? AND status = 'sending'""",
            (status, cleaned_reason, now, int(send_id)),
        )
        if cur.rowcount != 1:
            raise ValueError(
                f"envoi #{send_id} : échec non enregistré "
                "(statut modifié concurremment)"
            )
        send = dict(_require_send(db, send_id))
    return send


def mark_send_bounced(
    db: Database,
    send_id: int,
    *,
    info: Any,
    commit: bool = True,
) -> bool:
    """Move a ``sent`` email to ``bounced`` when a reliable bounce is linked."""
    if info is None:
        info_text = None
    elif isinstance(info, str):
        info_text = info.strip()[:2000] or None
    else:
        info_text = json.dumps(
            info, ensure_ascii=False, sort_keys=True, default=str
        )[:2000]
    now = utcnow_iso()
    send: dict | None = None
    with _transaction(db, commit):
        row = _fetch_send(db, send_id)
        if row is None or row["status"] != "sent":
            return False
        db._conn.execute(
            """UPDATE email_sends
               SET status = 'bounced', bounce_at = ?, bounce_info = ?,
                   updated_at = ?
               WHERE id = ? AND status = 'sent'""",
            (now, info_text, now, int(send_id)),
        )
        send = dict(_require_send(db, send_id))
    if commit and send is not None:
        _emit("email.bounced", send)
        return True
    return send is not None


def active_send(db: Database, task_id: int) -> dict | None:
    """The task's single active send (draft/pending_approval/approved/sending)."""
    statuses = sorted(EMAIL_ACTIVE_STATUSES)
    placeholders = ",".join("?" for _ in statuses)
    with db._lock:
        row = db._conn.execute(
            f"""SELECT * FROM email_sends
                WHERE task_id = ? AND status IN ({placeholders})
                ORDER BY id DESC LIMIT 1""",
            (int(task_id), *statuses),
        ).fetchone()
    return dict(row) if row else None


def get_send(db: Database, send_id: int) -> dict | None:
    with db._lock:
        row = _fetch_send(db, send_id)
    return dict(row) if row else None


def send_for_wait(
    db: Database, send_id: int, *, task_id: int | None = None
) -> dict:
    """Validate that a send can be referenced by a new e-mail wait.

    The send must exist, belong to ``task_id`` when given, and be ``sent``
    (the agent cannot wait for a reply to a draft or an in-flight send).
    Consumption by an existing wait is checked by the caller in the same
    transaction.
    """
    send = get_send(db, send_id)
    if send is None:
        raise ValueError(f"envoi e-mail #{send_id} introuvable")
    if task_id is not None and int(send["task_id"]) != int(task_id):
        raise ValueError(
            f"envoi e-mail #{send_id} n'appartient pas à la tâche #{task_id}"
        )
    if send["status"] != "sent":
        raise ValueError(
            f"envoi e-mail #{send_id} pas encore envoyé (statut {send['status']})"
        )
    return send


def close_active_sends_for_task(
    db: Database,
    task_id: int,
    *,
    reason: str,
    closed_by: str = "task",
    commit: bool = True,
) -> int:
    """Cancel every active send of a task, keeping sent/failed history."""
    statuses = sorted(EMAIL_ACTIVE_STATUSES)
    placeholders = ",".join("?" for _ in statuses)
    now = utcnow_iso()
    cleaned_reason = str(reason or "").strip() or None
    with _transaction(db, commit):
        cur = db._conn.execute(
            f"""UPDATE email_sends
                SET status = 'cancelled', closed_at = ?, closed_by = ?,
                    close_reason = ?, updated_at = ?
                WHERE task_id = ? AND status IN ({placeholders})""",
            (
                now,
                str(closed_by or "task"),
                cleaned_reason,
                now,
                int(task_id),
                *statuses,
            ),
        )
        closed = int(cur.rowcount or 0)
    return closed
