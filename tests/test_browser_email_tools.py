"""Browser e-mail tools: draft -> operator approval -> attested send."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("stirrup")
pytest.importorskip("openai")

from mnemosyne import email_store  # noqa: E402
from mnemosyne.agents.browser_agent import (  # noqa: E402
    BeginEmailSendParams,
    BrowserAgentToolProvider,
    DraftEmailParams,
    MarkEmailSendFailedParams,
    RecordEmailSentParams,
    RequestEmailApprovalParams,
)
from mnemosyne.agents.mailbox import Mailbox  # noqa: E402
from mnemosyne.db import Database  # noqa: E402
from mnemosyne.observatory import events  # noqa: E402
from mnemosyne.operator import telegram  # noqa: E402
from mnemosyne.operator.models import (  # noqa: E402
    EMAIL_APPROVAL_APPROVE_LABEL,
    EMAIL_APPROVAL_REJECT_LABEL,
)


def _ready(config, monkeypatch, *, ready: bool = True, user: str = "agent@example.org"):
    config.identity.agent_email = " Agent@Example.Org "
    if ready:
        config.email.enabled = True
        config.email.imap_host = "imap.example.org"
        monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", user)
        monkeypatch.setenv("MNEMOSYNE_EMAIL_PASSWORD", "app-password")
    else:
        config.email.enabled = False
    return config


def _setup(config, monkeypatch, *, ready: bool = True, user: str = "agent@example.org"):
    _ready(config, monkeypatch, ready=ready, user=user)
    db = Database(config.db_file())
    task_id = db.enqueue_task("browser", "mission e-mail")
    db.set_task_status(task_id, "running", agent="browser")
    provider = BrowserAgentToolProvider(config, Mailbox(db), task_id=task_id)
    tools = {tool.name: tool for tool in provider._tools()}
    return db, task_id, provider, tools


def _run(tool, params):
    return asyncio.run(tool.executor(params))


def _draft(tools, db, task_id, **overrides):
    params = {
        "to": ["Person@Example.org"],
        "cc": ["Cc@Example.org"],
        "subject": "Demande d'autorisation",
        "body": "Bonjour,\n\nPuis-je utiliser vos images ?\n\nCordialement,",
    }
    params.update(overrides)
    result = _run(tools["draft_email"], DraftEmailParams(**params))
    assert result.success is True, result.content
    send = email_store.active_send(db, task_id)
    assert send is not None
    return send, result


def _register_approval(provider, db, task_id, send_id: int) -> tuple[dict, object]:
    token = events.use_context(db, events.task_session_id(task_id), "browser")
    try:
        result = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send_id),
        )
    finally:
        events.reset_context(token)
    assert result.success is True, result.content
    asks = db.pending_asks_for(task_id)
    assert len(asks) == 1
    return asks[0], result


def _approve(db: Database, task_id: int, provider, send: dict) -> dict:
    ask, _ = _register_approval(provider, db, task_id, send["id"])
    answer = telegram.deliver_operator_answer(
        db, ask["id"], EMAIL_APPROVAL_APPROVE_LABEL
    )
    assert answer is not None
    approved = email_store.get_send(db, send["id"])
    assert approved["status"] == "approved"
    return approved


def test_draft_email_creates_canonical_draft_and_refuses_second_active(
    config, monkeypatch
):
    db, task_id, _provider, tools = _setup(config, monkeypatch)
    try:
        send, result = _draft(
            tools,
            db,
            task_id,
            to=[" Person@Example.org ", "Second@Example.org"],
            cc=["CC@Example.org"],
            subject="Demande",
            body="Bonjour\r\n\r\nLigne 1\r\nLigne 2",
        )
        assert send["status"] == "draft"
        assert send["account"] == "agent@example.org"
        assert json.loads(send["to_addresses"]) == [
            "person@example.org",
            "second@example.org",
        ]
        assert json.loads(send["cc_addresses"]) == ["cc@example.org"]
        assert send["body"] == "Bonjour\n\nLigne 1\nLigne 2"
        expected_hash = email_store.canonical_message_hash(
            ["person@example.org", "second@example.org"],
            ["cc@example.org"],
            "Demande",
            "Bonjour\n\nLigne 1\nLigne 2",
        )
        assert send["message_hash"] == expected_hash
        assert f"#{send['id']}" in result.content
        assert send["message_hash"] in result.content
        assert "aucun envoi" in result.content.lower()

        second = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["other@example.org"],
                cc=[],
                subject="Autre",
                body="Autre corps",
            ),
        )
        assert second.success is False
        assert f"#{send['id']}" in second.content
        remaining = email_store.active_send(db, task_id)
        assert remaining["id"] == send["id"]
        assert remaining["status"] == "draft"
    finally:
        db.close()


def test_draft_email_requires_identity_account(config, monkeypatch):
    db, task_id, _provider, tools = _setup(config, monkeypatch)
    try:
        config.identity.agent_email = None
        result = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["person@example.org"],
                cc=[],
                subject="Objet",
                body="Corps",
            ),
        )
        assert result.success is False
        assert "identity.agent_email" in result.content
        assert email_store.active_send(db, task_id) is None
    finally:
        db.close()


def test_draft_email_edit_on_pending_approval_closes_question_and_resets_draft(
    config, monkeypatch
):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        ask, _ = _register_approval(provider, db, task_id, send["id"])
        assert email_store.get_send(db, send["id"])["status"] == "pending_approval"

        edit = _run(
            tools["draft_email"],
            DraftEmailParams(
                send_id=send["id"],
                to=["person@example.org"],
                cc=[],
                subject="Demande corrigée",
                body="Nouveau corps complet",
            ),
        )
        assert edit.success is True, edit.content
        edited = email_store.get_send(db, send["id"])
        assert edited["status"] == "draft"
        assert edited["message_hash"] != send["message_hash"]
        closed = db.get_ask(ask["id"])
        assert closed["status"] == "cancelled"
        assert closed["close_reason"] == "draft_modified"
        marker = db._conn.execute(
            "SELECT status FROM messages WHERE id = ?", (ask["message_id"],)
        ).fetchone()
        assert marker["status"] == "handled"
        assert db.pending_asks_for(task_id) == []

        late = telegram.deliver_operator_answer(
            db, ask["id"], EMAIL_APPROVAL_APPROVE_LABEL
        )
        assert late is None
        assert email_store.get_send(db, send["id"])["status"] == "draft"
        assert db.pending_task_messages(task_id, "browser") == []
    finally:
        db.close()


def test_request_email_approval_registers_structured_question_and_parks_task(
    config, monkeypatch
):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        finish_tool = provider.request_email_approval_tool()
        assert finish_tool.name == "request_email_approval"
        assert finish_tool.parameters is RequestEmailApprovalParams
        ask, result = _register_approval(provider, db, task_id, send["id"])

        pending = email_store.get_send(db, send["id"])
        assert pending["status"] == "pending_approval"
        assert ask["kind"] == "email_approval"
        assert ask["ref_type"] == "email_send"
        assert ask["ref_id"] == str(send["id"])
        assert ask["expected_hash"] == send["message_hash"]
        options = json.loads(ask["options"])
        assert [option["label"] for option in options] == [
            EMAIL_APPROVAL_APPROVE_LABEL,
            EMAIL_APPROVAL_REJECT_LABEL,
        ]
        question = ask["question"]
        assert "person@example.org" in question
        assert "cc@example.org" in question
        assert "Demande d'autorisation" in question
        assert send["body"] in question
        assert str(send["id"]) in question
        marker = db._conn.execute(
            "SELECT status FROM messages WHERE id = ?", (ask["message_id"],)
        ).fetchone()
        assert marker["status"] == "pending"
        assert len(db.pending_task_messages(task_id, "operator")) == 1
        assert "approbation" in result.content.lower()
        assert "pause" in result.content.lower()

        rows = db._conn.execute("SELECT payload FROM events").fetchall()
        payloads = " ".join(row["payload"] or "" for row in rows)
        assert "Puis-je utiliser" not in payloads
        assert "person@example.org" not in payloads
    finally:
        db.close()


def test_request_email_approval_refuses_unready_watcher_or_identity(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        config.email.enabled = False
        result = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert result.success is False
        assert "veille" in result.content.lower() or "imap" in result.content.lower()
        assert email_store.get_send(db, send["id"])["status"] == "draft"
        assert db.pending_asks_for(task_id) == []
        assert db.pending_task_messages(task_id, "operator") == []

        config.email.enabled = True
        monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", "other@example.org")
        mismatch = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert mismatch.success is False
        assert email_store.get_send(db, send["id"])["status"] == "draft"
        assert db.pending_asks_for(task_id) == []

        monkeypatch.setenv("MNEMOSYNE_EMAIL_USER", "agent@example.org")
        config.identity.agent_email = None
        no_identity = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert no_identity.success is False
        assert email_store.get_send(db, send["id"])["status"] == "draft"
    finally:
        db.close()


def test_request_email_approval_refuses_non_draft_or_foreign_send(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        email_store.set_pending_approval(db, send["id"])
        not_draft = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert not_draft.success is False
        assert email_store.get_send(db, send["id"])["status"] == "pending_approval"
        assert db.pending_asks_for(task_id) == []

        other_task = db.enqueue_task("browser", "autre mission")
        db.set_task_status(other_task, "running", agent="browser")
        other = email_store.create_draft(
            db,
            task_id=other_task,
            agent="browser",
            account="agent@example.org",
            to=["person@example.org"],
            cc=[],
            subject="Autre tâche",
            body="Corps",
        )
        foreign = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=other["id"]),
        )
        assert foreign.success is False
        assert email_store.get_send(db, other["id"])["status"] == "draft"
        assert db.pending_asks_for(other_task) == []
    finally:
        db.close()


def test_request_email_approval_failure_leaves_draft_unchanged(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        monkeypatch.setattr(
            db,
            "create_ask",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        result = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert result.success is False
        assert "boom" in result.content
        assert email_store.get_send(db, send["id"])["status"] == "draft"
        assert db.pending_asks_for(task_id) == []
        assert db.pending_task_messages(task_id, "operator") == []
    finally:
        db.close()


def test_operator_approval_and_rejection_transitions(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        ask, _ = _register_approval(provider, db, task_id, send["id"])
        answer = telegram.deliver_operator_answer(
            db, ask["id"], EMAIL_APPROVAL_APPROVE_LABEL
        )
        assert answer is not None
        approved = email_store.get_send(db, send["id"])
        assert approved["status"] == "approved"
        assert approved["approved_hash"] == send["message_hash"]
        assert approved["approval_ask_id"] == ask["id"]

        other_db_task = db.enqueue_task("browser", "refus")
        db.set_task_status(other_db_task, "running", agent="browser")
        other_provider = BrowserAgentToolProvider(
            config, Mailbox(db), task_id=other_db_task
        )
        other_tools = {tool.name: tool for tool in other_provider._tools()}
        other, _ = _draft(other_tools, db, other_db_task)
        other_ask, _ = _register_approval(
            other_provider, db, other_db_task, other["id"]
        )
        rejected_answer = telegram.deliver_operator_answer(
            db, other_ask["id"], EMAIL_APPROVAL_REJECT_LABEL
        )
        assert rejected_answer is not None
        rejected = email_store.get_send(db, other["id"])
        assert rejected["status"] == "rejected"
        assert rejected["approved_hash"] is None
    finally:
        db.close()


def test_modified_draft_or_hash_invalidates_stale_approval_tap(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        ask, _ = _register_approval(provider, db, task_id, send["id"])
        # hash tampered while the ask is still pending -> late approval ignored
        db._conn.execute(
            "UPDATE email_sends SET message_hash = 'different' WHERE id = ?",
            (send["id"],),
        )
        db._conn.commit()
        assert (
            telegram.deliver_operator_answer(
                db, ask["id"], EMAIL_APPROVAL_APPROVE_LABEL
            )
            is None
        )
        assert email_store.get_send(db, send["id"])["status"] == "pending_approval"

        # restore then edit through the tool: stale question closed, late tap ignored
        db._conn.execute(
            "UPDATE email_sends SET message_hash = ? WHERE id = ?",
            (send["message_hash"], send["id"]),
        )
        db._conn.commit()
        edited = _run(
            tools["draft_email"],
            DraftEmailParams(
                send_id=send["id"],
                to=["person@example.org"],
                cc=[],
                subject="Objet modifié",
                body="Corps modifié",
            ),
        )
        assert edited.success is True
        assert (
            telegram.deliver_operator_answer(
                db, ask["id"], EMAIL_APPROVAL_APPROVE_LABEL
            )
            is None
        )
        assert email_store.get_send(db, send["id"])["status"] == "draft"
    finally:
        db.close()


def test_begin_email_send_requires_approval_and_matching_hash(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        before = _run(
            tools["begin_email_send"],
            BeginEmailSendParams(send_id=send["id"]),
        )
        assert before.success is False
        assert email_store.get_send(db, send["id"])["status"] == "draft"

        _approve(db, task_id, provider, send)
        db._conn.execute(
            "UPDATE email_sends SET message_hash = 'other-hash' WHERE id = ?",
            (send["id"],),
        )
        db._conn.commit()
        mismatch = _run(
            tools["begin_email_send"],
            BeginEmailSendParams(send_id=send["id"]),
        )
        assert mismatch.success is False
        assert email_store.get_send(db, send["id"])["status"] == "approved"

        db._conn.execute(
            "UPDATE email_sends SET message_hash = ? WHERE id = ?",
            (send["message_hash"], send["id"]),
        )
        db._conn.commit()
        started = _run(
            tools["begin_email_send"],
            BeginEmailSendParams(send_id=send["id"]),
        )
        assert started.success is True, started.content
        sending = email_store.get_send(db, send["id"])
        assert sending["status"] == "sending"
        assert sending["send_started_at"] is not None
        assert str(send["id"]) in started.content
    finally:
        db.close()


def test_email_send_tools_enforce_task_ownership(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        other_task = db.enqueue_task("browser", "autre")
        db.set_task_status(other_task, "running", agent="browser")
        other = email_store.create_draft(
            db,
            task_id=other_task,
            agent="browser",
            account="agent@example.org",
            to=["person@example.org"],
            cc=[],
            subject="Autre",
            body="Corps",
        )
        begin = _run(
            tools["begin_email_send"],
            BeginEmailSendParams(send_id=other["id"]),
        )
        record = _run(
            tools["record_email_sent"],
            RecordEmailSentParams(send_id=other["id"]),
        )
        failed = _run(
            tools["mark_email_send_failed"],
            MarkEmailSendFailedParams(send_id=other["id"], reason="erreur"),
        )
        edit = _run(
            tools["draft_email"],
            DraftEmailParams(
                send_id=other["id"],
                to=["person@example.org"],
                cc=[],
                subject="Modifié",
                body="Corps",
            ),
        )
        for result in (begin, record, failed, edit):
            assert result.success is False
            assert str(other["id"]) in result.content
        assert email_store.get_send(db, other["id"])["status"] == "draft"
    finally:
        db.close()


def test_record_email_sent_requires_sending_and_records_message_id(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        too_early = _run(
            tools["record_email_sent"],
            RecordEmailSentParams(send_id=send["id"], message_id="<early@example.org>"),
        )
        assert too_early.success is False
        assert email_store.get_send(db, send["id"])["status"] == "draft"

        _approve(db, task_id, provider, send)
        assert (
            _run(
                tools["record_email_sent"],
                RecordEmailSentParams(send_id=send["id"]),
            ).success
            is False
        )
        assert (
            _run(
                tools["begin_email_send"],
                BeginEmailSendParams(send_id=send["id"]),
            ).success
            is True
        )
        sent_result = _run(
            tools["record_email_sent"],
            RecordEmailSentParams(
                send_id=send["id"], message_id="<sent@example.org>"
            ),
        )
        assert sent_result.success is True, sent_result.content
        sent = email_store.get_send(db, send["id"])
        assert sent["status"] == "sent"
        assert sent["message_id"] == "<sent@example.org>"
        assert sent["sent_at"] is not None
        assert str(send["id"]) in sent_result.content

        again = _run(
            tools["record_email_sent"],
            RecordEmailSentParams(send_id=send["id"]),
        )
        assert again.success is False
    finally:
        db.close()


def test_mark_email_send_failed_requires_sending_and_allows_new_draft(
    config, monkeypatch
):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        early = _run(
            tools["mark_email_send_failed"],
            MarkEmailSendFailedParams(send_id=send["id"], reason="pas envoyé"),
        )
        assert early.success is False
        assert email_store.get_send(db, send["id"])["status"] == "draft"

        _approve(db, task_id, provider, send)
        assert (
            _run(
                tools["begin_email_send"],
                BeginEmailSendParams(send_id=send["id"]),
            ).success
            is True
        )
        failed = _run(
            tools["mark_email_send_failed"],
            MarkEmailSendFailedParams(
                send_id=send["id"], reason="absent des Envoyés Gmail"
            ),
        )
        assert failed.success is True, failed.content
        row = email_store.get_send(db, send["id"])
        assert row["status"] == "failed"
        assert row["failure_reason"] == "absent des Envoyés Gmail"

        fresh, _ = _draft(
            tools,
            db,
            task_id,
            to=["other@example.org"],
            subject="Nouvelle tentative",
            body="Nouveau corps",
        )
        assert fresh["id"] != send["id"]
        assert fresh["status"] == "draft"
    finally:
        db.close()


def test_crash_while_sending_refuses_blind_restart_tools(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        _approve(db, task_id, provider, send)
        assert (
            _run(
                tools["begin_email_send"],
                BeginEmailSendParams(send_id=send["id"]),
            ).success
            is True
        )
        assert email_store.get_send(db, send["id"])["status"] == "sending"

        new_draft = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["other@example.org"],
                cc=[],
                subject="Renvoi aveugle",
                body="Corps",
            ),
        )
        assert new_draft.success is False
        assert "Gmail" in new_draft.content
        assert "record_email_sent" in new_draft.content

        edit = _run(
            tools["draft_email"],
            DraftEmailParams(
                send_id=send["id"],
                to=["person@example.org"],
                cc=[],
                subject="Modifié",
                body="Corps modifié",
            ),
        )
        assert edit.success is False
        assert "Gmail" in edit.content or "envoyé" in edit.content.lower()

        approval = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert approval.success is False
        assert "sending" in approval.content or "cours" in approval.content.lower()

        begin = _run(
            tools["begin_email_send"],
            BeginEmailSendParams(send_id=send["id"]),
        )
        assert begin.success is False
        assert "Gmail" in begin.content

        assert email_store.get_send(db, send["id"])["status"] == "sending"
        assert email_store.active_send(db, task_id)["id"] == send["id"]

        # only attestation of the in-flight send is accepted
        recorded = _run(
            tools["record_email_sent"],
            RecordEmailSentParams(send_id=send["id"]),
        )
        assert recorded.success is True
        assert email_store.get_send(db, send["id"])["status"] == "sent"
    finally:
        db.close()


def test_active_send_refusals_and_begin_hints_are_status_specific(config, monkeypatch):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        second = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["other@example.org"],
                cc=[],
                subject="Autre",
                body="Corps",
            ),
        )
        assert second.success is False
        assert "draft_email" in second.content
        assert "request_email_approval" in second.content

        early_begin = _run(
            tools["begin_email_send"], BeginEmailSendParams(send_id=send["id"])
        )
        assert early_begin.success is False
        assert "request_email_approval" in early_begin.content

        email_store.set_pending_approval(db, send["id"])
        pending_begin = _run(
            tools["begin_email_send"], BeginEmailSendParams(send_id=send["id"])
        )
        assert pending_begin.success is False
        assert "opérateur" in pending_begin.content
        assert "attends" in pending_begin.content.lower()

        pending_draft = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["other@example.org"],
                cc=[],
                subject="Autre",
                body="Corps",
            ),
        )
        assert pending_draft.success is False
        assert "opérateur" in pending_draft.content

        rejected_begin = None
        assert email_store.apply_approval(
            db,
            send["id"],
            ask_id="ask-reject",
            expected_hash=send["message_hash"],
            decision=EMAIL_APPROVAL_REJECT_LABEL,
        )
        rejected_begin = _run(
            tools["begin_email_send"], BeginEmailSendParams(send_id=send["id"])
        )
        assert rejected_begin.success is False
        assert "draft_email" in rejected_begin.content
        assert "request_email_approval" in rejected_begin.content
    finally:
        db.close()

    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        _approve(db, task_id, provider, send)
        approved_draft = _run(
            tools["draft_email"],
            DraftEmailParams(
                to=["other@example.org"],
                cc=[],
                subject="Autre",
                body="Corps",
            ),
        )
        assert approved_draft.success is False
        assert "begin_email_send" in approved_draft.content
        assert "draft_email(send_id" not in approved_draft.content
    finally:
        db.close()


def test_request_email_approval_rechecks_send_account_against_identity(
    config, monkeypatch
):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        send, _ = _draft(tools, db, task_id)
        db._conn.execute(
            "UPDATE email_sends SET account = 'other@example.org' WHERE id = ?",
            (send["id"],),
        )
        db._conn.commit()
        result = _run(
            provider.request_email_approval_tool(),
            RequestEmailApprovalParams(send_id=send["id"]),
        )
        assert result.success is False
        assert "compte" in result.content.lower()
        assert email_store.get_send(db, send["id"])["status"] == "draft"
        assert db.pending_asks_for(task_id) == []
    finally:
        db.close()


@pytest.mark.parametrize("reason", ["", "   "])
def test_mark_email_send_failed_params_requires_non_blank_reason(reason):
    with pytest.raises(ValueError):
        MarkEmailSendFailedParams(send_id=1, reason=reason)


def test_edit_rejected_draft_while_another_active_send_refuses_cleanly(
    config, monkeypatch
):
    db, task_id, provider, tools = _setup(config, monkeypatch)
    try:
        rejected, _ = _draft(tools, db, task_id)
        email_store.set_pending_approval(db, rejected["id"])
        assert email_store.apply_approval(
            db,
            rejected["id"],
            ask_id="ask-reject",
            expected_hash=rejected["message_hash"],
            decision=EMAIL_APPROVAL_REJECT_LABEL,
        )
        active, _ = _draft(tools, db, task_id, subject="Nouveau brouillon")
        result = _run(
            tools["draft_email"],
            DraftEmailParams(
                send_id=rejected["id"],
                to=["other@example.org"],
                cc=[],
                subject="Tentative",
                body="Corps",
            ),
        )
        assert result.success is False
        assert "UNIQUE constraint" not in result.content
        assert str(active["id"]) in result.content
        assert email_store.get_send(db, rejected["id"])["status"] == "rejected"
    finally:
        db.close()
