"""Structured source-request lifecycle: atomic missions, transitions, wake-up."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mnemosyne.db import Database
from mnemosyne.resolver.source_requests import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    cancel_request,
    create_source_mission,
    link_existing_mission,
    mark_mission_failed,
    mark_resolver_ready_if_idle,
    record_mission_outcome,
)


def _db(config) -> Database:
    return Database(config.db_file())


def _resolver(db: Database, payload: dict | None = None) -> int:
    task_id = db.enqueue_task(
        "resolver", "illustrate a sentence", payload=payload or {}
    )
    db.set_task_status(task_id, "running", agent="resolver")
    return task_id


def _request(db: Database, request_id: int) -> dict:
    row = db._conn.execute(
        "SELECT * FROM resolver_requests WHERE id = ?", (request_id,)
    ).fetchone()
    assert row is not None
    return dict(row)


def test_lifecycle_state_sets():
    assert ACTIVE_STATES == {"open", "pr_open"}
    assert TERMINAL_STATES == {
        "added",
        "covered",
        "refused",
        "no_access",
        "abandoned",
        "failed",
        "cancelled",
    }
    assert ACTIVE_STATES.isdisjoint(TERMINAL_STATES)


def test_create_source_mission_persists_task_request_and_contract(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        task_id, request_id = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            requested_source_id="Source_X",
            profile_of="gallica",
            api_url="https://api.example.invalid/",
            verification_query='"Citroën" 1933',
            reason="photos d'usine en 1933",
            agent="coder",
            objective="Intégrer Source X",
        )
        task = db.get_task(task_id)
        assert task is not None
        assert task["start_agent"] == "coder"
        assert task["source_id"] == "source_x"
        payload = json.loads(task["payload"])
        assert payload["kind"] == "resolver_source"
        assert payload["resolver_task_id"] == resolver
        assert payload["sentence_id"] == "yt_1"
        assert payload["source_id"] == "source_x"
        assert payload["requested_source_id"] == "Source_X"
        assert payload["profile_of"] == "gallica"
        assert payload["api_url"] == "https://api.example.invalid/"
        assert payload["verification_query"] == '"Citroën" 1933'
        assert payload["reason"] == "photos d'usine en 1933"

        request = _request(db, request_id)
        assert request["resolver_task_id"] == resolver
        assert request["agent_task_id"] == task_id
        assert request["status"] == "open"
        assert request["source_id"] == "source_x"
        assert request["source_name"] == "Source X"
        assert request["requested_source_id"] == "Source_X"
        assert request["profile_of"] == "gallica"
        assert request["api_url"] == "https://api.example.invalid/"
        assert request["verification_query"] == '"Citroën" 1933'
        assert db.task_waiting_on_sources(resolver) is True
        assert db.next_task(agents=("resolver",)) is None
        assert db.get_session(f"task:{task_id}") is not None
    finally:
        db.close()


def test_create_source_mission_rolls_back_task_when_request_constraint_fails(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        db._conn.execute(
            "INSERT INTO resolver_requests "
            "(resolver_task_id, source_id, status, created_at) "
            "VALUES (?, 'source_x', 'open', '2026-01-01T00:00:00+00:00')",
            (resolver,),
        )
        db._conn.commit()
        tasks_before = db.count_tasks()
        sessions_before = db.count_sessions()

        with pytest.raises(sqlite3.IntegrityError):
            create_source_mission(
                db,
                resolver_task_id=resolver,
                sentence_id="yt_1",
                source_id="source_x",
                source_name="Source X",
                objective="Orphan mission",
            )

        assert db.count_tasks() == tasks_before
        assert db.count_sessions() == sessions_before
        assert len(db.resolver_requests(resolver)) == 1
    finally:
        db.close()


def test_active_mission_duplicate_is_rejected(config):
    db = _db(config)
    try:
        first_resolver = _resolver(db)
        second_resolver = _resolver(db)
        create_source_mission(
            db,
            resolver_task_id=first_resolver,
            sentence_id="yt_1",
            source_id="source_dup",
            source_name="Duplicate",
            objective="First mission",
        )
        tasks_before = db.count_tasks()
        with pytest.raises(sqlite3.IntegrityError):
            create_source_mission(
                db,
                resolver_task_id=second_resolver,
                sentence_id="yt_2",
                source_id="source_dup",
                source_name="Duplicate",
                objective="Second mission",
            )
        assert db.count_tasks() == tasks_before
        assert db.resolver_requests(second_resolver) == []
    finally:
        db.close()


def test_link_existing_mission_links_two_resolutions_without_new_task(config):
    db = _db(config)
    try:
        first_resolver = _resolver(db)
        second_resolver = _resolver(db)
        mission_task, first_request = create_source_mission(
            db,
            resolver_task_id=first_resolver,
            sentence_id="yt_1",
            source_id="shared_source",
            source_name="Shared",
            requested_source_id="Shared_Source",
            profile_of="gallica",
            api_url="https://api.example.invalid/",
            verification_query='"Citroën" 1933',
            reason="shared contract",
            objective="Shared mission",
        )
        tasks_before = db.count_tasks()

        second_request = link_existing_mission(
            db,
            resolver_task_id=second_resolver,
            sentence_id="yt_2",
            source_id="shared_source",
            source_name="Shared",
            agent_task_id=mission_task,
        )

        assert db.count_tasks() == tasks_before
        linked = _request(db, second_request)
        assert linked["resolver_task_id"] == second_resolver
        assert linked["agent_task_id"] == mission_task
        assert linked["status"] == "open"
        assert linked["source_id"] == "shared_source"
        assert linked["requested_source_id"] == "Shared_Source"
        assert linked["profile_of"] == "gallica"
        assert linked["api_url"] == "https://api.example.invalid/"
        assert linked["verification_query"] == '"Citroën" 1933'
        assert _request(db, first_request)["agent_task_id"] == mission_task
        assert db.task_waiting_on_sources(first_resolver) is True
        assert db.task_waiting_on_sources(second_resolver) is True
    finally:
        db.close()


def test_record_mission_outcome_added_with_pr_opens_pr_request(config):
    db = _db(config)
    try:
        first_resolver = _resolver(
            db,
            {
                "_search_calls": 6,
                "_source_search_calls": 4,
                "_previewed_assets": ["asset-a"],
                "keep": "yes",
            },
        )
        second_resolver = _resolver(db)
        mission_task, first_request = create_source_mission(
            db,
            resolver_task_id=first_resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            objective="Integrate Source X",
        )
        second_request = link_existing_mission(
            db,
            resolver_task_id=second_resolver,
            sentence_id="yt_2",
            source_id="source_x",
            source_name="Source X",
            agent_task_id=mission_task,
        )
        pr_url = "https://github.com/example/mnemosyne/pull/7"

        ready = record_mission_outcome(
            db,
            mission_task,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur + test",
            pr_url=pr_url,
            verification={
                "query": '"Citroën" 1933',
                "assets": 2,
                "example": "https://example.org/a",
            },
        )

        assert ready == []
        mission = db.get_task(mission_task)
        assert mission["outcome"] == "added"
        assert mission["pr_url"] == pr_url
        for request_id in (first_request, second_request):
            request = _request(db, request_id)
            assert request["status"] == "pr_open"
            assert request["pr_state"] == "open"
            assert request["pr_url"] == pr_url
            assert request["completed_at"] is None
            evidence = json.loads(request["evidence"])
            assert evidence["summary"] == "source ajoutée"
            assert evidence["evidence"] == "descripteur + connecteur + test"
            assert evidence["verification"]["assets"] == 2
            assert evidence["canonical_source_id"] is None
            assert evidence["pr_url"] == pr_url
        assert db.has_pr_open_requests() is True
        assert {row["id"] for row in db.pr_open_requests()} == {
            first_request,
            second_request,
        }
        for resolver_id in (first_resolver, second_resolver):
            assert db.get_task(resolver_id)["ready_at"] is None
        payload = json.loads(db.get_task(first_resolver)["payload"])
        assert payload["_search_calls"] == 6
        assert db.task_waiting_on_sources(first_resolver) is True
    finally:
        db.close()


def test_terminal_outcomes_arm_resolver_only_when_idle_and_reset_budget_once(config):
    db = _db(config)
    try:
        resolver = _resolver(
            db,
            {
                "_search_calls": 6,
                "_source_search_calls": 4,
                "_source_probe_calls": 3,
                "_web_research_calls": 2,
                "_preview_calls": 1,
                "_previewed_assets": ["asset-a"],
                "source_scope": ["gallica"],
                "keep": "yes",
            },
        )
        first_task, first_request = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_a",
            source_name="Source A",
            objective="Mission A",
        )
        second_task, second_request = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_2",
            source_id="source_b",
            source_name="Source B",
            objective="Mission B",
        )

        assert (
            record_mission_outcome(
                db,
                first_task,
                outcome="covered",
                summary="déjà couverte",
                evidence="gallica couvre cette demande",
                canonical_source_id="gallica",
            )
            == []
        )
        first = _request(db, first_request)
        assert first["status"] == "covered"
        assert first["completed_at"] is not None
        assert first["pr_url"] is None
        first_evidence = json.loads(first["evidence"])
        assert first_evidence["canonical_source_id"] == "gallica"
        assert first_evidence["summary"] == "déjà couverte"
        assert first_evidence["verification"] is None
        assert db.task_waiting_on_sources(resolver) is True
        assert db.get_task(resolver)["ready_at"] is None
        assert json.loads(db.get_task(resolver)["payload"])["_search_calls"] == 6

        assert record_mission_outcome(
            db,
            second_task,
            outcome="abandoned",
            summary="impasse technique",
            evidence="aucun endpoint exploitable",
        ) == [resolver]

        second = _request(db, second_request)
        assert second["status"] == "abandoned"
        assert second["completed_at"] is not None
        assert second["pr_url"] is None
        assert db.task_waiting_on_sources(resolver) is False
        task = db.get_task(resolver)
        assert task["ready_at"] is not None
        payload = json.loads(task["payload"])
        assert payload["_search_calls"] == 0
        assert payload["_source_search_calls"] == 0
        assert payload["_source_probe_calls"] == 0
        assert payload["_web_research_calls"] == 0
        assert payload["_preview_calls"] == 0
        assert payload["_previewed_assets"] == []
        assert payload["source_scope"] == ["gallica"]
        assert payload["keep"] == "yes"

        # Already marked ready: a second call must not reset the budgets again.
        ready_at = task["ready_at"]
        db.update_task_payload(resolver, {**payload, "_search_calls": 5})
        assert mark_resolver_ready_if_idle(db, resolver) is True
        assert json.loads(db.get_task(resolver)["payload"])["_search_calls"] == 5
        assert db.get_task(resolver)["ready_at"] == ready_at
    finally:
        db.close()


def test_added_without_pr_is_terminal_and_arms_resolver(config):
    db = _db(config)
    try:
        resolver = _resolver(db, {"_search_calls": 2})
        mission_task, request_id = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            objective="Mission X",
        )
        assert (
            record_mission_outcome(
                db,
                mission_task,
                outcome="added",
                summary="ajoutée sans PR",
                evidence="descripteur déjà présent",
            )
            == [resolver]
        )
        request = _request(db, request_id)
        assert request["status"] == "added"
        assert request["pr_state"] is None
        assert request["completed_at"] is not None
        assert db.get_task(resolver)["ready_at"] is not None
        assert json.loads(db.get_task(resolver)["payload"])["_search_calls"] == 0
    finally:
        db.close()


def test_cancel_request_on_open_and_pr_open_cancels_and_wakes(config):
    db = _db(config)
    try:
        open_resolver = _resolver(db, {"_search_calls": 3})
        open_task, open_request = create_source_mission(
            db,
            resolver_task_id=open_resolver,
            sentence_id="yt_1",
            source_id="source_open",
            source_name="Open",
            objective="Open mission",
        )

        assert (
            cancel_request(
                db,
                open_request,
                actor="operator",
                reason="demande devenue inutile",
            )
            == open_resolver
        )
        request = _request(db, open_request)
        assert request["status"] == "cancelled"
        assert request["closed_by"] == "operator"
        assert request["completed_at"] is not None
        evidence = json.loads(request["evidence"])
        assert evidence["actor"] == "operator"
        assert "demande devenue inutile" in evidence["evidence"]
        assert db.get_task(open_resolver)["ready_at"] is not None
        assert json.loads(db.get_task(open_resolver)["payload"])["_search_calls"] == 0

        ready_at = db.get_task(open_resolver)["ready_at"]
        assert (
            cancel_request(db, open_request, actor="operator", reason="again") is None
        )
        assert db.get_task(open_resolver)["ready_at"] == ready_at

        pr_resolver = _resolver(db, {"_search_calls": 1})
        pr_task, pr_request = create_source_mission(
            db,
            resolver_task_id=pr_resolver,
            sentence_id="yt_2",
            source_id="source_pr",
            source_name="PR Source",
            objective="PR mission",
        )
        record_mission_outcome(
            db,
            pr_task,
            outcome="added",
            summary="ajout",
            evidence="preuve",
            pr_url="https://github.com/example/mnemosyne/pull/9",
            verification={"query": "q", "assets": 1},
        )
        assert _request(db, pr_request)["status"] == "pr_open"

        assert (
            cancel_request(
                db,
                pr_request,
                actor="operator",
                reason="PR refusée",
            )
            == pr_resolver
        )
        cancelled = _request(db, pr_request)
        assert cancelled["status"] == "cancelled"
        assert cancelled["closed_by"] == "operator"
        assert json.loads(cancelled["evidence"])["actor"] == "operator"
        assert db.get_task(pr_resolver)["ready_at"] is not None
        assert cancel_request(db, 999999, actor="operator", reason="x") is None
        assert open_task > 0
    finally:
        db.close()


def test_mark_mission_failed_marks_request_failed_and_wakes(config):
    db = _db(config)
    try:
        resolver = _resolver(db, {"_search_calls": 4})
        mission_task, request_id = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            objective="Mission X",
        )

        assert mark_mission_failed(db, mission_task, "exception du worker") == [
            resolver
        ]
        task = db.get_task(mission_task)
        assert task["outcome"] == "failed"
        request = _request(db, request_id)
        assert request["status"] == "failed"
        assert request["completed_at"] is not None
        evidence = json.loads(request["evidence"])
        assert evidence["summary"] == "exception du worker"
        assert evidence["evidence"] == "exception du worker"
        assert db.get_task(resolver)["ready_at"] is not None
        assert json.loads(db.get_task(resolver)["payload"])["_search_calls"] == 0
    finally:
        db.close()
