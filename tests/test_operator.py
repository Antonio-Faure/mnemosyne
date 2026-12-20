"""Operator channel: a question parks a task, an answer wakes it back.

The question lives in the task's mailbox (agent → operator), never in the
queue; the answer (operator → agent) resumes the task at the next tick, before
newer pending tasks.
"""

from __future__ import annotations

import asyncio
import json
import time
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
    db.set_task_status(1, "running", agent="coder")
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
    db.set_task_status(1, "running", agent="coder")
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
    db.set_task_status(1, "running", agent="coder")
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
    db.set_task_status(1, "running", agent="coder")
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
    db.set_task_status(1, "running", agent="coder")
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
        response = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ce candidat ?",
            options=[{"label": "Valide"}, {"label": "Refuse"}],
        )
        ask_id = response["ask_id"]
        assert response["status"] == "pending"
        assert response["queued"] is False
        assert db.get_ask(ask_id)["agent"] == "resolver"
        asked = db.pending_task_messages(1, "operator")
        assert len(asked) == 1
        assert asked[0]["sender"] == "resolver"
        assert "Valide ce candidat" in asked[0]["body"]
    finally:
        db.close()


def test_register_ask_returns_immediately_without_waiting_for_an_answer(config):
    """The tool never sleeps or polls: it parks the task and returns."""
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission 1")
        started = time.monotonic()
        response = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        elapsed = time.monotonic() - started
        assert 0 <= elapsed < 1.0
        assert response["status"] == "pending"
        assert response["queued"] is False
        assert db.get_ask(response["ask_id"])["status"] == "pending"
        assert db.get_ask(response["ask_id"])["answer"] is None
    finally:
        db.close()


