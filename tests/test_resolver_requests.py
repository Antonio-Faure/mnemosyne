"""Resolver source-request dependencies: parking, filtering and wake-up."""

from __future__ import annotations

import json

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.agents.supervisor import (
    _finalize_source_mission,
    wake_next_resolver,
)
from mnemosyne.db import Database
from mnemosyne.resolver.source_requests import (
    create_source_mission,
    record_mission_outcome,
)


def _db(config) -> Database:
    return Database(config.db_file())


def _source_mission(
    db: Database,
    resolver: int,
    *,
    source_id: str = "source_x",
    agent: str = "coder",
) -> tuple[int, int]:
    return create_source_mission(
        db,
        resolver_task_id=resolver,
        sentence_id="yt_1",
        source_id=source_id,
        source_name=source_id.replace("_", " ").title(),
        verification_query='"Citroën" 1933',
        reason="photos d'usine en 1933",
        agent=agent,
        objective=f"Intégrer {source_id}",
    )


def _request(db: Database, request_id: int) -> dict:
    row = db._conn.execute(
        "SELECT * FROM resolver_requests WHERE id = ?", (request_id,)
    ).fetchone()
    assert row is not None
    return dict(row)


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
        mission, request = _source_mission(db, resolver, source_id="source_x")
        assert request > 0
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None

        record_mission_outcome(
            db,
            mission,
            outcome="abandoned",
            summary="impasse",
            evidence="aucun endpoint exploitable",
        )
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
        first, _ = _source_mission(db, resolver, source_id="source_a")
        second, _ = _source_mission(db, resolver, source_id="source_b")

        assert record_mission_outcome(
            db,
            first,
            outcome="covered",
            summary="déjà couverte",
            evidence="source_a couverte",
            canonical_source_id="gallica",
        ) == []
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None

        assert record_mission_outcome(
            db,
            second,
            outcome="failed",
            summary="échec",
            evidence="exception",
        ) == [resolver]
        assert db.task_waiting_on_sources(resolver) is False
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


def test_supervisor_finalizer_does_not_reclassify_recorded_outcome(config):
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, request_id = _source_mission(
            db, resolver, source_id="source_a", agent="coder"
        )
        ready = record_mission_outcome(
            db,
            mission,
            outcome="covered",
            summary="déjà couverte",
            evidence="source_a couverte",
            canonical_source_id="gallica",
        )
        assert ready == [resolver]
        # The wake is queued, not posted immediately: one per resolver tick.
        assert db.pending_task_messages(resolver, "resolver") == []
        assert db.get_task(resolver)["ready_at"] is not None
        assert wake_next_resolver(db, Mailbox(db)) == resolver
        pending = db.pending_task_messages(resolver, "resolver")
        assert len(pending) == 1
        assert pending[0]["sender"] == "system"
        assert "SOURCES READY" in pending[0]["body"]
        assert "covered" in pending[0]["body"]
        assert _request(db, request_id)["status"] == "covered"

        # A structured outcome is final: the supervisor must not reclassify it.
        assert (
            _finalize_source_mission(
                config, db, mission, close_status="done", note="PR ouverte"
            )
            == "done"
        )
        assert db.get_task(mission)["outcome"] == "covered"
        assert _request(db, request_id)["status"] == "covered"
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


def test_pr_open_request_keeps_resolver_parked(config):
    """A PR waiting for merge is an active request, not a failure."""
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, request_id = _source_mission(db, resolver, source_id="source_a")
        pr_url = "https://github.com/example/mnemosyne/pull/3"
        record_mission_outcome(
            db,
            mission,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur + test",
            pr_url=pr_url,
            verification={"query": "Citroën 1933", "assets": 1},
        )
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_url"] == pr_url
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None

        # The mission task may close while its request stays pr_open.
        assert (
            _finalize_source_mission(
                config,
                db,
                mission,
                close_status="done",
                note="PR ouverte, en attente de merge",
            )
            == "done"
        )
        assert db.get_task(mission)["status"] == "pending"
        assert _request(db, request_id)["status"] == "pr_open"
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


def test_done_with_open_pr_note_without_outcome_fails_the_mission(config):
    """Free-text PR notes never classify a mission; missing finish_source fails it."""
    db = _db(config)
    try:
        resolver = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, request_id = _source_mission(db, resolver, source_id="missing_source")

        status = _finalize_source_mission(
            config,
            db,
            mission,
            close_status="done",
            note="PR ouverte, non mergée",
        )

        assert status == "failed"
        task = db.get_task(mission)
        assert task["outcome"] == "failed"
        request = _request(db, request_id)
        assert request["status"] == "failed"
        assert request["status"] not in ("review", "pr_open")
        evidence = json.loads(request["evidence"])
        assert "finish_source" in evidence["evidence"]
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


def test_finalizer_leaves_non_source_tasks_untouched(config):
    db = _db(config)
    try:
        task_id = db.enqueue_task("coder", "mission technique ordinaire")
        status = _finalize_source_mission(
            config, db, task_id, close_status="review", note="à revoir"
        )
        assert status == "review"
        assert db.get_task(task_id)["outcome"] is None
        assert db.all_resolver_requests() == []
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
        assert db.get_task(resolver)["ready_at"] is not None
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
        assert db.get_task(resolver)["ready_at"] is not None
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
