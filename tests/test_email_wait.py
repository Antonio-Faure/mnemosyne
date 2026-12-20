"""Email waits: durable identity, matching, idempotence, timeouts and bounces."""

from __future__ import annotations

import asyncio
import imaplib
import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage, Message
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.policy import default

import pytest

from mnemosyne import email_store
from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.db import Database
from mnemosyne.mailwatch import (
    body_text,
    deliver_match,
    effective_email_account,
    matches,
    poll_once,
    register_email_wait,
    resolve_credentials,
    timeout_wait,
    watcher_ready,
)
from mnemosyne.observatory import events
from mnemosyne.operator.models import WaitForEmailParams


def _db(config) -> Database:
    return Database(config.db_file())


def _ready_config(config, monkeypatch, *, user: str = "agent@example.org"):
    config.email.enabled = True
    config.email.imap_host = "imap.example.org"
    config.identity.agent_email = "agent@example.org"
    monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", user)
    monkeypatch.setenv("MNEMOSYNE_EMAIL_PASSWORD", "app-password")
    return config


def _running_task(db: Database, agent: str = "browser", objective: str = "email mission"):
    task_id = db.enqueue_task(agent, objective)
    db.set_task_status(task_id, "running", agent=agent)
    return task_id


def _message(
    *,
    sender: str = "Person <person@example.org>",
    to: str = "agent@example.org",
    subject: str = "Re: Asking for permission",
    body: str = "Yes, you may use the images.\n\nBest,",
    in_reply_to: str | None = "<outgoing@example.org>",
    date: datetime | None = None,
    auto: bool = False,
    message_id: str = "<reply@example.org>",
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = (date or datetime.now(UTC)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    if auto:
        msg["Auto-Submitted"] = "auto-replied"
    msg.set_content(body)
    return msg


def _wait(config, *, timeout_s: int = 0, **overrides) -> dict:
    db = _db(config)
    task_id = _running_task(db)
    marker = db.post_message("browser", "email", "marker", task_id)
    kwargs = {
        "from_address": "person@example.org",
        "subject_contains": "permission",
        "in_reply_to": "outgoing@example.org",
        "timeout_s": timeout_s,
        "marker_message_id": marker,
    }
    kwargs.update(overrides)
    wait_id = db.create_email_wait(task_id, "browser", **kwargs)
    wait = db.task_email_wait(task_id)
    db.close()
    assert wait is not None and wait["id"] == wait_id
    return wait


def _sent_send(
    db: Database,
    task_id: int,
    *,
    message_id: str | None = "<outgoing@example.org>",
    subject: str = "Demande d'autorisation",
    to: list[str] | None = None,
    cc: list[str] | None = None,
) -> dict:
    send = email_store.create_draft(
        db,
        task_id=task_id,
        agent="browser",
        account="agent@example.org",
        to=to or ["person@example.org"],
        cc=cc or [],
        subject=subject,
        body="Bonjour,\n\nPuis-je utiliser vos images ?\n",
    )
    email_store.set_pending_approval(db, send["id"])
    assert email_store.apply_approval(
        db,
        send["id"],
        ask_id="ask-test",
        expected_hash=send["message_hash"],
        decision="Valide — envoyer",
    )
    email_store.begin_send(db, send["id"])
    return email_store.record_sent(db, send["id"], message_id=message_id)


def test_effective_email_account_and_watcher_ready_requires_identity(config, monkeypatch):
    monkeypatch.delenv("MNEMOSYNE_EMAIL_USER", raising=False)
    monkeypatch.delenv("MNEMOSYNE_EMAIL_PASSWORD", raising=False)
    config.identity.agent_email = " Agent@Example.Org "
    config.email.imap_host = "imap.example.org"
    assert effective_email_account(config) == "agent@example.org"

    config.email.enabled = False
    assert watcher_ready(config, None) is False

    config.email.enabled = True
    config.email.imap_host = ""
    assert watcher_ready(config, None) is False
    config.email.imap_host = "imap.example.org"
    assert watcher_ready(config, None) is False

    monkeypatch.setenv("MNEMOSYNE_EMAIL_PASSWORD", "app-password")
    assert watcher_ready(config, None) is False
    monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", "other@example.org")
    assert watcher_ready(config, None) is False
    monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", " AGENT@EXAMPLE.ORG ")
    assert watcher_ready(config, None) is True
    assert resolve_credentials(config, None) == ("AGENT@EXAMPLE.ORG", "app-password")

    config.identity.agent_email = None
    assert watcher_ready(config, None) is False


def test_matches_sender_subject_and_thread(config):
    config.identity.agent_email = "agent@example.org"
    wait = _wait(config)
    assert matches(wait, _message(), config) is True
    assert matches(wait, _message(sender="Other <other@example.org>"), config) is False
    assert matches(wait, _message(subject="Hello"), config) is False
    assert matches(wait, _message(in_reply_to="<other@example.org>"), config) is False


def test_matches_rejects_own_address_and_automatic_replies(config):
    config.identity.agent_email = "agent@example.org"
    wait = _wait(config)
    assert matches(wait, _message(sender="Agent <agent@example.org>"), config) is False
    assert matches(wait, _message(auto=True), config) is False


def test_matches_rejects_old_messages(config):
    config.identity.agent_email = "agent@example.org"
    wait = _wait(config)
    old = _message()
    old.replace_header("Date", "Mon, 01 Jan 2001 00:00:00 +0000")
    assert matches(wait, old, config) is False


def test_matches_requires_at_least_one_criterion_and_no_body_only(config):
    config.identity.agent_email = "agent@example.org"
    wait = _wait(config, from_address=None, in_reply_to=None, subject_contains="permission")
    assert matches(wait, _message(), config) is False


def test_from_address_accepts_exact_or_at_domain_and_refuses_bare_substring(config):
    config.identity.agent_email = "agent@example.org"
    domain = _wait(config, from_address="@example.org", in_reply_to=None, subject_contains=None)
    assert matches(domain, _message(sender="Person <person@example.org>"), config) is True
    assert matches(domain, _message(sender="Other <other@example.org>"), config) is True
    assert matches(domain, _message(sender="Other <other@example.net>"), config) is False

    exact = _wait(
        config, from_address="person@example.org", in_reply_to=None, subject_contains=None
    )
    assert matches(exact, _message(sender="PERSON <person@example.org>"), config) is True
    assert matches(exact, _message(sender="Other <other@example.org>"), config) is False

    legacy = _wait(config, from_address="person", in_reply_to=None, subject_contains=None)
    assert matches(legacy, _message(sender="Person <person@example.org>"), config) is False


def test_matches_with_send_id_uses_recipient_and_message_id(config):
    config.identity.agent_email = "agent@example.org"
    db = _db(config)
    try:
        task_id = _running_task(db)
        send = _sent_send(db, task_id, message_id="<outgoing@example.org>")
        wait = {
            "id": 1,
            "task_id": task_id,
            "send_id": send["id"],
            "from_address": None,
            "subject_contains": None,
            "in_reply_to": None,
            "created_at": datetime.now(UTC).isoformat(),
            "scan_since": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        }
        ok = _message(
            sender="Person <person@example.org>",
            subject="Re: anything",
            in_reply_to="<outgoing@example.org>",
        )
        assert matches(wait, ok, config, send=send) is True
        # wrong sender is excluded even with the right Message-ID
        assert (
            matches(
                wait,
                _message(
                    sender="Other <other@example.org>",
                    in_reply_to="<outgoing@example.org>",
                ),
                config,
                send=send,
            )
            is False
        )
        # known Message-ID must be referenced; subject alone is not enough
        assert (
            matches(
                wait,
                _message(
                    sender="person@example.org",
                    subject="Re: Demande d'autorisation",
                    in_reply_to=None,
                ),
                config,
                send=send,
            )
            is False
        )
        assert (
            matches(
                wait,
                _message(
                    sender="person@example.org",
                    in_reply_to="<outgoing@example.org>",
                    auto=True,
                ),
                config,
                send=send,
            )
            is False
        )
    finally:
        db.close()


def test_matches_with_send_id_accepts_cc_recipient_reply(config):
    config.identity.agent_email = "agent@example.org"
    db = _db(config)
    try:
        task_id = _running_task(db)
        send = _sent_send(
            db,
            task_id,
            message_id="<outgoing@example.org>",
            to=["person@example.org"],
            cc=["copy@example.org"],
        )
        wait = {
            "id": 1,
            "task_id": task_id,
            "send_id": send["id"],
            "from_address": None,
            "subject_contains": None,
            "in_reply_to": None,
            "created_at": send["sent_at"],
            "scan_since": (
                datetime.fromisoformat(send["sent_at"]) - timedelta(hours=1)
            ).isoformat(),
        }
        reply = _message(
            sender="Copy <copy@example.org>",
            in_reply_to="<outgoing@example.org>",
        )
        assert matches(wait, reply, config, send=send) is True
    finally:
        db.close()


def test_matches_with_send_id_without_message_id_falls_back_to_reply_subject_and_date(
    config,
):
    config.identity.agent_email = "agent@example.org"
    db = _db(config)
    try:
        task_id = _running_task(db)
        send = _sent_send(
            db, task_id, message_id=None, subject="Demande d'autorisation"
        )
        wait = {
            "id": 1,
            "task_id": task_id,
            "send_id": send["id"],
            "from_address": None,
            "subject_contains": None,
            "in_reply_to": None,
            "created_at": send["sent_at"],
            "scan_since": (
                datetime.fromisoformat(send["sent_at"]) - timedelta(hours=1)
            ).isoformat(),
        }
        reply = _message(
            sender="person@example.org",
            subject="RE: Demande d'autorisation",
            in_reply_to=None,
            date=datetime.fromisoformat(send["sent_at"]) + timedelta(minutes=5),
        )
        assert matches(wait, reply, config, send=send) is True
        wrong_subject = _message(
            sender="person@example.org",
            subject="Autre sujet",
            in_reply_to=None,
            date=datetime.fromisoformat(send["sent_at"]) + timedelta(minutes=5),
        )
        assert matches(wait, wrong_subject, config, send=send) is False
        too_old = _message(
            sender="person@example.org",
            subject="Re: Demande d'autorisation",
            in_reply_to=None,
            date=datetime.fromisoformat(send["sent_at"]) - timedelta(hours=2),
        )
        assert matches(wait, too_old, config, send=send) is False
    finally:
        db.close()


def test_body_text_plain_and_html():
    plain = EmailMessage()
    plain.set_content("line one\n\nline two")
    assert "line one" in body_text(plain, 100)

    html = EmailMessage()
    html.set_content("<p>Hello <b>world</b></p>", subtype="html")
    text = body_text(html, 100)
    assert "Hello" in text and "world" in text and "<p>" not in text


def test_register_email_wait_parks_task_with_durable_fields(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        before = datetime.now(UTC)
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(from_address="person@example.org"),
            vault_get=None,
        )
        assert db.task_waiting_on_email(task_id) is True
        assert db.next_task() is None  # parked
        marker = db.pending_task_messages(task_id, "email")
        assert marker and marker[0]["sender"] == "browser"
        assert marker[0]["body"].startswith("[EMAIL WAIT]")
        wait = db.task_email_wait(task_id)
        assert wait["id"] == wait_id
        assert wait["account"] == "agent@example.org"
        assert wait["last_checked_uid"] == 0
        assert wait["scan_since"] is not None
        scan = datetime.fromisoformat(wait["scan_since"])
        assert before - timedelta(hours=1, seconds=5) <= scan <= before
    finally:
        db.close()


def test_register_email_wait_event_bounds_previews(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        token = events.use_context(db, events.task_session_id(task_id), "browser")
        try:
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(
                    from_address="person@example.org",
                    reason=("raison " + "SECRET_BODY " * 80),
                ),
                vault_get=None,
            )
        finally:
            events.reset_context(token)
        row = db._conn.execute(
            "SELECT payload FROM events WHERE kind = 'email.wait'"
        ).fetchone()
        payload = json.loads(row["payload"])
        assert len(payload["reason"]) <= 201
        assert payload["reason"].endswith("…")
        assert len(payload["reason"]) < len("raison " + "SECRET_BODY " * 80)
    finally:
        db.close()


def test_register_requires_ready_watcher_and_matching_identity(config, monkeypatch):
    config.email.enabled = False
    config.identity.agent_email = "agent@example.org"
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        with pytest.raises(ValueError, match="veille email"):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(from_address="person@example.org"),
                vault_get=None,
            )
        assert db.task_email_wait(task_id) is None
        assert db.pending_task_messages(task_id, "email") == []

        _ready_config(config, monkeypatch, user="other@example.org")
        with pytest.raises(ValueError, match="veille email"):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(from_address="person@example.org"),
                vault_get=None,
            )
        assert db.task_email_wait(task_id) is None
        assert db.pending_task_messages(task_id, "email") == []
    finally:
        db.close()