def test_two_tasks_of_the_same_agent_register_two_queued_questions(config):
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission 1")
        db.enqueue_task("resolver", "mission 2")
        db.set_task_status(1, "running", agent="resolver")
        db.set_task_status(2, "running", agent="resolver")
        first = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Première ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        started = time.monotonic()
        second = telegram.register_ask(
            db,
            agent="resolver",
            task_id=2,
            question="Seconde ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert time.monotonic() - started < 1.0
        assert first["ask_id"] != second["ask_id"]
        assert first["queued"] is False
        assert second["queued"] is True
        pending = db.list_asks("pending")
        assert [ask["task_id"] for ask in pending] == [1, 2]
        assert len(db.pending_task_messages(1, "operator")) == 1
        assert len(db.pending_task_messages(2, "operator")) == 1
    finally:
        db.close()


def test_register_ask_is_idempotent_for_the_same_task(config):
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")
        first = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        second = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert second["ask_id"] == first["ask_id"]
        assert second["status"] == "pending"
        assert len(db.list_asks("pending")) == 1
        assert len(db.pending_task_messages(1, "operator")) == 1
    finally:
        db.close()


def test_answer_wakes_the_right_task_and_keeps_the_other_parked(config):
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission 1")
        db.enqueue_task("resolver", "mission 2")
        db.set_task_status(1, "running", agent="resolver")
        db.set_task_status(2, "running", agent="resolver")
        first = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Première ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        telegram.register_ask(
            db,
            agent="resolver",
            task_id=2,
            question="Seconde ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert db.next_task(agents=("resolver",)) is None

        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{first['ask_id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"
        assert order["answer"] == "Oui"
        answered = db.pending_task_messages(1, "resolver")
        assert [m["body"] for m in answered] == ["Oui"]
        assert db.pending_task_messages(2, "resolver") == []
        assert db.task_waiting_on_operator(2) is True

        task = db.next_task(agents=("resolver",))
        assert task is not None and task["id"] == 1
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
        for task_id, agent in ((1, "coder"), (2, "coder"), (3, "browser")):
            db.set_task_status(task_id, "running", agent=agent)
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
        db.set_task_status(1, "running", agent="browser")
        db.set_task_status(2, "running", agent="resolver")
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
        db.set_task_status(1, "running", agent="browser")
        db.create_ask("b1", 1, "browser", "browser q", [{"label": "Oui"}])
        db.record_ask_delivery_failure(
            "b1", "message is too long", "2999-01-01T00:00:00+00:00"
        )
        assert telegram.next_ask_to_send(db) is None
    finally:
        db.close()


def test_permanently_failed_delivery_wakes_the_parked_task(config, monkeypatch):
    """A question that can never be delivered must not park the task forever."""
    async def fake_send(cfg, agent, ask, vault_get):
        return None

    monkeypatch.setattr(telegram, "send_ask", fake_send)
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")
        db.set_task_status(1, "running", agent="resolver")
        registered = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        ask_id = registered["ask_id"]
        message_id = db.get_ask(ask_id)["message_id"]
        assert db.next_task(agents=("resolver",)) is None

        for _ in range(telegram._MAX_DELIVERY_ATTEMPTS):
            asyncio.run(
                telegram._deliver_one(config, db, db.get_ask(ask_id), None)
            )

        ask = db.get_ask(ask_id)
        assert ask["status"] == "delivery_failed"
        assert db.pending_asks_for(1) == []
        assert db.pending_task_messages(1, "operator") == []
        original = next(
            message
            for message in db.list_messages(limit=50)
            if message["id"] == message_id
        )
        assert original["status"] == "handled"
        notices = db.pending_task_messages(1, "resolver")
        assert len(notices) == 1
        assert notices[0]["sender"] == "system"
        assert "pas pu être délivrée" in notices[0]["body"]
        task = db.next_task(agents=("resolver",))
        assert task is not None and task["id"] == 1
    finally:
        db.close()


def test_register_ask_does_not_leave_orphan_message_on_create_failure(
    config, monkeypatch
):
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")

        def broken_create_ask(*args, **kwargs):
            raise RuntimeError("database indisponible")

        monkeypatch.setattr(db, "create_ask", broken_create_ask)
        with pytest.raises(RuntimeError):
            telegram.register_ask(
                db,
                agent="resolver",
                task_id=1,
                question="Valide ?",
                options=[{"label": "Oui"}, {"label": "Non"}],
            )
        assert db.pending_task_messages(1, "operator") == []
        assert db.list_messages(limit=50) == []
        assert db.list_asks() == []
    finally:
        db.close()


def test_register_ask_does_not_send_immediately(config, monkeypatch):
    """Registration parks the task; delivery still belongs to the sender."""
    sent: list[str] = []

    async def fake_send(cfg, agent, ask, vault_get):
        sent.append(ask["id"])
        return None

    monkeypatch.setattr(telegram, "send_ask", fake_send)
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission")
        response = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Valide ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert response["status"] == "pending"
        assert sent == []
        assert db.get_ask(response["ask_id"])["tg_message_id"] is None
    finally:
        db.close()


def test_second_question_is_delivered_only_after_the_first_is_answered(
    config, monkeypatch
):
    """One displayed question per agent; the queued one is sent after a tap."""
    sent: list[str] = []

    async def fake_send(cfg, agent, ask, vault_get):
        sent.append(ask["id"])
        return "42", 100 + len(sent)

    monkeypatch.setattr(telegram, "send_ask", fake_send)
    db = Database(config.db_file())
    try:
        db.enqueue_task("resolver", "mission 1")
        db.enqueue_task("resolver", "mission 2")
        db.set_task_status(1, "running", agent="resolver")
        db.set_task_status(2, "running", agent="resolver")
        first = telegram.register_ask(
            db,
            agent="resolver",
            task_id=1,
            question="Première ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        second = telegram.register_ask(
            db,
            agent="resolver",
            task_id=2,
            question="Seconde ?",
            options=[{"label": "Oui"}, {"label": "Non"}],
        )
        assert telegram.next_ask_to_send(db)["id"] == first["ask_id"]
        delivered = asyncio.run(telegram.send_due_asks(config, db, None))
        assert [ask["id"] for ask in delivered] == [first["ask_id"]]
        assert sent == [first["ask_id"]]
        assert telegram.next_ask_to_send(db) is None
        assert db.get_ask(first["ask_id"])["tg_message_id"] == 101
        assert db.get_ask(second["ask_id"])["tg_message_id"] is None

        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{first['ask_id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"
        assert telegram.next_ask_to_send(db)["id"] == second["ask_id"]
        delivered = asyncio.run(telegram.send_due_asks(config, db, None))
        assert [ask["id"] for ask in delivered] == [second["ask_id"]]
        assert sent == [first["ask_id"], second["ask_id"]]
        assert db.get_ask(second["ask_id"])["tg_message_id"] == 102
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
        db.set_task_status(1, "running", agent="coder")
        db.set_task_status(2, "running", agent="browser")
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
        db.set_task_status(1, "running", agent="coder")
        db.create_ask("old", 1, "coder", "old question", [{"label": "Oui"}])
        db._conn.execute(
            "UPDATE operator_asks SET created_at = '2000-01-01T00:00:00+00:00' WHERE id = 'old'"
        )
        db._conn.commit()
        db.enqueue_task("coder", "new mission")
        db.set_task_status(2, "running", agent="coder")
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
        db.set_task_status(1, "running", agent="coder")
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


def test_double_handle_update_on_same_tap_does_not_double_answer(config):
    db = Database(config.db_file())
    try:
        db.enqueue_task("coder", "mission")
        db.set_task_status(1, "running", agent="coder")
        marker = Mailbox(db).post("coder", OPERATOR, "question ?", 1)
        db.create_ask(
            "a-double",
            1,
            "coder",
            "question ?",
            [{"label": "Oui"}, {"label": "Non"}],
            message_id=marker,
        )
        update = {
            "callback_query": {
                "id": "cb-double",
                "data": "q:a-double:0",
                "message": {"chat": {"id": 42}},
            }
        }
        first = telegram.handle_update(db, "coder", update)
        second = telegram.handle_update(db, "coder", update)

        assert first["kind"] == "answered"
        assert second["kind"] == "stale"
        answers = db.pending_task_messages(1, "coder")
        assert [message["body"] for message in answers] == ["Oui"]
        assert db.get_ask("a-double")["status"] == "answered"
    finally:
        db.close()


def test_queue_list_labels_question_email_approval_and_email_wait(
    config, monkeypatch, capsys
):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        question = db.enqueue_task("browser", "question opérateur")
        db.set_task_status(question, "running", agent="browser")
        msg = db.post_message("browser", "operator", "Question ?", question)
        db.create_ask(
            "q-list",
            question,
            "browser",
            "Question ?",
            [{"label": "Oui"}],
            message_id=msg,
        )
        approval = db.enqueue_task("browser", "approbation e-mail")
        db.set_task_status(approval, "running", agent="browser")
        msg = db.post_message("browser", "operator", "Approuver ?", approval)
        db.create_ask(
            "a-list",
            approval,
            "browser",
            "Approuver ?",
            [{"label": "Valide — envoyer"}, {"label": "Refuse"}],
            message_id=msg,
            kind="email_approval",
            ref_type="email_send",
            ref_id="5",
            expected_hash="h",
        )
        waiting_email = db.enqueue_task("browser", "attente e-mail")
        db.set_task_status(waiting_email, "running", agent="browser")
        db.create_email_wait(
            waiting_email,
            "browser",
            from_address="person@example.org",
            reason="réponse institution",
        )
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["queue", "list"]) == 0
    output = capsys.readouterr().out
    lines = output.splitlines()

    def line_for(task_id: int) -> str:
        return next(line for line in lines if line.startswith(f"#{task_id} "))

    assert "⏳ attend ta réponse" in line_for(question)
    approval_line = line_for(approval)
    assert "⏳ attend approbation e-mail" in approval_line
    assert "attend ta réponse" not in approval_line
    assert "📧 attend un email" in line_for(waiting_email)


def test_queue_list_hides_wait_badges_on_terminal_tasks_leftover_children(
    config, monkeypatch, capsys
):
    from mnemosyne.cli import main

    db = Database(config.db_file())
    try:
        failed = db.enqueue_task("browser", "échec avec message résiduel")
        db.set_task_status(failed, "running", agent="browser")
        db.post_message("system", "browser", "reprise jamais consommée", failed)
        # Simulate a legacy/inconsistent leftover after terminal closure.
        db._conn.execute("UPDATE tasks SET status = 'failed' WHERE id = ?", (failed,))

        cancelled = db.enqueue_task("browser", "annulée avec question et attente")
        db.set_task_status(cancelled, "running", agent="browser")
        msg = db.post_message("browser", "operator", "Question ?", cancelled)
        db.create_ask(
            "term-ask",
            cancelled,
            "browser",
            "Question ?",
            [{"label": "Oui"}],
            message_id=msg,
        )
        db.create_email_wait(
            cancelled,
            "browser",
            from_address="person@example.org",
            reason="attente résiduelle",
        )
        db._conn.execute(
            "UPDATE tasks SET status = 'cancelled' WHERE id = ?", (cancelled,)
        )
        db._conn.commit()

        running = db.enqueue_task("browser", "tâche active avec reprise")
        db.set_task_status(running, "running", agent="browser")
        db.post_message("system", "browser", "réponse en attente", running)
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["queue", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()

    def line_for(task_id: int) -> str:
        return next(line for line in lines if line.startswith(f"#{task_id} "))

    for task_id in (failed, cancelled):
        line = line_for(task_id)
        assert "attend" not in line.lower()
        assert "⏳" not in line and "📧" not in line and "↻" not in line
        assert "reprise en attente" not in line
    assert "↻ reprise en attente" in line_for(running)


def test_startup_migration_closes_terminal_task_landmarks_only(config):
    path = config.db_file()
    db = Database(path)
    try:
        running = db.enqueue_task("browser", "running")
        db.set_task_status(running, "running", agent="browser")
        terminal = db.enqueue_task("browser", "terminee")
        db.set_task_status(terminal, "failed", agent="browser")
        db.create_ask(
            "legacy-terminal",
            terminal,
            "browser",
            "question legacy",
            [{"label": "Oui"}],
        )
        db.create_ask(
            "legacy-running",
            running,
            "browser",
            "question vive",
            [{"label": "Oui"}],
        )
        db._conn.execute("DELETE FROM kv WHERE key = 'task_children_v1'")
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        assert db.get_ask("legacy-terminal")["status"] == "cancelled"
        assert db.get_ask("legacy-running")["status"] == "pending"
        assert db.get_kv("task_children_v1")
    finally:
        db.close()
