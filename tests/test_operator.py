"""Operator channel: a question parks a task, an answer wakes it back.

The question lives in the task's mailbox (agent → operator), never in the
queue; the answer (operator → agent) resumes the task at the next tick, before
newer pending tasks.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import pytest

from mnemosyne.agents import supervisor
from mnemosyne.agents.mailbox import OPERATOR, Mailbox
from mnemosyne.db import Database
from mnemosyne.operator import telegram


def test_mailbox_allows_operator_both_ways(config):
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    mailbox = Mailbox(db)
    question_id = mailbox.post("coder", OPERATOR, "question ?", 1)
    answer_id = mailbox.post(OPERATOR, "coder", "réponse", 1)
    assert answer_id > question_id
    db.close()


def test_callback_answer_delivers_and_marks(config):
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    mailbox = Mailbox(db)
    question_id = mailbox.post("coder", OPERATOR, "question ?", 1)
    db.create_ask(
        "a1", 1, "coder", "question ?",
        [{"label": "Oui"}, {"label": "Non"}], message_id=question_id,
    )

    update = {"callback_query": {"id": "cb1", "data": "q:a1:0", "message": {"chat": {"id": 42}}}}
    order = telegram.handle_update(db, "coder", update)

    assert order["kind"] == "answered" and order["answer"] == "Oui"
    assert db.get_ask("a1")["status"] == "answered"
    pending = db.pending_task_messages(1, "coder")
    assert len(pending) == 1 and pending[0]["sender"] == OPERATOR
    assert pending[0]["body"] == "Oui"
    db.close()


def test_free_text_reply_routes_custom_answer(config):
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    db.create_ask("a2", 1, "coder", "question ?", [{"label": "Oui"}])
    db.set_ask_telegram("a2", "42", 100)

    update = {
        "message": {
            "text": "plutôt non finalement",
            "chat": {"id": 42},
            "reply_to_message": {"message_id": 100},
        }
    }
    order = telegram.handle_update(db, "coder", update)

    assert order["kind"] == "answered"
    assert order["answer"] == "plutôt non finalement"
    assert db.get_ask("a2")["status"] == "answered"
    db.close()


def test_random_message_without_reply_is_ignored(config):
    """A plain message is NOT an answer: it must not enter any task context."""
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    db.create_ask("a3", 1, "coder", "question ?", [{"label": "Oui"}])
    db.set_ask_telegram("a3", "42", 100)

    update = {
        "message": {
            "text": "bonjour, je passais par là",
            "chat": {"id": 42},
        }
    }
    order = telegram.handle_update(db, "coder", update)

    assert order is None
    assert db.get_ask("a3")["status"] == "pending"
    assert db.pending_task_messages(1, OPERATOR) == []
    assert db.pending_task_messages(1, "coder") == []
    db.close()


def test_reply_to_a_non_question_message_is_ignored(config):
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    db.create_ask("a4", 1, "coder", "question ?", [{"label": "Oui"}])
    db.set_ask_telegram("a4", "42", 100)

    update = {
        "message": {
            "text": "réponse à un vieux message",
            "chat": {"id": 42},
            "reply_to_message": {"message_id": 999},
        }
    }
    assert telegram.handle_update(db, "coder", update) is None
    assert db.get_ask("a4")["status"] == "pending"
    db.close()


def test_reply_to_an_answered_question_is_ignored(config):
    db = Database(config.db_file())
    db.enqueue_task("coder", "mission")
    db.create_ask("a5", 1, "coder", "question ?", [{"label": "Oui"}])
    db.set_ask_telegram("a5", "42", 100)
    db.answer_ask("a5", "Oui")

    update = {
        "message": {
            "text": "trop tard",
            "chat": {"id": 42},
            "reply_to_message": {"message_id": 100},
        }
    }
    assert telegram.handle_update(db, "coder", update) is None
    assert db.get_ask("a5")["status"] == "answered"
    db.close()


def test_unknown_callback_is_stale(config):
    db = Database(config.db_file())
    update = {"callback_query": {"id": "cb", "data": "q:nope:0", "message": {"chat": {"id": 1}}}}
    order = telegram.handle_update(db, "coder", update)
    assert order["kind"] == "stale"
    db.close()


def test_question_payload_has_buttons(config):
    db = Database(config.db_file())
    db.create_ask(
        "a1", 1, "coder", "On active la source ?",
        [{"label": "Oui", "description": "CC0"}, {"label": "Non"}],
    )
    payload = telegram.build_question_payload(db.get_ask("a1"), "42")
    rows = payload["reply_markup"]["inline_keyboard"]
    assert rows[0][0]["callback_data"] == "q:a1:0"
    assert rows[-1][0]["callback_data"] == "q:a1:custom"
    assert "On active la source ?" in payload["text"]
    db.close()


@dataclass
class _Outcome:
    finish: str
    branch: str | None = None


def test_parked_task_does_not_block_the_queue(config, monkeypatch):
    """A task waiting on the operator is skipped: the next task runs."""
    ran: list[int] = []

    async def fake_coder(cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None):
        ran.append(task_id)
        return _Outcome(finish="ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)

    db = Database(config.db_file())
    db.enqueue_task("coder", "tâche 1")
    db.enqueue_task("coder", "tâche 2")
    db.set_task_status(1, "running")
    Mailbox(db).post("coder", OPERATOR, "question ?", 1)  # task 1 parks
    db.close()

    from mnemosyne.agents.supervisor import drain_queue

    asyncio.run(drain_queue(config))

    db = Database(config.db_file())
    assert db.get_task(1)["status"] == "running"  # still parked
    assert db.get_task(2)["status"] == "done"
    assert ran == [2]
    db.close()


def test_answer_wakes_the_parked_task_before_pending(config, monkeypatch):
    """The answered task resumes before newer pending tasks."""
    ran: list[int] = []

    async def fake_coder(cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None):
        ran.append(task_id)
        return _Outcome(finish="ok")

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)

    db = Database(config.db_file())
    db.enqueue_task("coder", "tâche 1")
    db.set_task_status(1, "running")
    mailbox = Mailbox(db)
    question_id = mailbox.post("coder", OPERATOR, "question ?", 1)
    db.create_ask("a9", 1, "coder", "question ?", [{"label": "Oui"}], message_id=question_id)
    db.enqueue_task("coder", "tâche 3")
    # the operator taps the answer button (routes + marks the question handled)
    telegram.handle_update(
        db,
        "coder",
        {"callback_query": {"id": "cb", "data": "q:a9:0", "message": {"chat": {"id": 1}}}},
    )
    db.close()

    from mnemosyne.agents.supervisor import drain_queue

    asyncio.run(drain_queue(config))

    assert ran[0] == 1
    db = Database(config.db_file())
    assert db.get_task(1)["status"] == "done"
    db.close()


def test_resolver_question_is_stored_for_resolver_mailbox(config):
    db = Database(config.db_file())
    db.enqueue_task("resolver", "illustrate a sentence")
    try:
        response = asyncio.run(
            telegram.ask_operator(
                config,
                db,
                None,
                agent="resolver",
                task_id=1,
                question="Valide ce candidat ?",
                options=[{"label": "Valide"}, {"label": "Refuse"}],
                wait=False,
            )
        )
        ask_id = response["ask_id"]
        assert response["status"] == "pending"
        assert db.get_ask(ask_id)["agent"] == "resolver"
        asked = db.pending_task_messages(1, "operator")
        assert len(asked) == 1
        assert asked[0]["sender"] == "resolver"
        assert "Valide ce candidat" in asked[0]["body"]
    finally:
        db.close()


def test_questions_are_delivered_one_at_a_time_per_agent(config):
    """One bot per agent: a coder question must not block a browser question.

    Within the same agent type, only one question is on screen at a time.
    """
    db = Database(config.db_file())
    try:
        db.enqueue_task("coder", "mission 1")
        db.enqueue_task("coder", "mission 2")
        db.enqueue_task("browser", "mission 3")
        db.create_ask("c1", 1, "coder", "coder q1", [{"label": "Oui"}])
        db.create_ask("c2", 2, "coder", "coder q2", [{"label": "Oui"}])
        db.create_ask("b1", 3, "browser", "browser q1", [{"label": "Oui"}])

        assert telegram.next_ask_to_send(db)["id"] == "c1"
        db.set_ask_telegram("c1", "42", 100)
        assert telegram.next_ask_to_send(db)["id"] == "b1"

        db.set_ask_telegram("b1", "43", 101)
        assert telegram.next_ask_to_send(db) is None, "one question per agent"

        db.answer_ask("c1", "Oui")
        assert telegram.next_ask_to_send(db)["id"] == "c2"
    finally:
        db.close()


def test_long_question_is_split_into_telegram_messages(config, monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def fake_api(token, method, payload, **kwargs):
        calls.append((method, payload))
        return {"result": {"message_id": 100 + len(calls)}}

    monkeypatch.setattr(telegram, "_api_post", fake_api)
    monkeypatch.setattr(telegram, "resolve_bot", lambda *args, **kwargs: ("token", "42"))
    db = Database(config.db_file())
    try:
        db.enqueue_task("browser", "mission")
        db.create_ask(
            "long",
            1,
            "browser",
            "x" * 9000,
            [{"label": "Oui"}, {"label": "Non"}],
        )
        ask = db.get_ask("long")
        sent = asyncio.run(telegram.send_ask(config, "browser", ask, None))
        assert sent is not None
        messages = [payload for method, payload in calls if method == "sendMessage"]
        assert len(messages) >= 3
        assert all(len(payload["text"]) <= telegram._TELEGRAM_TEXT_LIMIT for payload in messages)
        assert all(payload["text"] in telegram.question_text(ask) for payload in messages)
        assert "reply_markup" not in messages[0]
        assert messages[-1]["reply_markup"]["inline_keyboard"]
        assert sent[1] == 100 + len(calls)
    finally:
        db.close()


def test_failed_browser_delivery_does_not_block_resolver(config, monkeypatch):
    sent: list[str] = []

    async def fake_send(cfg, agent, ask, vault_get):
        sent.append(agent)
        if agent == "browser":
            return None
        return "42", 500

    monkeypatch.setattr(telegram, "send_ask", fake_send)
    db = Database(config.db_file())
    try:
        db.enqueue_task("browser", "mission")
        db.enqueue_task("resolver", "mission")
        db.create_ask("b1", 1, "browser", "browser q", [{"label": "Oui"}])
        db.create_ask("r1", 2, "resolver", "resolver q", [{"label": "Oui"}])

        delivered = asyncio.run(telegram.send_due_asks(config, db, None))

        assert sent == ["browser", "resolver"]
        assert [ask["id"] for ask in delivered] == ["r1"]
        assert db.get_ask("r1")["tg_message_id"] == 500
        browser_ask = db.get_ask("b1")
        assert browser_ask["delivery_attempts"] == 1
        assert browser_ask["delivery_next_at"]
    finally:
        db.close()


def test_failed_delivery_backs_off_before_retrying(config):
    db = Database(config.db_file())
    try:
        db.enqueue_task("browser", "mission")
        db.create_ask("b1", 1, "browser", "browser q", [{"label": "Oui"}])
        db.record_ask_delivery_failure(
            "b1", "message is too long", "2999-01-01T00:00:00+00:00"
        )
        assert telegram.next_ask_to_send(db) is None
    finally:
        db.close()


def test_ask_operator_does_not_send_immediately(config, monkeypatch):
    """The synchronous tool waits, but delivery still belongs to the sender."""
    sent: list[str] = []

    async def fake_send(cfg, agent, ask, vault_get):
        sent.append(ask["id"])
        return None

    monkeypatch.setattr(telegram, "send_ask", fake_send)
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")
        response = asyncio.run(
            telegram.ask_operator(
                config,
                db,
                None,
                agent="resolver",
                task_id=1,
                question="Valide ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
                wait=False,
            )
        )
        assert response["status"] == "pending"
        assert sent == []
        assert db.get_ask(response["ask_id"])["tg_message_id"] is None
    finally:
        db.close()


def test_resolver_has_its_own_bot(config):
    assert config.operator.resolver.bot_token_env == "MNEMOSYNE_RESOLVER_BOT_TOKEN"
    assert config.operator.resolver is not config.operator.browser


def test_chat_id_can_come_from_env(config, monkeypatch):
    """The operator chat id can stay out of the tracked config file."""
    monkeypatch.setattr(config.operator.coder, "chat_id", "")
    monkeypatch.setattr(config.operator.coder, "chat_id_env", "MNEMOSYNE_TEST_CODER_CHAT_ID")
    monkeypatch.setenv("MNEMOSYNE_TEST_CODER_CHAT_ID", "42")
    monkeypatch.setenv("MNEMOSYNE_CODER_BOT_TOKEN", "token")
    assert telegram.resolve_bot(config, "coder", None) == ("token", "42")


def test_reply_is_matched_within_the_right_bot(config):
    """Two bots can use the same message id: the reply must not cross them."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("coder", "mission 1")
        db.enqueue_task("browser", "mission 2")
        db.create_ask("a1", 1, "coder", "coder question", [{"label": "Oui"}])
        db.create_ask("a2", 2, "browser", "browser question", [{"label": "Oui"}])
        db.set_ask_telegram("a1", "42", 100)
        db.set_ask_telegram("a2", "42", 100)

        update = {
            "message": {
                "text": "réponse au coder",
                "chat": {"id": 42},
                "reply_to_message": {"message_id": 100},
            }
        }
        order = telegram.handle_update(db, "coder", update)
        assert order["kind"] == "answered"
        assert db.get_ask("a1")["status"] == "answered"
        assert db.get_ask("a2")["status"] == "pending"
    finally:
        db.close()