def test_register_refuses_invalid_criteria_without_marker(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        for params in (
            WaitForEmailParams(),
            WaitForEmailParams(subject_contains="permission"),
            WaitForEmailParams(from_address="person"),
        ):
            with pytest.raises(ValueError):
                register_email_wait(
                    config,
                    db,
                    mailbox,
                    agent="browser",
                    task_id=task_id,
                    params=params,
                    vault_get=None,
                )
        assert db.task_email_wait(task_id) is None
        assert db.pending_task_messages(task_id, "email") == []
    finally:
        db.close()


def test_register_refuses_missing_or_not_sent_or_consumed_send(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        with pytest.raises(ValueError):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(send_id=9999),
                vault_get=None,
            )

        draft = email_store.create_draft(
            db,
            task_id=task_id,
            agent="browser",
            account="agent@example.org",
            to=["person@example.org"],
            cc=[],
            subject="Objet",
            body="Corps",
        )
        with pytest.raises(ValueError):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(send_id=draft["id"]),
                vault_get=None,
            )
        assert db.pending_task_messages(task_id, "email") == []
        assert db.task_email_wait(task_id) is None

        # finish the send as sent, then a second wait on the same send is refused
        email_store.set_pending_approval(db, draft["id"])
        email_store.apply_approval(
            db,
            draft["id"],
            ask_id="ask-test",
            expected_hash=draft["message_hash"],
            decision="valide",
        )
        email_store.begin_send(db, draft["id"])
        email_store.record_sent(db, draft["id"], message_id="<sent@example.org>")
        other_task = _running_task(db, objective="autre mission")
        with pytest.raises(ValueError):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=other_task,
                params=WaitForEmailParams(send_id=draft["id"]),
                vault_get=None,
            )
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=draft["id"]),
            vault_get=None,
        )
        wait = db.task_email_wait(task_id)
        assert wait["id"] == wait_id and wait["send_id"] == draft["id"]
        closed = db.close_task_children(
            task_id, reason="test", kinds=("wait",)
        )
        assert closed["waits"] == 1
        # A cancelled wait no longer consumes the sent email: a fresh wait is allowed.
        replacement = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=draft["id"]),
            vault_get=None,
        )
        assert replacement != wait_id
        assert db.task_email_wait(task_id)["id"] == replacement
        assert db.close_task_children(
            task_id, reason="test", kinds=("wait",)
        )["waits"] == 1
    finally:
        db.close()


