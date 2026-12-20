"""Task child lifecycle: questions, email waits, sends and atomic answers."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mnemosyne.agents.mailbox import OPERATOR
from mnemosyne.db import Database
from mnemosyne.email_store import (
    apply_approval,
    begin_send,
    create_draft,
    edit_draft,
    get_send,
    set_pending_approval,
)
from mnemosyne.observatory import events
from mnemosyne.operator import telegram
from mnemosyne.operator.models import (
    EMAIL_APPROVAL_APPROVE_LABEL,
    EMAIL_APPROVAL_REJECT_LABEL,
)


def _running_task(db: Database, agent: str = "browser", objective: str = "mission") -> int:
    task_id = db.enqueue_task(agent, objective)
    db.set_task_status(task_id, "running", agent=agent)
    return task_id


def _draft(db: Database, task_id: int, **overrides) -> dict:
    kwargs = {
        "task_id": task_id,
        "agent": "browser",
        "account": "agent@example.org",
        "to": ["person@example.org"],
        "cc": [],
        "subject": "Demande d'autorisation",
        "body": "Bonjour,\n\nPuis-je utiliser vos images ?\n",
    }
    kwargs.update(overrides)
    return create_draft(db, **kwargs)


def _wait_with_marker(
    db: Database,
    task_id: int,
    *,
    agent: str = "browser",
    reason: str = "réponse attendue",
) -> tuple[int, int]:
    marker = db.post_message(agent, "email", "[EMAIL WAIT]", task_id)
    wait_id = db.create_email_wait(
        task_id,
        agent,
        from_address="person@example.org",
        subject_contains="Re: Demande",
        reason=reason,
        marker_message_id=marker,
    )
    return wait_id, marker


def _message(db: Database, message_id: int) -> dict:
    row = db._conn.execute(
        "SELECT * FROM messages WHERE id = ?", (message_id,)
    ).fetchone()
    return dict(row) if row else {}


def _wait(db: Database, wait_id: int) -> dict:
    row = db._conn.execute(
        "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
    ).fetchone()
    return dict(row) if row else {}


@pytest.mark.parametrize("status", ["cancelled", "done", "failed"])
def test_terminal_task_closes_questions_waits_sends_and_markers(config, status):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        first = telegram.register_ask(
            db,
            agent="browser",
            task_id=task_id,
            question="On continue ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask = db.get_ask(first["ask_id"])
        ask_marker = ask["message_id"]
        wait_id, wait_marker = _wait_with_marker(db, task_id)
        history = _draft(db, task_id, subject="Ancien")
        # keep a sent-like historical row untouched by moving it out of active
        db._conn.execute(
            "UPDATE email_sends SET status = 'sent', sent_at = created_at WHERE id = ?",
            (history["id"],),
        )
        db._conn.commit()
        draft = _draft(db, task_id)

        db.set_task_status(task_id, status, note="fin")

        ask = db.get_ask(first["ask_id"])
        assert ask["status"] == "cancelled"
        assert ask["closed_by"] == "task"
        assert ask["closed_at"] is not None
        assert f"tâche {status}" in (ask["close_reason"] or "")
        assert _message(db, ask_marker)["status"] == "handled"
        assert db.pending_asks_for(task_id) == []

        wait = _wait(db, wait_id)
        assert wait["status"] == "cancelled"
        assert wait["closed_by"] == "task"
        assert wait["closed_at"] is not None
        assert f"tâche {status}" in (wait["close_reason"] or "")
        assert _message(db, wait_marker)["status"] == "handled"
        assert db.task_waiting_on_email(task_id) is False

        finished = get_send(db, draft["id"])
        assert finished["status"] == "cancelled"
        assert finished["closed_by"] == "task"
        assert f"tâche {status}" in (finished["close_reason"] or "")
        assert finished["closed_at"] is not None
        kept = get_send(db, history["id"])
        assert kept["status"] == "sent" and kept["sent_at"] is not None
        # proof rows are kept, not deleted
        assert db.pending_asks_for(task_id) == []
        assert db.pending_task_messages(task_id, OPERATOR) == []
        assert db.pending_task_messages(task_id, "email") == []

        closed_events = db._conn.execute(
            "SELECT payload FROM events WHERE kind = 'ask.closed' AND session_id = ?",
            (f"task:{task_id}",),
        ).fetchall()
        assert closed_events
        payload = json.loads(closed_events[-1]["payload"])
        assert payload["ask_id"] == first["ask_id"]
        assert "On continue" not in json.dumps(payload)
    finally:
        db.close()


def test_terminal_task_closes_in_flight_sending_with_proof_and_unblocks_begin_send(
    config,
):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id)
        db._conn.execute(
            "UPDATE email_sends SET status = 'sending', send_started_at = created_at "
            "WHERE id = ?",
            (send["id"],),
        )
        db._conn.commit()

        db.set_task_status(task_id, "cancelled", note="stop")

        closed = get_send(db, send["id"])
        assert closed["status"] == "cancelled"
        assert closed["closed_by"] == "task"
        assert closed["closed_at"] is not None
        assert "Gmail" in (closed["close_reason"] or "")
        assert "Envoyés" in (closed["close_reason"] or "")
        assert closed["send_started_at"] is not None

        # The dead task's sending row must not block another task forever.
        other_task = _running_task(db)
        other = _draft(db, other_task)
        set_pending_approval(db, other["id"])
        assert apply_approval(
            db,
            other["id"],
            ask_id="ask-other",
            expected_hash=other["message_hash"],
            decision="approve",
        )
        started = begin_send(db, other["id"])
        assert started["status"] == "sending"
    finally:
        db.close()


def test_close_wait_children_preserves_in_flight_sending_on_running_task(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id)
        db._conn.execute(
            "UPDATE email_sends SET status = 'sending', send_started_at = created_at "
            "WHERE id = ?",
            (send["id"],),
        )
        db._conn.commit()

        result = db.close_wait_children(task_id, reason="attendre", via="operator")

        assert result["sends"] == 0
        assert db.get_task(task_id)["status"] == "running"
        kept = get_send(db, send["id"])
        assert kept["status"] == "sending"
        assert kept["send_started_at"] is not None
        assert kept["close_reason"] is None
        wake = db.pending_task_messages(task_id, "browser")
        assert wake and wake[0]["sender"] == "system"
        assert db.next_task()["id"] == task_id
    finally:
        db.close()


def test_next_ask_to_send_ignores_non_running_and_terminal_tasks(config):
    db = Database(config.db_file())
    try:
        pending_task = db.enqueue_task("browser", "pending")
        pending_ask = telegram.register_ask(
            db,
            agent="browser",
            task_id=pending_task,
            question="Déjà là ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert telegram.next_ask_to_send(db) is None

        db.set_task_status(pending_task, "running", agent="browser")
        assert telegram.next_ask_to_send(db)["id"] == pending_ask["ask_id"]

        terminal = db.enqueue_task("browser", "terminal")
        db.set_task_status(terminal, "cancelled", agent="browser")
        db.create_ask(
            "stale-terminal",
            terminal,
            "browser",
            "Question d'une tâche terminale",
            [{"label": "Oui"}],
        )
        other = _running_task(db, agent="coder")
        db.create_ask(
            "queued-running",
            other,
            "coder",
            "Question suivante",
            [{"label": "Oui"}],
        )
        db.set_ask_telegram(pending_ask["ask_id"], "42", 100)
        assert telegram.next_ask_to_send(db)["id"] == "queued-running"
    finally:
        db.close()


def test_register_ask_refuses_terminal_or_missing_task(config):
    db = Database(config.db_file())
    try:
        task_id = db.enqueue_task("browser", "terminal")
        db.set_task_status(task_id, "done", agent="browser")
        with pytest.raises(ValueError):
            telegram.register_ask(
                db,
                agent="browser",
                task_id=task_id,
                question="Trop tard ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        with pytest.raises(ValueError):
            telegram.register_ask(
                db,
                agent="browser",
                task_id=9999,
                question="Fantôme ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        assert db.list_asks() == []
        assert db.list_messages() == []
    finally:
        db.close()


def test_register_ask_is_atomic_question_marker_and_metadata(config, monkeypatch):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        response = telegram.register_ask(
            db,
            agent="browser",
            task_id=task_id,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
            kind="question",
            ref_type="asset",
            ref_id="a-1",
            expected_hash="hash-1",
        )
        ask = db.get_ask(response["ask_id"])
        assert ask["kind"] == "question"
        assert ask["ref_type"] == "asset"
        assert ask["ref_id"] == "a-1"
        assert ask["expected_hash"] == "hash-1"
        assert _message(db, ask["message_id"])["status"] == "pending"

        other_task = _running_task(db)
        monkeypatch.setattr(
            db,
            "create_ask",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError):
            telegram.register_ask(
                db,
                agent="browser",
                task_id=other_task,
                question="Question perdue ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        assert db.pending_task_messages(other_task, OPERATOR) == []
        assert all(message["task_id"] != other_task for message in db.list_messages())
    finally:
        db.close()


def test_register_email_approval_ask_is_atomic_and_idempotent(config, monkeypatch):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id, body="Corps secret à ne pas journaliser")
        response = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question="Envoyer ce brouillon ?\n\nCorps secret à ne pas journaliser",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        pending_send = get_send(db, send["id"])
        assert pending_send["status"] == "pending_approval"
        ask = db.get_ask(response["ask_id"])
        assert ask["kind"] == "email_approval"
        assert ask["ref_type"] == "email_send"
        assert ask["ref_id"] == str(send["id"])
        assert ask["expected_hash"] == send["message_hash"]
        options = json.loads(ask["options"])
        assert [option["label"] for option in options] == [
            EMAIL_APPROVAL_APPROVE_LABEL,
            EMAIL_APPROVAL_REJECT_LABEL,
        ]
        assert response["status"] == "pending"
        assert response["queued"] is False
        assert _message(db, ask["message_id"])["status"] == "pending"

        again = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question="Encore ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert again["ask_id"] == response["ask_id"]
        assert len(db.pending_asks_for(task_id)) == 1
        assert len(db.pending_task_messages(task_id, OPERATOR)) == 1

        # failure after the draft transition rolls the send back to `draft`
        other = _running_task(db)
        draft = _draft(db, other)
        monkeypatch.setattr(
            db,
            "create_ask",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError):
            telegram.register_email_approval_ask(
                db,
                send_id=draft["id"],
                task_id=other,
                agent="browser",
                question="Approuver ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        rolled_back = get_send(db, draft["id"])
        assert rolled_back["status"] == "draft"
        assert db.pending_asks_for(other) == []
        assert db.pending_task_messages(other, OPERATOR) == []
    finally:
        db.close()


def test_email_approval_approves_only_matching_pending_hash_and_records_event(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id)
        token = events.use_context(db, events.task_session_id(task_id), "browser")
        try:
            registered = telegram.register_email_approval_ask(
                db,
                send_id=send["id"],
                task_id=task_id,
                agent="browser",
                question="Approuver ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        finally:
            events.reset_context(token)
        token = events.use_context(db, events.task_session_id(task_id), "operator")
        try:
            result = telegram.deliver_operator_answer(
                db,
                registered["ask_id"],
                EMAIL_APPROVAL_APPROVE_LABEL,
                via="telegram",
            )
        finally:
            events.reset_context(token)
        assert result is not None
        assert result["status"] == "answered"
        approved = get_send(db, send["id"])
        assert approved["status"] == "approved"
        assert approved["approved_hash"] == send["message_hash"]
        assert approved["approval_ask_id"] == registered["ask_id"]
        assert db.get_ask(registered["ask_id"])["status"] == "answered"
        answers = db.pending_task_messages(task_id, "browser")
        assert [message["body"] for message in answers] == [EMAIL_APPROVAL_APPROVE_LABEL]
        ask = db.get_ask(registered["ask_id"])
        assert _message(db, ask["message_id"])["status"] == "handled"

        rows = db._conn.execute(
            "SELECT kind, payload FROM events WHERE session_id = ?",
            (f"task:{task_id}",),
        ).fetchall()
        kinds = {row["kind"] for row in rows}
        assert "email.submitted" in kinds
        assert "email.approved" in kinds
        payloads = " ".join(row["payload"] or "" for row in rows)
        assert "Corps" not in payloads
        assert "person@example.org" not in payloads

        # second call is stale and never duplicates the answer
        assert (
            telegram.deliver_operator_answer(
                db,
                registered["ask_id"],
                EMAIL_APPROVAL_APPROVE_LABEL,
            )
            is None
        )
        assert len(db.pending_task_messages(task_id, "browser")) == 1

        # rejection path: any non-approval answer rejects
        other_task = _running_task(db)
        other = _draft(db, other_task)
        ask2 = telegram.register_email_approval_ask(
            db,
            send_id=other["id"],
            task_id=other_task,
            agent="browser",
            question="Approuver ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        rejected = telegram.deliver_operator_answer(
            db, ask2["ask_id"], "plutôt non"
        )
        assert rejected is not None
        assert get_send(db, other["id"])["status"] == "rejected"
        assert get_send(db, other["id"])["approved_hash"] is None
    finally:
        db.close()


def test_stale_or_invalid_approval_changes_nothing(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id)
        registered = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question="Approuver ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        # tamper with the expected hash while keeping the ask pending
        db._conn.execute(
            "UPDATE operator_asks SET expected_hash = 'wrong' WHERE id = ?",
            (registered["ask_id"],),
        )
        db._conn.commit()
        assert (
            telegram.deliver_operator_answer(
                db, registered["ask_id"], EMAIL_APPROVAL_APPROVE_LABEL
            )
            is None
        )
        assert get_send(db, send["id"])["status"] == "pending_approval"
        assert db.get_ask(registered["ask_id"])["status"] == "pending"
        assert db.pending_task_messages(task_id, "browser") == []

        # an ask whose send is not pending_approval never approves
        other_task = _running_task(db)
        other = _draft(db, other_task)
        ask2 = telegram.register_email_approval_ask(
            db,
            send_id=other["id"],
            task_id=other_task,
            agent="browser",
            question="Approuver ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        db._conn.execute(
            "UPDATE email_sends SET status = 'draft' WHERE id = ?", (other["id"],)
        )
        db._conn.commit()
        assert (
            telegram.deliver_operator_answer(
                db, ask2["ask_id"], EMAIL_APPROVAL_APPROVE_LABEL
            )
            is None
        )
        assert get_send(db, other["id"])["status"] == "draft"
        assert db.pending_task_messages(other_task, "browser") == []
    finally:
        db.close()


def test_edit_draft_closes_open_approval_and_late_tap_is_rejected(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(db, task_id)
        registered = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question="Approuver ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask = db.get_ask(registered["ask_id"])
        edited = edit_draft(db, send["id"], body="Nouveau corps")
        assert edited["status"] == "draft"
        assert edited["message_hash"] != send["message_hash"]
        closed = db.get_ask(registered["ask_id"])
        assert closed["status"] == "cancelled"
        assert closed["close_reason"] == "draft_modified"
        assert _message(db, ask["message_id"])["status"] == "handled"

        assert (
            telegram.deliver_operator_answer(
                db, registered["ask_id"], EMAIL_APPROVAL_APPROVE_LABEL
            )
            is None
        )
        assert get_send(db, send["id"])["status"] == "draft"
        assert db.pending_task_messages(task_id, "browser") == []
    finally:
        db.close()


def test_deliver_operator_answer_is_atomic_and_idempotent(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="coder")
        registered = telegram.register_ask(
            db,
            agent="coder",
            task_id=task_id,
            question="On active ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask = db.get_ask(registered["ask_id"])
        result = telegram.deliver_operator_answer(db, registered["ask_id"], "Oui")
        assert result is not None and result["status"] == "answered"
        answered = db.get_ask(registered["ask_id"])
        assert answered["status"] == "answered"
        assert answered["answer"] == "Oui"
        assert answered["answered_at"] is not None
        assert _message(db, ask["message_id"])["status"] == "handled"
        messages = db.pending_task_messages(task_id, "coder")
        assert [message["body"] for message in messages] == ["Oui"]

        assert telegram.deliver_operator_answer(db, registered["ask_id"], "Oui") is None
        assert len(db.pending_task_messages(task_id, "coder")) == 1
        assert telegram.deliver_operator_answer(db, "missing", "Oui") is None
    finally:
        db.close()


def test_deliver_operator_answer_refuses_non_running_or_terminal_task(config):
    db = Database(config.db_file())
    try:
        pending_task = db.enqueue_task("coder", "en attente")
        registered = telegram.register_ask(
            db,
            agent="coder",
            task_id=pending_task,
            question="Déjà ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask = db.get_ask(registered["ask_id"])
        assert (
            telegram.deliver_operator_answer(db, registered["ask_id"], "Oui") is None
        )
        assert db.get_ask(registered["ask_id"])["status"] == "pending"
        assert db.pending_task_messages(pending_task, "coder") == []
        assert _message(db, ask["message_id"])["status"] == "pending"

        db.set_task_status(pending_task, "cancelled", agent="coder")
        assert (
            telegram.deliver_operator_answer(db, registered["ask_id"], "Oui") is None
        )
        assert db.pending_task_messages(pending_task, "coder") == []
    finally:
        db.close()


def test_cli_answer_uses_atomic_delivery(config, monkeypatch):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="coder")
        registered = telegram.register_ask(
            db,
            agent="coder",
            task_id=task_id,
            question="On continue ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["answer", str(task_id), "Oui"]) == 0
    assert main(["answer", str(task_id), "Oui"]) == 1
    db = Database(config.db_file())
    try:
        assert db.get_ask(registered["ask_id"])["status"] == "answered"
        assert len(db.pending_task_messages(task_id, "coder")) == 1
        assert len(db.list_asks("pending")) == 0
    finally:
        db.close()


def test_queue_cancel_closes_children_with_proof(config, monkeypatch):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="browser")
        registered = telegram.register_ask(
            db,
            agent="browser",
            task_id=task_id,
            question="Question bloquante",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask_marker = db.get_ask(registered["ask_id"])["message_id"]
        wait_id, wait_marker = _wait_with_marker(db, task_id)
        draft = _draft(db, task_id)
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["queue", "cancel", str(task_id)]) == 0

    db = Database(config.db_file())
    try:
        assert db.get_task(task_id)["status"] == "cancelled"
        assert db.get_ask(registered["ask_id"])["status"] == "cancelled"
        assert _message(db, ask_marker)["status"] == "handled"
        wait = _wait(db, wait_id)
        assert wait["status"] == "cancelled"
        assert wait["closed_by"] == "task"
        assert _message(db, wait_marker)["status"] == "handled"
        assert get_send(db, draft["id"])["status"] == "cancelled"
        assert db.pending_asks_for(task_id) == []
        assert db.pending_task_messages(task_id, OPERATOR) == []
        assert db.task_waiting_on_email(task_id) is False
        assert db.next_task() is None
    finally:
        db.close()


def test_close_wait_children_wakes_running_task_without_cancelling_it(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="browser")
        registered = telegram.register_ask(
            db,
            agent="browser",
            task_id=task_id,
            question="Question bloquante",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask_marker = db.get_ask(registered["ask_id"])["message_id"]
        wait_id, wait_marker = _wait_with_marker(db, task_id)
        draft = _draft(db, task_id)

        result = db.close_wait_children(
            task_id, reason="plus besoin d'attendre", via="operator"
        )
        assert result["asks"] == 1
        assert result["waits"] == 1
        assert result["sends"] == 1
        assert db.get_task(task_id)["status"] == "running"

        ask = db.get_ask(registered["ask_id"])
        assert ask["status"] == "cancelled"
        assert ask["closed_by"] == "operator"
        assert "plus besoin d'attendre" in (ask["close_reason"] or "")
        assert _message(db, ask_marker)["status"] == "handled"
        wait = _wait(db, wait_id)
        assert wait["status"] == "cancelled"
        assert wait["closed_by"] == "operator"
        assert "plus besoin d'attendre" in (wait["close_reason"] or "")
        assert _message(db, wait_marker)["status"] == "handled"
        send = get_send(db, draft["id"])
        assert send["status"] == "cancelled"
        assert send["closed_by"] == "operator"

        wake = db.pending_task_messages(task_id, "browser")
        assert len(wake) == 1
        assert wake[0]["sender"] == "system"
        assert "plus besoin d'attendre" in wake[0]["body"]
        assert db.pending_task_messages(task_id, OPERATOR) == []
        assert db.next_task()["id"] == task_id
    finally:
        db.close()


def test_cli_queue_cancel_wait_keeps_task_running(config, monkeypatch):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="browser")
        registered = telegram.register_ask(
            db,
            agent="browser",
            task_id=task_id,
            question="Question bloquante",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(
        ["queue", "cancel-wait", str(task_id), "--reason", "l'opérateur tranche"]
    ) == 0

    db = Database(config.db_file())
    try:
        task = db.get_task(task_id)
        assert task["status"] == "running"
        ask = db.get_ask(registered["ask_id"])
        assert ask["status"] == "cancelled"
        assert ask["closed_by"] == "operator"
        assert "l'opérateur tranche" in (ask["close_reason"] or "")
        wake = db.pending_task_messages(task_id, "browser")
        assert wake and wake[0]["sender"] == "system"
        assert "l'opérateur tranche" in wake[0]["body"]
        assert db.next_task()["id"] == task_id
    finally:
        db.close()


def test_ask_delivery_failed_event_is_recorded(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db, agent="resolver")
        registered = telegram.register_ask(
            db,
            agent="resolver",
            task_id=task_id,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        db.mark_ask_delivery_failed(registered["ask_id"], "telegram indisponible")
        ask = db.get_ask(registered["ask_id"])
        assert ask["status"] == "delivery_failed"
        rows = db._conn.execute(
            "SELECT payload FROM events WHERE kind = 'ask.delivery_failed' "
            "AND session_id = ?",
            (f"task:{task_id}",),
        ).fetchall()
        assert rows
        payload = json.loads(rows[-1]["payload"])
        assert payload["ask_id"] == registered["ask_id"]
        assert "telegram indisponible" in json.dumps(payload)
    finally:
        db.close()


def test_startup_migration_closes_only_orphan_children(config):
    path = config.db_file()
    db = Database(path)
    try:
        running = _running_task(db, agent="browser")
        terminal = db.enqueue_task("browser", "terminee")
        db.set_task_status(terminal, "failed", agent="browser")

        def raw_ask(ask_id: str, task_id: int) -> int:
            marker = db.post_message("browser", OPERATOR, f"marker {ask_id}", task_id)
            db.create_ask(
                ask_id,
                task_id,
                "browser",
                f"question {ask_id}",
                [{"label": "Oui"}],
                message_id=marker,
            )
            return marker

        orphan_ask_marker = raw_ask("orphan-missing", 9999)
        terminal_ask_marker = raw_ask("orphan-terminal", terminal)
        raw_ask("live-running", running)

        wait_missing, wait_missing_marker = _wait_with_marker(db, 9999)
        wait_terminal, wait_terminal_marker = _wait_with_marker(db, terminal)
        wait_running, _ = _wait_with_marker(db, running)

        send_terminal = _draft(db, terminal)
        send_missing = _draft(db, 9999, subject="Envoi orphelin")
        send_running = _draft(db, running)
        db._conn.execute(
            "UPDATE email_sends SET status = 'sending', send_started_at = created_at "
            "WHERE id IN (?, ?)",
            (send_terminal["id"], send_missing["id"]),
        )
        db._conn.execute(
            "DELETE FROM kv WHERE key = 'task_children_v1'"
        )
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        assert db.get_ask("orphan-missing")["status"] == "cancelled"
        assert db.get_ask("orphan-terminal")["status"] == "cancelled"
        for ask_id in ("orphan-missing", "orphan-terminal"):
            ask = db.get_ask(ask_id)
            assert "migration" in (ask["close_reason"] or "")
            assert ask["closed_by"] == "task"
        assert _message(db, orphan_ask_marker)["status"] == "handled"
        assert _message(db, terminal_ask_marker)["status"] == "handled"
        live = db.get_ask("live-running")
        assert live["status"] == "pending"
        assert _message(db, live["message_id"])["status"] == "pending"

        for wait_id, marker in (
            (wait_missing, wait_missing_marker),
            (wait_terminal, wait_terminal_marker),
        ):
            wait = _wait(db, wait_id)
            assert wait["status"] == "cancelled"
            assert wait["closed_by"] == "task"
            assert "migration" in (wait["close_reason"] or "")
            assert _message(db, marker)["status"] == "handled"
        assert _wait(db, wait_running)["status"] == "pending"

        for send_id in (send_terminal["id"], send_missing["id"]):
            closed = get_send(db, send_id)
            assert closed["status"] == "cancelled"
            assert closed["closed_by"] == "task"
            assert closed["closed_at"] is not None
            assert "migration" in (closed["close_reason"] or "")
            assert "Gmail" in (closed["close_reason"] or "")
            assert "Envoyés" in (closed["close_reason"] or "")
        assert get_send(db, send_running["id"])["status"] == "draft"

        # the orphaned sending rows no longer block a legitimate send
        set_pending_approval(db, send_running["id"])
        assert apply_approval(
            db,
            send_running["id"],
            ask_id="ask-migrated",
            expected_hash=send_running["message_hash"],
            decision="approve",
        )
        assert begin_send(db, send_running["id"])["status"] == "sending"

        marker = db.get_kv("task_children_v1")
        assert marker
    finally:
        db.close()

    # re-opening an already migrated database is idempotent
    db = Database(path)
    try:
        assert db.get_ask("live-running")["status"] == "pending"
        assert db.get_kv("task_children_v1") == marker
    finally:
        db.close()


def test_legacy_operator_asks_table_gains_closed_by(config):
    path = config.db_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE operator_asks (
            id TEXT PRIMARY KEY,
            task_id INTEGER NOT NULL,
            agent TEXT NOT NULL,
            question TEXT NOT NULL,
            options TEXT NOT NULL,
            image_url TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            answer TEXT,
            message_id INTEGER,
            tg_chat_id TEXT,
            tg_message_id INTEGER,
            tg_prompt_id INTEGER,
            created_at TEXT NOT NULL,
            answered_at TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    db = Database(path)
    try:
        cols = {
            row["name"]
            for row in db._conn.execute("PRAGMA table_info(operator_asks)")
        }
        assert "closed_by" in cols
        assert "kind" in cols
    finally:
        db.close()


def test_telegram_listener_emits_email_and_mailbox_events_without_context(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(
            db,
            task_id,
            subject="Objet secret interne",
            body="Corps secret interne à ne pas journaliser",
        )
        registered = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question=(
                "Approuver cet envoi ?\n\n"
                "Corps secret interne à ne pas journaliser"
            ),
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        update = {
            "callback_query": {
                "id": "cb-approve",
                "data": f"q:{registered['ask_id']}:0",
                "message": {"chat": {"id": 42}},
            }
        }
        order = telegram.handle_update(db, "browser", update)
        assert order is not None and order["kind"] == "answered"
        assert get_send(db, send["id"])["status"] == "approved"

        rows = db._conn.execute(
            "SELECT kind, payload FROM events WHERE session_id = ?",
            (f"task:{task_id}",),
        ).fetchall()
        kinds = {row["kind"] for row in rows}
        assert "email.submitted" in kinds
        assert "email.approved" in kinds
        assert "mailbox.message" in kinds
        blob = " ".join((row["payload"] or "") for row in rows)
        assert "Corps secret interne" not in blob
        assert "Objet secret interne" not in blob
        assert "person@example.org" not in blob
        assert "agent@example.org" not in blob
    finally:
        db.close()


def test_cli_answer_emits_rejected_event_without_context(config, monkeypatch):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(
            db,
            task_id,
            body="Corps secret CLI à ne pas journaliser",
        )
        telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question=(
                "Approuver ?\n\nCorps secret CLI à ne pas journaliser"
            ),
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["answer", str(task_id), EMAIL_APPROVAL_REJECT_LABEL]) == 0

    db = Database(config.db_file())
    try:
        assert get_send(db, send["id"])["status"] == "rejected"
        rows = db._conn.execute(
            "SELECT kind, payload FROM events WHERE session_id = ?",
            (f"task:{task_id}",),
        ).fetchall()
        kinds = {row["kind"] for row in rows}
        assert "email.submitted" in kinds
        assert "email.rejected" in kinds
        assert "mailbox.message" in kinds
        blob = " ".join((row["payload"] or "") for row in rows)
        assert "Corps secret CLI" not in blob
        assert "person@example.org" not in blob
        assert "agent@example.org" not in blob
    finally:
        db.close()


def test_delivery_failed_email_approval_rolls_send_back_to_draft(config):
    db = Database(config.db_file())
    try:
        task_id = _running_task(db)
        send = _draft(
            db,
            task_id,
            body="Corps secret non envoyé",
        )
        registered = telegram.register_email_approval_ask(
            db,
            send_id=send["id"],
            task_id=task_id,
            agent="browser",
            question="Approuver ?\n\nCorps secret non envoyé",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert get_send(db, send["id"])["status"] == "pending_approval"

        db.mark_ask_delivery_failed(registered["ask_id"], "telegram indisponible")

        ask = db.get_ask(registered["ask_id"])
        assert ask["status"] == "delivery_failed"
        rolled = get_send(db, send["id"])
        assert rolled["status"] == "draft"
        assert rolled["approval_ask_id"] is None
        assert rolled["approved_at"] is None
        assert rolled["approved_hash"] is None
        assert rolled["send_started_at"] is None
        assert "telegram indisponible" in (rolled["failure_reason"] or "")
        assert rolled["closed_at"] is None and rolled["closed_by"] is None

        notices = db.pending_task_messages(task_id, "browser")
        assert notices and notices[-1]["sender"] == "system"
        assert f"#{send['id']}" in notices[-1]["body"]
        assert "draft" in notices[-1]["body"]

        rows = db._conn.execute(
            "SELECT payload FROM events WHERE session_id = ? "
            "AND kind = 'ask.delivery_failed'",
            (f"task:{task_id}",),
        ).fetchall()
        assert rows
        payload = json.loads(rows[-1]["payload"])
        assert payload["send_id"] == send["id"]
        assert payload["send_status"] == "draft"
        blob = json.dumps(payload)
        assert "Corps secret non envoyé" not in blob
        assert "person@example.org" not in blob
        assert "agent@example.org" not in blob
    finally:
        db.close()