def test_questions_from_before_the_channel_was_enabled_are_skipped(config):
    """Enabling Telegram must not dump the backlog accumulated while it was off."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("coder", "old mission")
        db.create_ask("old", 1, "coder", "old question", [{"label": "Oui"}])
        db._conn.execute(
            "UPDATE operator_asks SET created_at = '2000-01-01T00:00:00+00:00' WHERE id = 'old'"
        )
        db._conn.commit()
        db.enqueue_task("coder", "new mission")
        db.create_ask("new", 2, "coder", "new question", [{"label": "Oui"}])

        assert telegram.next_ask_to_send(db, since="2020-01-01T00:00:00+00:00")["id"] == "new"
    finally:
        db.close()


def test_expired_callback_query_is_recognised():
    assert telegram._is_stale_query(
        "Bad Request: Query is too old and response timeout expired or query id is invalid"
    )
    assert not telegram._is_stale_query("Bad Request: message is not modified")


@pytest.mark.asyncio
async def test_render_edits_the_card_even_when_the_callback_ack_is_stale(monkeypatch):
    """A tap on an old card must still update the card, not just log a toast error."""
    calls: list[tuple[str, dict]] = []

    async def fake_ack(*args, **kwargs):
        return False

    async def fake_post(token, method, payload, **kwargs):
        calls.append((method, payload))
        return {"ok": True}

    monkeypatch.setattr(telegram, "_answer_callback", fake_ack)
    monkeypatch.setattr(telegram, "_api_post", fake_post)
    ask = {
        "agent": "resolver",
        "task_id": 173,
        "question": "Question ?",
        "options": json.dumps([{"label": "A"}, {"label": "B"}]),
        "tg_message_id": 3,
    }

    await telegram._render(
        "token", "42", {"kind": "answered", "ask": ask, "answer": "A", "callback_id": "cb"}
    )

    assert [method for method, _ in calls] == ["editMessageText"]
    assert "✅ A" in calls[0][1]["text"]


@pytest.mark.asyncio
async def test_edit_message_retries_a_transient_failure(monkeypatch):
    calls: list[str] = []

    async def fake_post(token, method, payload, **kwargs):
        calls.append(method)
        return None if len(calls) == 1 else {"ok": True}

    monkeypatch.setattr(telegram, "_api_post", fake_post)

    assert await telegram._edit_message("token", "42", 3, "text") is True
    assert calls == ["editMessageText", "editMessageText"]


@pytest.mark.asyncio
async def test_render_posts_a_note_when_the_card_cannot_be_edited(monkeypatch):
    """If the card is gone, the operator still gets a confirmation in the chat."""
    calls: list[tuple[str, dict]] = []

    async def fake_ack(*args, **kwargs):
        return False

    async def fake_edit(*args, **kwargs):
        return False

    async def fake_post(token, method, payload, **kwargs):
        calls.append((method, payload))
        return {"ok": True}

    monkeypatch.setattr(telegram, "_answer_callback", fake_ack)
    monkeypatch.setattr(telegram, "_edit_message", fake_edit)
    monkeypatch.setattr(telegram, "_api_post", fake_post)
    ask = {
        "agent": "resolver",
        "task_id": 173,
        "question": "Question ?",
        "options": json.dumps([{"label": "A"}]),
        "tg_message_id": 3,
    }

    await telegram._render(
        "token", "42", {"kind": "answered", "ask": ask, "answer": "A", "callback_id": "cb"}
    )

    assert [method for method, _ in calls] == ["sendMessage"]
    assert calls[0][1]["text"] == "✅ Réponse enregistrée : A"


@pytest.mark.asyncio
async def test_route_update_wakes_the_task_before_editing_the_card(config, monkeypatch):
    """The agent must resume from the answer, not wait for a slow Telegram edit."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("coder", "mission")
        db.create_ask("a1", 1, "coder", "Question ?", [{"label": "Oui"}])
        db.set_ask_telegram("a1", "42", 100)
        update = {
            "callback_query": {
                "id": "cb1",
                "data": "q:a1:0",
                "message": {"chat": {"id": 42}, "message_id": 100},
            }
        }
        calls: list[str] = []

        async def fake_render(*args, **kwargs):
            calls.append("render")

        def wake(order):
            calls.append("wake")

        monkeypatch.setattr(telegram, "_render", fake_render)
        handled = await telegram._route_update(
            db, "coder", "token", "42", update, wake=wake
        )
        assert handled is True
        assert calls == ["wake", "render"]
        assert db.get_ask("a1")["status"] == "answered"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_only_one_open_question_per_agent(config):
    """A second resolver task waits instead of stacking a second question."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission 1")
        db.enqueue_task("resolver", "mission 2")
        first = asyncio.create_task(
            telegram.ask_operator(
                config,
                db,
                None,
                agent="resolver",
                task_id=1,
                question="Première ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        )
        ask1 = None
        for _ in range(100):
            pending = db.list_asks("pending")
            if pending:
                ask1 = pending[0]
                break
            await asyncio.sleep(0.01)
        assert ask1 is not None and ask1["task_id"] == 1

        second = asyncio.create_task(
            telegram.ask_operator(
                config,
                db,
                None,
                agent="resolver",
                task_id=2,
                question="Seconde ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        )
        await asyncio.sleep(0.2)
        assert [ask["task_id"] for ask in db.list_asks("pending")] == [1]
        assert db.pending_task_messages(2, "operator") == []

        Mailbox(db).post(OPERATOR, "resolver", "Oui", 1)
        db.answer_ask(ask1["id"], "Oui")
        assert (await first)["answer"] == "Oui"

        ask2 = None
        for _ in range(100):
            pending = db.list_asks("pending")
            if pending:
                ask2 = pending[0]
                break
            await asyncio.sleep(0.01)
        assert ask2 is not None and ask2["task_id"] == 2

        Mailbox(db).post(OPERATOR, "resolver", "Non", 2)
        db.answer_ask(ask2["id"], "Non")
        assert (await second)["answer"] == "Non"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ask_operator_returns_the_answer_in_the_same_turn(config):
    """The agent waits inside the tool; it does not park and resume a tick later."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")
        caller = asyncio.create_task(
            telegram.ask_operator(
                config,
                db,
                None,
                agent="resolver",
                task_id=1,
                question="Valide ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        )
        ask = None
        for _ in range(100):
            pending = db.list_asks("pending")
            if pending:
                ask = pending[0]
                break
            await asyncio.sleep(0.01)
        assert ask is not None
        Mailbox(db).post(OPERATOR, "resolver", "Oui", 1)
        db.answer_ask(ask["id"], "Oui")
        response = await caller
        assert response["status"] == "answered"
        assert response["answer"] == "Oui"
        assert not [
            message
            for message in db.pending_task_messages(1, "resolver")
            if message["body"] == "Oui"
        ], "the synchronous tool consumes the answer message"
    finally:
        db.close()