def test_register_allows_send_id_with_explicit_narrowing(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        send = _sent_send(
            db,
            task_id,
            message_id="<outgoing@example.org>",
            to=["person@example.org"],
            cc=["copy@example.org"],
        )
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(
                send_id=send["id"],
                from_address="person@example.org",
                in_reply_to="<outgoing@example.org>",
            ),
            vault_get=None,
        )
        wait = db.task_email_wait(task_id)
        assert wait["id"] == wait_id
        assert wait["send_id"] == send["id"]
        assert wait["from_address"] == "person@example.org"
        assert wait["in_reply_to"] == "<outgoing@example.org>"
        assert matches(
            wait,
            _message(
                sender="Person <person@example.org>",
                in_reply_to="<outgoing@example.org>",
            ),
            config,
            send=send,
        ) is True
        assert matches(
            wait,
            _message(
                sender="Other <other@example.org>",
                in_reply_to="<outgoing@example.org>",
            ),
            config,
            send=send,
        ) is False
    finally:
        db.close()


def test_register_refuses_second_pending_wait_for_task(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(from_address="person@example.org"),
            vault_get=None,
        )
        with pytest.raises(ValueError):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(from_address="other@example.org"),
                vault_get=None,
            )
        assert len(db.pending_task_messages(task_id, "email")) == 1
    finally:
        db.close()


