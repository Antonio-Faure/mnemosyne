"""Durable email sends: canonical hash, transitions and task children."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mnemosyne.db import Database
from mnemosyne.email_store import (
    EMAIL_ACTIVE_STATUSES,
    EMAIL_TERMINAL_STATUSES,
    active_send,
    apply_approval,
    begin_send,
    canonical_message_hash,
    create_draft,
    edit_draft,
    get_send,
    mark_send_bounced,
    mark_send_failed,
    record_sent,
    send_for_wait,
    set_pending_approval,
)
from mnemosyne.observatory import events


def _db(config) -> Database:
    return Database(config.db_file())


def _task(db: Database, objective: str = "mission email") -> int:
    task_id = db.enqueue_task("browser", objective)
    db.set_task_status(task_id, "running", agent="browser")
    return task_id


def _draft(db: Database, task_id: int, **overrides) -> dict:
    kwargs = {
        "task_id": task_id,
        "agent": "browser",
        "account": "Agent@Example.org",
        "to": ["Person@Example.org"],
        "cc": [],
        "subject": "Demande d'autorisation",
        "body": "Bonjour,\n\nPuis-je utiliser vos images ?\n",
    }
    kwargs.update(overrides)
    return create_draft(db, **kwargs)


def _approval_ask(db: Database, task_id: int, send: dict) -> tuple[str, int]:
    mailbox_marker = db.post_message("browser", "operator", "approuver ?", task_id)
    ask_id = f"ask-{send['id']}"
    db._conn.execute(
        """INSERT INTO operator_asks
           (id, task_id, agent, question, options, status, message_id,
            kind, ref_type, ref_id, expected_hash, created_at)
           VALUES (?, ?, 'browser', 'approuver ?', ?, 'pending', ?,
                   'email_approval', 'email_send', ?, ?, ?)""",
        (
            ask_id,
            task_id,
            json.dumps([{"label": "Valide — envoyer"}, {"label": "Refuse"}]),
            mailbox_marker,
            str(send["id"]),
            send["message_hash"],
            "2026-12-20T00:00:00+00:00",
        ),
    )
    db._conn.commit()
    return ask_id, mailbox_marker


def test_status_constants_are_disjoint_and_complete():
    assert EMAIL_ACTIVE_STATUSES == {
        "draft",
        "pending_approval",
        "approved",
        "sending",
    }
    assert EMAIL_TERMINAL_STATUSES == {
        "sent",
        "bounced",
        "failed",
        "rejected",
        "cancelled",
    }
    assert EMAIL_ACTIVE_STATUSES.isdisjoint(EMAIL_TERMINAL_STATUSES)


def test_canonical_message_hash_normalizes_and_changes_on_every_field():
    base = canonical_message_hash(
        [" Person@Example.org ", "Second@Example.org"],
        ["copy@example.org"],
        "Objet",
        "Ligne 1\r\nLigne 2\rLigne 3",
    )
    assert base == canonical_message_hash(
        ["person@example.org", "second@example.org"],
        ["COPY@example.org"],
        "Objet",
        "Ligne 1\nLigne 2\nLigne 3",
    )
    # order of recipients is significant
    assert base != canonical_message_hash(
        ["second@example.org", "person@example.org"],
        ["copy@example.org"],
        "Objet",
        "Ligne 1\nLigne 2\nLigne 3",
    )
    assert base != canonical_message_hash(
        ["person@example.org"],
        ["copy@example.org"],
        "Objet",
        "Ligne 1\nLigne 2\nLigne 3",
    )
    assert base != canonical_message_hash(
        ["person@example.org", "second@example.org"],
        [],
        "Objet",
        "Ligne 1\nLigne 2\nLigne 3",
    )
    assert base != canonical_message_hash(
        ["person@example.org", "second@example.org"],
        ["copy@example.org"],
        "Autre objet",
        "Ligne 1\nLigne 2\nLigne 3",
    )
    assert base != canonical_message_hash(
        ["person@example.org", "second@example.org"],
        ["copy@example.org"],
        "Objet",
        "Ligne 1\nLigne 2\nLigne 4",
    )


def test_create_draft_persists_normalized_message_and_only_one_active_per_task(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id, cc=["Copie@Example.org"])
        assert send["id"] > 0
        assert send["status"] == "draft"
        assert send["task_id"] == task_id
        assert send["agent"] == "browser"
        assert send["account"] == "agent@example.org"
        assert json.loads(send["to_addresses"]) == ["person@example.org"]
        assert json.loads(send["cc_addresses"]) == ["copie@example.org"]
        assert send["subject"] == "Demande d'autorisation"
        assert send["message_hash"] == canonical_message_hash(
            ["Person@Example.org"],
            ["Copie@Example.org"],
            "Demande d'autorisation",
            "Bonjour,\n\nPuis-je utiliser vos images ?\n",
        )
        assert active_send(db, task_id)["id"] == send["id"]
        assert get_send(db, send["id"])["message_hash"] == send["message_hash"]

        with pytest.raises(sqlite3.IntegrityError):
            _draft(db, task_id, subject="Deuxième brouillon")
        assert db._conn.execute("SELECT COUNT(*) FROM email_sends").fetchone()[0] == 1
    finally:
        db.close()


@pytest.mark.parametrize(
    "to,cc",
    [
        ([], []),
        ([""], []),
        (["not-an-email"], []),
        (["a@example.org"], ["bad"]),
        ("person@example.org", []),
    ],
)
def test_create_draft_refuses_empty_or_invalid_addresses(config, to, cc):
    db = _db(config)
    try:
        task_id = _task(db)
        with pytest.raises(ValueError):
            _draft(db, task_id, to=to, cc=cc)
        assert active_send(db, task_id) is None
    finally:
        db.close()


def test_create_draft_refuses_empty_account(config):
    db = _db(config)
    try:
        task_id = _task(db)
        with pytest.raises(ValueError):
            _draft(db, task_id, account="  ")
    finally:
        db.close()


def test_edit_draft_changes_hash_and_keeps_draft(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        edited = edit_draft(
            db,
            send["id"],
            to=["other@example.org"],
            cc=["copy@example.org"],
            subject="Nouvel objet",
            body="Nouveau corps\r\nligne 2",
        )
        assert edited["status"] == "draft"
        assert json.loads(edited["to_addresses"]) == ["other@example.org"]
        assert json.loads(edited["cc_addresses"]) == ["copy@example.org"]
        assert edited["subject"] == "Nouvel objet"
        assert edited["body"] == "Nouveau corps\nligne 2"
        assert edited["message_hash"] == canonical_message_hash(
            ["other@example.org"],
            ["copy@example.org"],
            "Nouvel objet",
            "Nouveau corps\nligne 2",
        )
        assert edited["message_hash"] != send["message_hash"]
        # partial edit keeps untouched fields
        again = edit_draft(db, send["id"], subject="Encore un autre")
        assert json.loads(again["to_addresses"]) == ["other@example.org"]
        assert again["subject"] == "Encore un autre"
        assert again["message_hash"] != edited["message_hash"]
    finally:
        db.close()


def test_edit_draft_on_pending_approval_closes_ask_and_marker_in_same_tx(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        pending = set_pending_approval(db, send["id"])
        assert pending["status"] == "pending_approval"
        ask_id, marker_id = _approval_ask(db, task_id, send)
        assert db.get_ask(ask_id)["status"] == "pending"
        assert db.list_messages()[0]["status"] == "pending"

        edited = edit_draft(db, send["id"], body="Corps modifié")
        assert edited["status"] == "draft"
        assert edited["message_hash"] != send["message_hash"]
        assert edited["approval_ask_id"] is None
        assert edited["approved_at"] is None
        assert edited["approved_hash"] is None

        ask = db.get_ask(ask_id)
        assert ask["status"] == "cancelled"
        assert ask["closed_at"] is not None
        assert ask["closed_by"] == "draft"
        assert ask["close_reason"] == "draft_modified"
        message = db._conn.execute(
            "SELECT * FROM messages WHERE id = ?", (marker_id,)
        ).fetchone()
        assert message["status"] == "handled"
        assert message["handled_at"] is not None

        events_rows = db._conn.execute(
            "SELECT payload FROM events WHERE session_id = ? AND kind = 'ask.closed'",
            (f"task:{task_id}",),
        ).fetchall()
        assert events_rows
        payload = json.loads(events_rows[-1]["payload"])
        assert payload["ask_id"] == ask_id
        assert payload["status"] == "cancelled"
        assert payload["reason"] == "draft_modified"
        assert payload["closed_by"] == "draft"
        blob = json.dumps(payload)
        assert "Corps modifié" not in blob
        assert "person@example.org" not in blob
    finally:
        db.close()


def test_edit_draft_on_rejected_is_allowed_and_resets_to_draft(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-r",
            expected_hash=send["message_hash"],
            decision="Refuse",
        )
        assert get_send(db, send["id"])["status"] == "rejected"
        edited = edit_draft(db, send["id"], subject="Version corrigée")
        assert edited["status"] == "draft"
        assert edited["subject"] == "Version corrigée"
    finally:
        db.close()


def test_edit_draft_refused_once_approved_sending_sent_or_closed(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="Valide — envoyer",
        )
        assert get_send(db, send["id"])["status"] == "approved"
        with pytest.raises(ValueError):
            edit_draft(db, send["id"], body="Trop tard")

        begin_send(db, send["id"])
        assert get_send(db, send["id"])["status"] == "sending"
        with pytest.raises(ValueError):
            edit_draft(db, send["id"], body="Trop tard")

        record_sent(db, send["id"], message_id="<out@example.org>")
        assert get_send(db, send["id"])["status"] == "sent"
        with pytest.raises(ValueError):
            edit_draft(db, send["id"], body="Trop tard")

        # bounced is terminal too
        task2 = _task(db, "mission 2")
        send2 = _draft(db, task2)
        set_pending_approval(db, send2["id"])
        apply_approval(
            db,
            send2["id"],
            ask_id="ask-2",
            expected_hash=send2["message_hash"],
            decision="approve",
        )
        begin_send(db, send2["id"])
        record_sent(db, send2["id"])
        assert mark_send_bounced(db, send2["id"], info={"dsn": "550"}) is True
        assert get_send(db, send2["id"])["status"] == "bounced"
        with pytest.raises(ValueError):
            edit_draft(db, send2["id"], body="Trop tard")

        # cancelled is terminal too
        task3 = _task(db, "mission 3")
        send3 = _draft(db, task3)
        assert db.close_task_children(
            task3, reason="annulée", kinds=("send",)
        )["sends"] == 1
        assert get_send(db, send3["id"])["status"] == "cancelled"
        with pytest.raises(ValueError):
            edit_draft(db, send3["id"], body="Trop tard")
    finally:
        db.close()


def test_set_pending_approval_only_from_draft(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        with pytest.raises(ValueError):
            set_pending_approval(db, send["id"])
        assert get_send(db, send["id"])["status"] == "pending_approval"
    finally:
        db.close()


def test_apply_approval_requires_pending_status_exact_hash_and_approves(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        # not pending yet
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-x",
            expected_hash=send["message_hash"],
            decision="approve",
        ) is False
        assert get_send(db, send["id"])["status"] == "draft"

        set_pending_approval(db, send["id"])
        # wrong hash
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-x",
            expected_hash="0" * 64,
            decision="approve",
        ) is False
        assert get_send(db, send["id"])["status"] == "pending_approval"
        # missing ask_id
        assert apply_approval(
            db,
            send["id"],
            ask_id="",
            expected_hash=send["message_hash"],
            decision="approve",
        ) is False

        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="Valide — envoyer",
        ) is True
        approved = get_send(db, send["id"])
        assert approved["status"] == "approved"
        assert approved["approval_ask_id"] == "ask-ok"
        assert approved["approved_hash"] == send["message_hash"]
        assert approved["approved_at"] is not None
        # a second tap cannot apply twice
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        ) is False
        assert get_send(db, send["id"])["status"] == "approved"
    finally:
        db.close()


def test_apply_approval_rejects_without_nominating_hash(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-no",
            expected_hash="wrong",
            decision="Refuse",
        ) is False
        assert get_send(db, send["id"])["status"] == "pending_approval"
        assert apply_approval(
            db,
            send["id"],
            ask_id="ask-no",
            expected_hash=send["message_hash"],
            decision="Refuse",
        ) is True
        rejected = get_send(db, send["id"])
        assert rejected["status"] == "rejected"
        assert rejected["approved_hash"] is None
        assert rejected["approval_ask_id"] is None
    finally:
        db.close()


def test_begin_send_requires_approved_and_matching_hash(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        with pytest.raises(ValueError):
            begin_send(db, send["id"])
        set_pending_approval(db, send["id"])
        with pytest.raises(ValueError):
            begin_send(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        # tamper with draft after approval (simulates an invalidated approval)
        db._conn.execute(
            "UPDATE email_sends SET message_hash = ? WHERE id = ?",
            ("f" * 64, send["id"]),
        )
        db._conn.commit()
        with pytest.raises(ValueError):
            begin_send(db, send["id"])
        assert get_send(db, send["id"])["status"] == "approved"

        db._conn.execute(
            "UPDATE email_sends SET message_hash = ? WHERE id = ?",
            (send["message_hash"], send["id"]),
        )
        db._conn.commit()
        sending = begin_send(db, send["id"])
        assert sending["status"] == "sending"
        assert sending["send_started_at"] is not None
    finally:
        db.close()


def test_begin_send_refuses_when_another_send_is_in_flight(config):
    db = _db(config)
    try:
        task1 = _task(db, "mission 1")
        task2 = _task(db, "mission 2")
        send1 = _draft(db, task1)
        send2 = _draft(db, task2)
        for send, ask_id in ((send1, "ask-1"), (send2, "ask-2")):
            set_pending_approval(db, send["id"])
            apply_approval(
                db,
                send["id"],
                ask_id=ask_id,
                expected_hash=send["message_hash"],
                decision="approve",
            )
        begin_send(db, send1["id"])
        with pytest.raises(ValueError):
            begin_send(db, send2["id"])
        assert get_send(db, send2["id"])["status"] == "approved"
    finally:
        db.close()


def test_record_sent_and_mark_failed_require_sending(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        with pytest.raises(ValueError):
            record_sent(db, send["id"])
        with pytest.raises(ValueError):
            mark_send_failed(db, send["id"], reason="échec")
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        with pytest.raises(ValueError):
            record_sent(db, send["id"])
        with pytest.raises(ValueError):
            mark_send_failed(db, send["id"], reason="échec")
        begin_send(db, send["id"])
        sent = record_sent(db, send["id"], message_id=" <Out@Example.org> ")
        assert sent["status"] == "sent"
        assert sent["sent_at"] is not None
        assert sent["message_id"] == "<Out@Example.org>"
        with pytest.raises(ValueError):
            record_sent(db, send["id"])
        with pytest.raises(ValueError):
            mark_send_failed(db, send["id"], reason="trop tard")
        assert get_send(db, send["id"])["status"] == "sent"
    finally:
        db.close()


def test_mark_send_failed_stores_reason_and_frees_active_slot(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        begin_send(db, send["id"])
        failed = mark_send_failed(db, send["id"], reason="Gmail a refusé l'envoi")
        assert failed["status"] == "failed"
        assert failed["failure_reason"] == "Gmail a refusé l'envoi"
        assert active_send(db, task_id) is None
        # a new draft is allowed after a failed send
        new_send = _draft(db, task_id, subject="Nouvel essai")
        assert new_send["id"] != send["id"]
        assert get_send(db, send["id"])["status"] == "failed"
    finally:
        db.close()


def test_mark_send_bounced_only_from_sent_and_idempotent(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        assert mark_send_bounced(db, send["id"], info="pas envoyé") is False
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        begin_send(db, send["id"])
        record_sent(db, send["id"])
        assert mark_send_bounced(
            db, send["id"], info={"code": "550", "from": "mailer-daemon"}
        ) is True
        bounced = get_send(db, send["id"])
        assert bounced["status"] == "bounced"
        assert bounced["bounce_at"] is not None
        assert "550" in bounced["bounce_info"]
        assert mark_send_bounced(db, send["id"], info="encore") is False
        assert get_send(db, send["id"])["status"] == "bounced"
    finally:
        db.close()


def test_send_lifecycle_events_are_recorded_outside_activation_context(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        begin_send(db, send["id"])
        record_sent(db, send["id"])
        assert mark_send_bounced(db, send["id"], info={"code": "550"}) is True
        rows = db._conn.execute(
            "SELECT kind FROM events WHERE kind LIKE 'email.%' ORDER BY id"
        ).fetchall()
        kinds = [row["kind"] for row in rows]
        assert "email.draft" in kinds
        assert "email.submitted" in kinds
        assert "email.approved" in kinds
        assert "email.sent" in kinds
        assert "email.bounced" in kinds
    finally:
        db.close()


def test_close_active_sends_keeps_history_and_records_proof(config):
    db = _db(config)
    try:
        task_id = _task(db)
        first = _draft(db, task_id)
        set_pending_approval(db, first["id"])
        apply_approval(
            db,
            first["id"],
            ask_id="ask-1",
            expected_hash=first["message_hash"],
            decision="approve",
        )
        begin_send(db, first["id"])
        record_sent(db, first["id"], message_id="<first@example.org>")
        second = _draft(db, task_id, subject="Brouillon suivant")
        assert active_send(db, task_id)["id"] == second["id"]

        closed = db.close_task_children(
            task_id,
            reason="tâche terminée",
            kinds=("send",),
            closed_by="operator",
        )
        assert closed["sends"] == 1
        done = get_send(db, second["id"])
        assert done["status"] == "cancelled"
        assert done["close_reason"] == "tâche terminée"
        assert done["closed_by"] == "operator"
        assert done["closed_at"] is not None
        assert active_send(db, task_id) is None
        # history untouched
        kept = get_send(db, first["id"])
        assert kept["status"] == "sent"
        assert kept["message_id"] == "<first@example.org>"
        assert db.close_task_children(
            task_id, reason="encore", kinds=("send",), closed_by="operator"
        )["sends"] == 0
    finally:
        db.close()


def test_email_deliveries_reject_null_keys_and_enforce_uniques(config):
    db = _db(config)
    try:
        cols = {
            row["name"]: row
            for row in db._conn.execute("PRAGMA table_info(email_deliveries)")
        }
        assert cols["uidvalidity"]["notnull"] == 1
        assert cols["uid"]["notnull"] == 1
        insert = (
            "INSERT INTO email_deliveries "
            "(wait_id, uidvalidity, uid, message_id, delivered_at) "
            "VALUES (?, ?, ?, ?, '2026-12-20T00:00:00+00:00')"
        )
        db._conn.execute(insert, (1, "100", "7", "<first@example.org>"))
        db._conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (1, "100", "7", "<other@example.org>"))
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (1, None, "8", None))
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (1, "100", None, None))
        # same Message-ID for the same wait is rejected even with another UID
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (1, "100", "8", "<first@example.org>"))

        # same Message-ID for another wait, and multiple NULL Message-IDs with
        # distinct UID keys, are allowed
        db._conn.execute(insert, (2, "100", "8", "<first@example.org>"))
        db._conn.execute(insert, (1, "100", "9", None))
        db._conn.execute(insert, (1, "100", "10", None))
        db._conn.commit()
        count = db._conn.execute("SELECT COUNT(*) FROM email_deliveries").fetchone()[0]
        assert count == 4
    finally:
        db.close()


def test_commit_false_composes_and_can_rollback(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = create_draft(
            db,
            task_id=task_id,
            agent="browser",
            account="agent@example.org",
            to=["person@example.org"],
            cc=[],
            subject="Sujet",
            body="Corps",
            commit=False,
        )
        assert send["id"] > 0
        db._conn.rollback()
        assert active_send(db, task_id) is None

        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        ask_id, marker_id = _approval_ask(db, task_id, send)
        edit_draft(db, send["id"], body="brouillon non validé", commit=False)
        db._conn.rollback()
        assert get_send(db, send["id"])["status"] == "pending_approval"
        assert get_send(db, send["id"])["body"] == send["body"]
        assert db.get_ask(ask_id)["status"] == "pending"
        marker = db._conn.execute(
            "SELECT status FROM messages WHERE id = ?", (marker_id,)
        ).fetchone()
        assert marker["status"] == "pending"

        edit_draft(db, send["id"], body="brouillon validé", commit=False)
        db._conn.commit()
        assert get_send(db, send["id"])["status"] == "draft"
        assert db.get_ask(ask_id)["status"] == "cancelled"
    finally:
        db.close()


def test_events_recorded_after_commit_without_body(config):
    db = _db(config)
    try:
        task_id = _task(db)
        token = events.use_context(db, events.task_session_id(task_id), "browser")
        try:
            send = _draft(db, task_id)
        finally:
            events.reset_context(token)
        rows = db._conn.execute(
            "SELECT kind, payload FROM events WHERE kind LIKE 'email.%' COLLATE NOCASE"
        ).fetchall()
        draft_events = [r for r in rows if r["kind"] == "email.draft"]
        assert draft_events
        payload = json.loads(draft_events[-1]["payload"])
        assert payload["send_id"] == send["id"]
        assert payload["status"] == "draft"
        assert "body" not in payload
        assert "Bonjour" not in json.dumps(payload)
        assert "person@example.org" not in json.dumps(payload)
    finally:
        db.close()


def test_send_for_wait_requires_sent_send_of_same_task(config):
    db = _db(config)
    try:
        task_id = _task(db)
        other_task = _task(db, objective="autre mission")
        send = _draft(db, task_id)
        with pytest.raises(ValueError):
            send_for_wait(db, 9999, task_id=task_id)
        with pytest.raises(ValueError):
            send_for_wait(db, send["id"], task_id=task_id)  # draft, not sent
        with pytest.raises(ValueError):
            send_for_wait(db, send["id"], task_id=other_task)  # wrong task
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-test",
            expected_hash=send["message_hash"],
            decision="valide",
        )
        with pytest.raises(ValueError):
            send_for_wait(db, send["id"], task_id=task_id)  # approved, not sent
        begin_send(db, send["id"])
        record_sent(db, send["id"])
        ready = send_for_wait(db, send["id"], task_id=task_id)
        assert ready["id"] == send["id"] and ready["status"] == "sent"
    finally:
        db.close()


def _ignore_status_update(db: Database, status: str) -> None:
    db._conn.execute(
        f"""CREATE TRIGGER ignore_{status}_update
            BEFORE UPDATE OF status ON email_sends
            WHEN NEW.status = '{status}'
            BEGIN SELECT RAISE(IGNORE); END"""
    )
    db._conn.commit()


def test_begin_send_guard_rejects_stale_update_rowcount(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        _ignore_status_update(db, "sending")
        with pytest.raises(ValueError, match="approved"):
            begin_send(db, send["id"])
        current = get_send(db, send["id"])
        assert current["status"] == "approved"
        assert current["send_started_at"] is None
    finally:
        db.close()


def test_record_sent_guard_rejects_stale_update_rowcount(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        begin_send(db, send["id"])
        _ignore_status_update(db, "sent")
        with pytest.raises(ValueError, match="attestation"):
            record_sent(db, send["id"], message_id="<sent@example.org>")
        current = get_send(db, send["id"])
        assert current["status"] == "sending"
        assert current["sent_at"] is None
        assert current["message_id"] is None
    finally:
        db.close()


def test_mark_send_failed_guard_rejects_stale_update_rowcount(config):
    db = _db(config)
    try:
        task_id = _task(db)
        send = _draft(db, task_id)
        set_pending_approval(db, send["id"])
        apply_approval(
            db,
            send["id"],
            ask_id="ask-ok",
            expected_hash=send["message_hash"],
            decision="approve",
        )
        begin_send(db, send["id"])
        _ignore_status_update(db, "failed")
        with pytest.raises(ValueError, match="échec"):
            mark_send_failed(db, send["id"], reason="échec")
        current = get_send(db, send["id"])
        assert current["status"] == "sending"
        assert current["failure_reason"] is None
    finally:
        db.close()
