"""Resolver source-request dependencies: parking, filtering and wake-up."""

from __future__ import annotations

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.agents.supervisor import (
    _complete_resolver_dependencies,
    wake_next_resolver,
)
from mnemosyne.db import Database


def _db(config) -> Database:
    return Database(config.db_file())


def test_next_task_filters_agent_family(config):
    db = _db(config)
    try:
        coder = db.enqueue_task("coder", "add a source")
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        assert db.next_task(agents=("coder", "browser"))["id"] == coder
        assert db.next_task(agents=("resolver",))["id"] == resolver
        assert db.next_task(agents=("browser",)) is None
    finally:
        db.close()


def test_resolver_parks_while_sources_pending(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        coder = db.enqueue_task("coder", "add source X")
        request = db.create_resolver_request(
            resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            agent_task_id=coder,
        )
        assert request > 0
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None

        db.complete_resolver_requests_for_agent_task(coder, status="done", note="added")
        assert db.task_waiting_on_sources(resolver) is False
        # A wake message is what makes it runnable again.
        Mailbox(db).post("system", "resolver", "[SOURCES READY]", resolver)
        task = db.next_task(agents=("resolver",))
        assert task is not None and task["id"] == resolver
    finally:
        db.close()


def test_operator_question_keeps_task_parked_with_a_ready_message(config):
    """An open operator question wins over a [SOURCES READY] wake message."""
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mailbox = Mailbox(db)
        question = mailbox.post("resolver", "operator", "Valide ?", resolver)
        db.create_ask(
            "ask-1",
            resolver,
            "resolver",
            "Valide ?",
            [{"label": "Valide"}, {"label": "Refuse"}],
            message_id=question,
        )
        mailbox.post("system", "resolver", "[SOURCES READY]", resolver)
        assert db.next_task(agents=("resolver",)) is None

        db.answer_ask("ask-1", "Valide")
        mailbox.mark(question, "handled", note="répondu")
        task = db.next_task(agents=("resolver",))
        assert task is not None and task["id"] == resolver
    finally:
        db.close()


def test_multiple_requests_wake_only_when_all_terminal(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        first = db.enqueue_task("coder", "add source A")
        second = db.enqueue_task("coder", "add source B")
        db.create_resolver_request(
            resolver, source_id="a", source_name="A", agent_task_id=first
        )
        db.create_resolver_request(
            resolver, source_id="b", source_name="B", agent_task_id=second
        )

        assert db.complete_resolver_requests_for_agent_task(first, status="done") == [resolver]
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None

        assert db.complete_resolver_requests_for_agent_task(second, status="failed") == [resolver]
        assert db.task_waiting_on_sources(resolver) is False
    finally:
        db.close()


def test_supervisor_helper_posts_one_wake_message(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        agent_task = db.enqueue_task("coder", "add source A")
        db.create_resolver_request(
            resolver,
            source_id="gallica",
            source_name="Gallica (BnF)",
            agent_task_id=agent_task,
        )
        _complete_resolver_dependencies(
            config, db, Mailbox(db), agent_task, "done", "source added"
        )
        # The wake is queued, not posted immediately: one per resolver tick.
        pending = db.pending_task_messages(resolver, "resolver")
        assert pending == []
        payload = __import__("json").loads(db.get_task(resolver)["payload"])
        assert payload.get("_ready_to_wake") is True
        assert wake_next_resolver(db, Mailbox(db)) == resolver
        pending = db.pending_task_messages(resolver, "resolver")
        assert len(pending) == 1
        assert pending[0]["sender"] == "system"
        assert "SOURCES READY" in pending[0]["body"]
        assert "Gallica (BnF): done" in pending[0]["body"]
        # Completing again must not post a duplicate.
        _complete_resolver_dependencies(
            config, db, Mailbox(db), agent_task, "done", "source added"
        )
        assert len(db.pending_task_messages(resolver, "resolver")) == 1
    finally:
        db.close()


def test_cancel_cleanup_removes_resolver_requests(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.create_resolver_request(resolver, source_id="a")
        assert db.resolver_requests(resolver)
        db.delete_task_resolver_requests(resolver)
        assert db.resolver_requests(resolver) == []
    finally:
        db.close()


def test_review_request_keeps_resolver_parked(config):
    """A PR in review is not a failure: the resolution stays parked."""
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        coder = db.enqueue_task("coder", "add source gallica")
        db.create_resolver_request(
            resolver,
            source_id="gallica",
            source_name="Gallica",
            agent_task_id=coder,
        )

        _complete_resolver_dependencies(
            config, db, Mailbox(db), coder, "review", "PR ouverte, en attente de merge"
        )

        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "review"
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None
    finally:
        db.close()


def test_done_with_open_pr_note_does_not_fail_request(config):
    """A finish note saying a PR is open must not become a definitive failure."""
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        coder = db.enqueue_task("coder", "add missing source")
        db.create_resolver_request(
            resolver,
            source_id="missing_source",
            source_name="Missing source",
            agent_task_id=coder,
        )

        _complete_resolver_dependencies(
            config,
            db,
            Mailbox(db),
            coder,
            "done",
            "PR ouverte, pas encore mergée",
        )

        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "review"
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


def test_reconcile_marks_late_source_done_and_wakes(config):
    """A source that lands after the mission closed is reconciled and wakes."""
    from mnemosyne.agents.supervisor import reconcile_resolver_requests

    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        coder = db.enqueue_task("coder", "add source gallica")
        db.create_resolver_request(
            resolver,
            source_id="gallica",
            source_name="Gallica",
            agent_task_id=coder,
        )
        db.complete_resolver_requests_for_agent_task(
            coder, status="failed", note="PR non mergée"
        )

        assert reconcile_resolver_requests(config, db) == 1
        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "done"
        assert db.task_waiting_on_sources(resolver) is False
        payload = __import__("json").loads(db.get_task(resolver)["payload"])
        assert payload.get("_ready_to_wake") is True
    finally:
        db.close()


def test_reconcile_ignores_bypass_ids(config):
    """A browser/fetch workaround is never reconciled as an archive source."""
    from mnemosyne.agents.supervisor import reconcile_resolver_requests

    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        coder = db.enqueue_task("coder", "browser workaround")
        db.create_resolver_request(
            resolver,
            source_id="gallica_browser",
            source_name="Gallica browser",
            agent_task_id=coder,
        )
        db.complete_resolver_requests_for_agent_task(coder, status="failed")

        assert reconcile_resolver_requests(config, db) == 0
        assert db.resolver_requests(resolver)[0]["status"] == "failed"
    finally:
        db.close()


def test_review_source_request_keeps_resolver_parked(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission = db.enqueue_task("coder", "add source A")
        db.create_resolver_request(
            resolver, source_id="gallica", source_name="Gallica", agent_task_id=mission
        )
        _complete_resolver_dependencies(
            config, db, Mailbox(db), mission, "review", "PR en revue"
        )
        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "review"
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


def test_done_with_open_pr_note_stays_in_review_instead_of_failed(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission = db.enqueue_task("coder", "add a missing source")
        db.create_resolver_request(
            resolver,
            source_id="missing_source",
            source_name="Missing",
            agent_task_id=mission,
        )
        _complete_resolver_dependencies(
            config,
            db,
            Mailbox(db),
            mission,
            "done",
            "PR ouverte : https://example.invalid/pr/1 (non mergée)",
        )
        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "review"
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


def test_reconcile_marks_available_source_done_and_arms_the_resolver(config):
    from mnemosyne.agents.supervisor import reconcile_resolver_requests

    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission = db.enqueue_task("coder", "add source A")
        db.create_resolver_request(
            resolver, source_id="gallica", source_name="Gallica", agent_task_id=mission
        )
        db.complete_resolver_requests_for_agent_task(mission, status="failed")
        assert db.resolver_requests(resolver)[0]["status"] == "failed"
        assert reconcile_resolver_requests(config, db) == 1
        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "done"
        assert db.task_waiting_on_sources(resolver) is False
        payload = __import__("json").loads(db.get_task(resolver)["payload"])
        assert payload.get("_ready_to_wake") is True
    finally:
        db.close()


def test_reconcile_matches_family_and_alias_but_not_bypass_ids(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        db.create_resolver_request(
            resolver, source_id="gallica_presse_fascicules", agent_task_id=None
        )
        db.create_resolver_request(
            resolver, source_id="la_contemporaine", agent_task_id=None
        )
        db.create_resolver_request(
            resolver, source_id="gallica_browser", agent_task_id=None
        )
        db.reconcile_resolver_requests({"gallica_presse", "la_contemporaine_argonnaute"})
        statuses = {
            row["source_id"]: row["status"] for row in db.resolver_requests(resolver)
        }
        assert statuses["gallica_presse_fascicules"] == "covered"
        assert statuses["la_contemporaine"] == "done"
        assert statuses["gallica_browser"] == "failed" or statuses["gallica_browser"] == "pending"
    finally:
        db.close()


def test_reconcile_reclassifies_a_done_variant_as_covered(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        mission = db.enqueue_task("coder", "add a press profile")
        db.create_resolver_request(
            resolver,
            source_id="gallica_presse_fascicules",
            source_name="Gallica press profiles",
            agent_task_id=mission,
        )
        db.complete_resolver_requests_for_agent_task(mission, status="done")
        assert db.resolver_requests(resolver)[0]["status"] == "done"

        db.reconcile_resolver_requests({"gallica_presse"})
        request = db.resolver_requests(resolver)[0]
        assert request["status"] == "covered"
        assert "gallica_presse" in (request["note"] or "")
    finally:
        db.close()