def test_register_rolls_back_marker_if_wait_creation_fails(config, monkeypatch):
    _ready_config(config, monkeypatch)
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        monkeypatch.setattr(
            db,
            "create_email_wait",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError):
            register_email_wait(
                config,
                db,
                mailbox,
                agent="browser",
                task_id=task_id,
                params=WaitForEmailParams(from_address="person@example.org"),
                vault_get=None,
            )
        assert db.pending_task_messages(task_id, "email") == []
        assert db.pending_task_messages(task_id, "browser") == []
        assert db.task_email_wait(task_id) is None
        assert db.pending_email_waits() == []
    finally:
        db.close()


def _install_imap(monkeypatch, messages: dict[str, bytes], *, uidvalidity: str = "1"):
    state = {"uidvalidity": uidvalidity, "messages": dict(messages), "fail": False}

    class FakeIMAP:
        def __init__(self, host: str, port: int, timeout: float | None = None):
            self.host = host
            self.port = port
            self.searches: list[tuple] = []

        def login(self, user: str, password: str):
            if state["fail"]:
                raise imaplib.IMAP4.error("login failed")
            return "OK", [b""]

        def select(self, folder: str, readonly: bool = False):
            return "OK", [b"1"]

        def response(self, code: str):
            if code.upper() == "UIDVALIDITY":
                return "UIDVALIDITY", [str(state["uidvalidity"]).encode()]
            return None, [None]

        def uid(self, command: str, *args):
            if command == "search":
                self.searches.append(args)
                uids = sorted(int(uid) for uid in state["messages"])
                return "OK", [" ".join(str(uid) for uid in uids).encode()]
            if command == "fetch":
                uid = str(args[0])
                if uid in state["messages"]:
                    return "OK", [(b"1", state["messages"][uid])]
                return "NO", []
            return "NO", []

        def logout(self):
            return "BYE", [b""]

    monkeypatch.setattr("mnemosyne.mailwatch.imaplib.IMAP4_SSL", FakeIMAP)
    return state


def test_deliver_wakes_task_and_marks_marker(config):
    wait = _wait(config)
    db = Database(config.db_file())
    msg = _message()
    try:
        assert deliver_match(config, db, wait, b"42", msg) is True
        assert db.task_waiting_on_email(wait["task_id"]) is False
        messages = db.pending_task_messages(wait["task_id"], "browser")
        assert len(messages) == 1
        assert messages[0]["sender"] == "email"
        assert "Yes, you may use the images." in messages[0]["body"]
        assert "Subject: Re: Asking for permission" in messages[0]["body"]
        marker = db.pending_task_messages(wait["task_id"], "email")
        assert marker == []  # marker handled
        task = db.next_task()
        assert task is not None and task["id"] == wait["task_id"]
        row = db._conn.execute(
            "SELECT status, matched_uid, matched_uidvalidity, matched_message_id "
            "FROM email_waits WHERE id = ?",
            (wait["id"],),
        ).fetchone()
        assert row["status"] == "matched"
        assert row["matched_uid"] == "42"
        delivery_count = db._conn.execute(
            "SELECT COUNT(*) FROM email_deliveries WHERE wait_id = ?",
            (wait["id"],),
        ).fetchone()[0]
        assert delivery_count == 1
        # same message cannot be delivered twice
        assert deliver_match(config, db, wait, b"42", msg) is False
        assert len(db.pending_task_messages(wait["task_id"], "browser")) == 1
    finally:
        db.close()


def test_delivery_is_idempotent_on_uid_key(config):
    wait = _wait(config)
    db = Database(config.db_file())
    try:
        uidvalidity = "7"
        assert (
            db.deliver_email_wait(
                wait["id"],
                uidvalidity=uidvalidity,
                uid="42",
                from_address="person@example.org",
                subject="Re: Asking for permission",
                message_id="<reply@example.org>",
                body="first",
            )
            is True
        )
        assert (
            db.deliver_email_wait(
                wait["id"],
                uidvalidity=uidvalidity,
                uid="42",
                from_address="person@example.org",
                subject="Re: Asking for permission",
                message_id="<reply@example.org>",
                body="second",
            )
            is False
        )
        # even if a pending wait had a delivery row for that UID key, no duplicate
        other_wait = _wait(config)
        db._conn.execute(
            """INSERT INTO email_deliveries
               (wait_id, uidvalidity, uid, message_id, delivered_at)
               VALUES (?, '9', '5', NULL, ?)""",
            (other_wait["id"], datetime.now(UTC).isoformat()),
        )
        db._conn.commit()
        assert (
            db.deliver_email_wait(
                other_wait["id"],
                uidvalidity="9",
                uid="5",
                from_address="person@example.org",
                subject="x",
                message_id="<different@example.org>",
                body="should not deliver",
            )
            is False
        )
        assert db.pending_task_messages(other_wait["task_id"], "browser") == []
        assert len(db.pending_task_messages(wait["task_id"], "browser")) == 1
    finally:
        db.close()


def test_timeout_wakes_task_with_system_message(config):
    wait = _wait(config, timeout_s=1)
    db = Database(config.db_file())
    try:
        assert timeout_wait(db, wait) is True
        messages = db.pending_task_messages(wait["task_id"], "browser")
        assert len(messages) == 1
        assert messages[0]["sender"] == "system"
        assert "TIMEOUT" in messages[0]["body"]
        assert db.task_email_wait(wait["task_id"]) is None
        row = db._conn.execute(
            "SELECT status, timeout_at FROM email_waits WHERE id = ?", (wait["id"],)
        ).fetchone()
        assert row["status"] == "timed_out"
        assert row["timeout_at"] is not None
        assert timeout_wait(db, wait) is False
        assert len(db.pending_task_messages(wait["task_id"], "browser")) == 1
    finally:
        db.close()


def test_timeout_email_wait_does_not_set_matched_at_and_rolls_back_zero_row(
    config,
):
    wait = _wait(config, timeout_s=1)
    db = Database(config.db_file())
    try:
        assert db.timeout_email_wait(wait["id"], note="délai dépassé") is True
        row = db._conn.execute(
            "SELECT status, timeout_at, matched_at, matched_uid, note "
            "FROM email_waits WHERE id = ?",
            (wait["id"],),
        ).fetchone()
        assert row["status"] == "timed_out"
        assert row["timeout_at"] is not None
        assert row["matched_at"] is None
        assert row["matched_uid"] is None

        task2 = _running_task(db, objective="seconde attente")
        marker2 = db.post_message("browser", "email", "marker", task2)
        wait2 = db.create_email_wait(
            task2,
            "browser",
            from_address="person@example.org",
            timeout_s=1,
            marker_message_id=marker2,
        )
        db._conn.execute(
            f"""CREATE TRIGGER ignore_timeout_{wait2} BEFORE UPDATE ON email_waits
                WHEN OLD.id = {wait2} AND NEW.status = 'timed_out'
                BEGIN SELECT RAISE(IGNORE); END"""
        )
        db._conn.commit()
        assert db.timeout_email_wait(wait2) is False
        row2 = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait2,)
        ).fetchone()
        assert row2["status"] == "pending"
        assert db.pending_task_messages(task2, "browser") == []
    finally:
        db.close()


def test_poll_once_delivers_matching_email(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(
        monkeypatch, {"1": _message().as_bytes(policy=default)}, uidvalidity="11"
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(from_address="person@example.org"),
            vault_get=None,
        )
        handled = asyncio.run(poll_once(config, db, None))
        assert handled == 1
        assert db.task_waiting_on_email(task_id) is False
        messages = db.pending_task_messages(task_id, "browser")
        assert len(messages) == 1
        assert messages[0]["sender"] == "email"
        assert "EMAIL RECEIVED" in messages[0]["body"]
        assert db.next_task()["id"] == task_id
        wait = db._conn.execute(
            "SELECT * FROM email_waits WHERE task_id = ? ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        assert wait["status"] == "matched"
        assert wait["matched_uidvalidity"] == "11"
        assert state["messages"]  # fake used
        # second poll is a no-op / no duplicate message
        assert asyncio.run(poll_once(config, db, None)) == 0
        assert len(db.pending_task_messages(task_id, "browser")) == 1
    finally:
        db.close()


def test_poll_finds_reply_that_arrived_before_wait_registration(config, monkeypatch):
    _ready_config(config, monkeypatch)
    reply = _message(
        sender="person@example.org",
        subject="Re: Asking for permission",
        in_reply_to="<outgoing@example.org>",
    )
    state = _install_imap(
        monkeypatch, {"1": reply.as_bytes(policy=default)}, uidvalidity="1"
    )
    db = _db(config)
    task_a = _running_task(db, objective="mission A")
    task_b = _running_task(db, objective="mission B")
    mailbox = Mailbox(db)
    try:
        # first poll scans UID 1 for another wait, advancing its cursor
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_a,
            params=WaitForEmailParams(from_address="other@example.net"),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 0
        wait_a = db.task_email_wait(task_a)
        assert wait_a["last_checked_uid"] == 1
        assert state["messages"]

        # the reply to task B arrived before its wait was registered
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_b,
            params=WaitForEmailParams(from_address="person@example.org"),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 1
        messages = db.pending_task_messages(task_b, "browser")
        assert len(messages) == 1 and "EMAIL RECEIVED" in messages[0]["body"]
        assert db.task_waiting_on_email(task_a) is True
    finally:
        db.close()


def test_poll_resets_cursor_when_uidvalidity_changes(config, monkeypatch):
    _ready_config(config, monkeypatch)
    wrong = _message(sender="other@example.net").as_bytes(policy=default)
    right = _message(sender="person@example.org").as_bytes(policy=default)
    state = _install_imap(monkeypatch, {"5": wrong}, uidvalidity="100")
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(from_address="person@example.org"),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 0
        wait = db.task_email_wait(task_id)
        assert wait["last_checked_uid"] == 5

        # mailbox rebuilt: same UID number now refers to the matching reply
        state["uidvalidity"] = "200"
        state["messages"] = {"5": right}
        assert asyncio.run(poll_once(config, db, None)) == 1
        matched = db._conn.execute(
            "SELECT * FROM email_waits WHERE id = ?", (wait["id"],)
        ).fetchone()
        assert matched["status"] == "matched"
        assert matched["matched_uidvalidity"] == "200"
        assert len(db.pending_task_messages(task_id, "browser")) == 1
    finally:
        db.close()


def test_poll_delivers_timeout_even_when_imap_fails_or_disabled(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(monkeypatch, {})
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(
                from_address="person@example.org", timeout_s=1
            ),
            vault_get=None,
        )
        old = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        db._conn.execute(
            "UPDATE email_waits SET created_at = ? WHERE id = ?", (old, wait_id)
        )
        db._conn.commit()
        config.email.enabled = False
        state["fail"] = True
        assert asyncio.run(poll_once(config, db, None)) == 1
        wait = db._conn.execute(
            "SELECT status, timeout_at FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "timed_out"
        assert wait["timeout_at"] is not None
        messages = db.pending_task_messages(task_id, "browser")
        assert len(messages) == 1 and "TIMEOUT" in messages[0]["body"]
        marker = db.pending_task_messages(task_id, "email")
        assert marker == []
    finally:
        db.close()


def test_poll_times_out_while_other_wait_survives_imap_error(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(monkeypatch, {})
    state["fail"] = True
    db = _db(config)
    mailbox = Mailbox(db)
    task_due = _running_task(db, objective="échéance")
    task_wait = _running_task(db, objective="attente longue")
    try:
        due_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_due,
            params=WaitForEmailParams(
                from_address="person@example.org", timeout_s=1
            ),
            vault_get=None,
        )
        db._conn.execute(
            "UPDATE email_waits SET created_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(seconds=10)).isoformat(), due_id),
        )
        db._conn.commit()
        register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_wait,
            params=WaitForEmailParams(
                from_address="other@example.org", timeout_s=3600
            ),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 1
        assert db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (due_id,)
        ).fetchone()["status"] == "timed_out"
        assert db.task_email_wait(task_wait) is not None
    finally:
        db.close()


def _bounce_message(
    *,
    send_message_id: str = "<outgoing@example.org>",
    recipient: str = "person@example.org",
    sender: str = "Mail Delivery Subsystem <mailer-daemon@example.org>",
    subject: str = "Delivery Status Notification (Failure)",
) -> MIMEMultipart:
    msg = MIMEMultipart("report", report_type="delivery-status")
    msg["From"] = sender
    msg["To"] = "agent@example.org"
    msg["Subject"] = subject
    msg["Date"] = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")
    msg["Message-ID"] = "<bounce@example.org>"
    msg.attach(MIMEText("Delivery failed.", "plain"))
    status = Message()
    status.set_type("message/delivery-status")
    per_message = Message()
    per_message.set_payload("Reporting-MTA: dns; mx.example.org\n")
    per_recipient = Message()
    per_recipient.set_payload(
        f"Final-Recipient: rfc822; {recipient}\n"
        f"Original-Message-ID: {send_message_id}\n"
    )
    status.set_payload([per_message, per_recipient])
    msg.attach(status)
    return msg


def test_poll_dsn_bounce_marks_send_bounced_and_wait_failed(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(
        monkeypatch,
        {"10": _bounce_message().as_bytes(policy=default)},
        uidvalidity="3",
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        send = _sent_send(db, task_id, message_id="<outgoing@example.org>")
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=send["id"]),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 1
        assert email_store.get_send(db, send["id"])["status"] == "bounced"
        wait = db._conn.execute(
            "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "failed"
        assert wait["closed_at"] is not None
        assert wait["matched_uid"] == "10"
        messages = db.pending_task_messages(task_id, "browser")
        assert len(messages) == 1
        assert messages[0]["sender"] == "system"
        assert messages[0]["body"].startswith("[EMAIL BOUNCE]")
        assert "mailer-daemon" in messages[0]["body"]
        assert "Delivery Status" in messages[0]["body"]
        assert db.pending_task_messages(task_id, "email") == []
        assert state["messages"]
        # no second bounce message
        assert asyncio.run(poll_once(config, db, None)) == 0
    finally:
        db.close()


def test_subject_word_bounce_alone_never_marks_send_bounced(config, monkeypatch):
    _ready_config(config, monkeypatch)
    plain = _message(
        sender="person@example.org",
        subject="Re: bounce undelivered",
        in_reply_to="<outgoing@example.org>",
    )
    state = _install_imap(
        monkeypatch, {"10": plain.as_bytes(policy=default)}, uidvalidity="3"
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        send = _sent_send(db, task_id, message_id="<outgoing@example.org>")
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=send["id"]),
            vault_get=None,
        )
        # A normal reply, even with "bounce" in the subject, is a reply not a bounce.
        assert asyncio.run(poll_once(config, db, None)) == 1
        assert email_store.get_send(db, send["id"])["status"] == "sent"
        wait = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "matched"
        assert state["messages"]
    finally:
        db.close()


def test_dsn_bounce_for_send_b_does_not_bounce_pending_send_a(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(
        monkeypatch,
        {
            "10": _bounce_message(
                send_message_id="<send-b@example.org>",
                recipient="person-b@example.org",
            ).as_bytes(policy=default)
        },
        uidvalidity="3",
    )
    db = _db(config)
    task_a = _running_task(db, objective="mission A")
    task_b = _running_task(db, objective="mission B")
    mailbox = Mailbox(db)
    try:
        send_a = _sent_send(
            db,
            task_a,
            message_id="<send-a@example.org>",
            to=["person-a@example.org"],
        )
        send_b = _sent_send(
            db,
            task_b,
            message_id="<send-b@example.org>",
            to=["person-b@example.org"],
        )
        wait_a = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_a,
            params=WaitForEmailParams(send_id=send_a["id"]),
            vault_get=None,
        )
        wait_b = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_b,
            params=WaitForEmailParams(send_id=send_b["id"]),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 1
        assert email_store.get_send(db, send_a["id"])["status"] == "sent"
        assert email_store.get_send(db, send_b["id"])["status"] == "bounced"
        row_a = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_a,)
        ).fetchone()
        row_b = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_b,)
        ).fetchone()
        assert row_a["status"] == "pending"
        assert row_b["status"] == "failed"
        assert db.pending_task_messages(task_a, "browser") == []
        bounce = db.pending_task_messages(task_b, "browser")
        assert len(bounce) == 1 and bounce[0]["body"].startswith("[EMAIL BOUNCE]")
        assert state["messages"]
    finally:
        db.close()


def test_poll_quoted_dsn_fields_in_text_part_do_not_bounce(config, monkeypatch):
    _ready_config(config, monkeypatch)
    quoted = MIMEMultipart("report", report_type="delivery-status")
    quoted["From"] = "Mail Delivery Subsystem <mailer-daemon@example.org>"
    quoted["To"] = "agent@example.org"
    quoted["Subject"] = "Delivery Status Notification"
    quoted["Message-ID"] = "<fake-dsn@example.org>"
    quoted["Date"] = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")
    quoted.attach(
        MIMEText(
            "Human readable text that merely quotes another message:\n"
            "Original-Message-ID: <outgoing@example.org>\n"
            "Final-Recipient: rfc822; person@example.org\n",
            "plain",
        )
    )
    state = _install_imap(
        monkeypatch, {"10": quoted.as_bytes(policy=default)}, uidvalidity="3"
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        send = _sent_send(db, task_id, message_id="<outgoing@example.org>")
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=send["id"]),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 0
        assert email_store.get_send(db, send["id"])["status"] == "sent"
        wait = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "pending"
        assert db.pending_task_messages(task_id, "browser") == []
        assert state["messages"]
    finally:
        db.close()


def test_postmaster_reply_quoting_original_does_not_bounce(config, monkeypatch):
    _ready_config(config, monkeypatch)
    quoted = _message(
        sender="Postmaster <postmaster@example.org>",
        subject="Re: your message",
        in_reply_to=None,
        body=(
            "Quoted original:\n"
            "Message-ID: <outgoing@example.org>\n"
            "Final-Recipient: rfc822; person@example.org\n"
        ),
    )
    state = _install_imap(
        monkeypatch, {"10": quoted.as_bytes(policy=default)}, uidvalidity="3"
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        send = _sent_send(db, task_id, message_id="<outgoing@example.org>")
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(send_id=send["id"]),
            vault_get=None,
        )
        assert asyncio.run(poll_once(config, db, None)) == 0
        assert email_store.get_send(db, send["id"])["status"] == "sent"
        wait = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "pending"
        assert db.pending_task_messages(task_id, "browser") == []
        assert state["messages"]
    finally:
        db.close()


def test_poll_matches_due_wait_before_timing_it_out(config, monkeypatch):
    _ready_config(config, monkeypatch)
    reply = _message(
        sender="person@example.org",
        subject="Re: Asking for permission",
        in_reply_to="<outgoing@example.org>",
    )
    state = _install_imap(
        monkeypatch, {"1": reply.as_bytes(policy=default)}, uidvalidity="1"
    )
    db = _db(config)
    task_id = _running_task(db)
    mailbox = Mailbox(db)
    try:
        wait_id = register_email_wait(
            config,
            db,
            mailbox,
            agent="browser",
            task_id=task_id,
            params=WaitForEmailParams(
                from_address="person@example.org", timeout_s=1
            ),
            vault_get=None,
        )
        db._conn.execute(
            "UPDATE email_waits SET created_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(seconds=10)).isoformat(), wait_id),
        )
        db._conn.commit()
        assert asyncio.run(poll_once(config, db, None)) == 1
        wait = db._conn.execute(
            "SELECT status FROM email_waits WHERE id = ?", (wait_id,)
        ).fetchone()
        assert wait["status"] == "matched"
        messages = db.pending_task_messages(task_id, "browser")
        assert len(messages) == 1
        assert "EMAIL RECEIVED" in messages[0]["body"]
        assert "TIMEOUT" not in messages[0]["body"]
        assert state["messages"]
    finally:
        db.close()


def test_poll_skips_wait_registered_for_another_account(config, monkeypatch):
    _ready_config(config, monkeypatch)
    state = _install_imap(
        monkeypatch, {"1": _message().as_bytes(policy=default)}, uidvalidity="1"
    )
    db = _db(config)
    task_id = _running_task(db)
    try:
        db.create_email_wait_with_marker(
            task_id,
            "browser",
            marker_body="marker",
            from_address="person@example.org",
            account="other@example.org",
            scan_since=(datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        )
        assert asyncio.run(poll_once(config, db, None)) == 0
        wait = db.task_email_wait(task_id)
        assert wait is not None and wait["status"] == "pending"
        assert wait["last_checked_uid"] == 0
        assert db.pending_task_messages(task_id, "browser") == []
        assert state["messages"]
    finally:
        db.close()


async def test_bootstrap_arms_email_watch_for_pending_wait_when_disabled(config):
    from mnemosyne.heartbeat.scheduler import Heartbeat

    config.email.enabled = False
    hb = Heartbeat(config)
    try:
        hb.bootstrap()
        assert hb.engine.db.has_open_job("email_watch") is False

        db = hb.engine.db
        task_id = _running_task(db)
        marker = db.post_message("browser", "email", "marker", task_id)
        db.create_email_wait(
            task_id,
            "browser",
            from_address="person@example.org",
            marker_message_id=marker,
        )
        hb.bootstrap()
        assert hb.engine.db.has_open_job("email_watch") is True
    finally:
        await hb.aclose()


def test_cancel_cleanup_removes_email_wait(config):
    wait = _wait(config)
    db = Database(config.db_file())
    try:
        db.delete_task_email_waits(wait["task_id"])
        assert db.task_waiting_on_email(wait["task_id"]) is False
    finally:
        db.close()


def test_startup_migration_clears_legacy_bare_from_when_reply_criterion_valid(config):
    config.identity.agent_email = "agent@example.org"
    path = config.db_file()
    db = Database(path)
    try:
        task_id = _running_task(db)
        marker = db.post_message("browser", "email", "marker", task_id)
        wait_id = db.create_email_wait(
            task_id,
            "browser",
            from_address="Person",
            in_reply_to="outgoing@example.org",
            timeout_s=0,
            marker_message_id=marker,
        )
        db._conn.execute("DELETE FROM kv WHERE key = 'email_wait_legacy_v1'")
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        wait = dict(
            db._conn.execute(
                "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
            ).fetchone()
        )
        assert wait["status"] == "pending"
        assert wait["from_address"] is None
        assert "email_wait_legacy_v1" in (wait["note"] or "")
        assert db.get_kv("email_wait_legacy_v1")
        assert matches(wait, _message(), config) is True
        note = wait["note"]
        messages = db.list_messages()
    finally:
        db.close()

    # Re-opening is idempotent: no second normalization or extra message.
    db = Database(path)
    try:
        wait_again = dict(
            db._conn.execute(
                "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
            ).fetchone()
        )
        assert wait_again["status"] == "pending"
        assert wait_again["from_address"] is None
        assert wait_again["note"] == note
        assert len(db.list_messages()) == len(messages)
    finally:
        db.close()


def test_startup_migration_clears_malformed_from_with_valid_reply(config):
    config.identity.agent_email = "agent@example.org"
    path = config.db_file()
    db = Database(path)
    try:
        task_id = _running_task(db)
        marker = db.post_message("browser", "email", "marker", task_id)
        wait_id = db.create_email_wait(
            task_id,
            "browser",
            from_address="person@",
            in_reply_to="outgoing@example.org",
            timeout_s=0,
            marker_message_id=marker,
        )
        db._conn.execute("DELETE FROM kv WHERE key = 'email_wait_legacy_v1'")
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        wait = dict(
            db._conn.execute(
                "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
            ).fetchone()
        )
        assert wait["status"] == "pending"
        assert wait["from_address"] is None
        assert "email_wait_legacy_v1" in (wait["note"] or "")
    finally:
        db.close()


def test_startup_migration_cancels_malformed_from_with_unusable_send(config):
    path = config.db_file()
    db = Database(path)
    try:
        task_id = _running_task(db)
        marker = db.post_message("browser", "email", "marker", task_id)
        wait_id = db.create_email_wait(
            task_id,
            "browser",
            from_address="person@",
            send_id=9999,
            timeout_s=0,
            marker_message_id=marker,
        )
        db._conn.execute("DELETE FROM kv WHERE key = 'email_wait_legacy_v1'")
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        wait = dict(
            db._conn.execute(
                "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
            ).fetchone()
        )
        assert wait["status"] == "cancelled"
        assert wait["closed_by"] == "mailwatch"
        wake = db.pending_task_messages(task_id, "browser")
        assert len(wake) == 1
        assert f"[EMAIL WAIT #{wait_id} CLOSED]" in wake[0]["body"]
    finally:
        db.close()


def test_startup_migration_cancels_legacy_wait_without_other_criterion_and_wakes(config):
    path = config.db_file()
    db = Database(path)
    try:
        task_id = _running_task(db)
        marker = db.post_message("browser", "email", "marker", task_id)
        wait_id = db.create_email_wait(
            task_id,
            "browser",
            from_address="Person",
            subject_contains="permission",
            timeout_s=0,
            marker_message_id=marker,
        )
        db._conn.execute("DELETE FROM kv WHERE key = 'email_wait_legacy_v1'")
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        wait = dict(
            db._conn.execute(
                "SELECT * FROM email_waits WHERE id = ?", (wait_id,)
            ).fetchone()
        )
        assert wait["status"] == "cancelled"
        assert wait["closed_by"] == "mailwatch"
        assert wait["closed_at"] is not None
        assert "email_wait_legacy_v1" in (wait["close_reason"] or "")
        assert "Person" in (wait["note"] or "")
        assert db.task_waiting_on_email(task_id) is False
        marker_row = db._conn.execute(
            "SELECT status FROM messages WHERE id = ?", (marker,)
        ).fetchone()
        assert marker_row["status"] == "handled"
        wake = db.pending_task_messages(task_id, "browser")
        assert len(wake) == 1
        assert wake[0]["sender"] == "system"
        assert f"[EMAIL WAIT #{wait_id} CLOSED]" in wake[0]["body"]
        assert "migration" in wake[0]["body"]
        assert db.next_task()["id"] == task_id
    finally:
        db.close()

    # Re-opening is idempotent: no duplicate wake message, marker stays.
    db = Database(path)
    try:
        wake = db.pending_task_messages(task_id, "browser")
        assert len(wake) == 1
        assert db.get_kv("email_wait_legacy_v1")
    finally:
        db.close()
