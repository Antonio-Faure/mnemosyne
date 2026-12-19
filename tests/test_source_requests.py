"""Structured source-request lifecycle: atomic missions, transitions, wake-up."""

from __future__ import annotations

import json
import sqlite3

import pytest
import yaml

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.agents.supervisor import wake_next_resolver
from mnemosyne.catalog import Catalog
from mnemosyne.db import Database
from mnemosyne.resolver.source_requests import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    apply_catalog_sources,
    cancel_request,
    create_source_mission,
    link_existing_mission,
    mark_mission_failed,
    mark_resolver_ready_if_idle,
    record_mission_outcome,
    refresh_pr_states,
)

PR_URL = "https://github.com/example/mnemosyne/pull/7"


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


def _write_source(sources_dir, source_id: str, *, enabled: bool = True) -> None:
    (sources_dir / f"{source_id}.yaml").write_text(
        yaml.safe_dump(
            {
                "id": source_id,
                "name": source_id.replace("_", " ").title(),
                "base_url": "https://example.invalid/",
                "enabled": enabled,
            }
        ),
        encoding="utf-8",
    )


def _pr_open_request(
    db: Database,
    resolver: int,
    *,
    source_id: str,
    pr_url: str = PR_URL,
) -> tuple[int, int]:
    mission, request_id = create_source_mission(
        db,
        resolver_task_id=resolver,
        sentence_id="yt_1",
        source_id=source_id,
        source_name=source_id.replace("_", " ").title(),
        verification_query='"Citroën" 1933',
        reason="photos d'usine en 1933",
        objective=f"Intégrer {source_id}",
    )
    record_mission_outcome(
        db,
        mission,
        outcome="added",
        summary="source ajoutée",
        evidence="descripteur + connecteur + test",
        pr_url=pr_url,
        verification={"query": '"Citroën" 1933', "assets": 1},
    )
    return mission, request_id


def test_catalog_sync_transitions_pr_open_to_added_without_resolver_enabled(config):
    db = _db(config)
    try:
        config.resolver.enabled = False
        resolver = _resolver(db, {"_search_calls": 3})
        _, request_id = _pr_open_request(db, resolver, source_id="gallica")
        assert _request(db, request_id)["status"] == "pr_open"

        Catalog(config.sources_path, db).sync()

        request = _request(db, request_id)
        assert request["status"] == "added"
        assert request["completed_at"] is not None
        assert request["closed_by"] == "catalog"
        assert db.task_waiting_on_sources(resolver) is False
        task = db.get_task(resolver)
        assert task["ready_at"] is not None
        assert json.loads(task["payload"])["_search_calls"] == 0
    finally:
        db.close()


def test_catalog_sync_skips_disabled_and_flagged_sources(
    config, sources_dir, tmp_path, monkeypatch
):
    flags_file = tmp_path / "flags.json"
    flags_file.write_text(
        json.dumps({"gallica": {"temporary": True, "reason": "pause"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(flags_file))
    _write_source(sources_dir, "disabled_source", enabled=False)

    db = _db(config)
    try:
        disabled_resolver = _resolver(db)
        flagged_resolver = _resolver(db)
        _, disabled_request = _pr_open_request(
            db, disabled_resolver, source_id="disabled_source"
        )
        _, flagged_request = _pr_open_request(
            db, flagged_resolver, source_id="gallica"
        )

        Catalog(config.sources_path, db).sync()

        for request_id in (disabled_request, flagged_request):
            request = _request(db, request_id)
            assert request["status"] == "pr_open"
            assert request["completed_at"] is None
        for resolver_id in (disabled_resolver, flagged_resolver):
            assert db.get_task(resolver_id)["ready_at"] is None
            assert db.task_waiting_on_sources(resolver_id) is True
    finally:
        db.close()


def test_link_existing_mission_inherits_pr_open_and_catalog_wakes_all(config):
    db = _db(config)
    try:
        first_resolver = _resolver(db)
        second_resolver = _resolver(db)
        mission, first_request = _pr_open_request(
            db, first_resolver, source_id="gallica"
        )

        second_request = link_existing_mission(
            db,
            resolver_task_id=second_resolver,
            sentence_id="yt_2",
            source_id="gallica",
            source_name="Gallica",
            agent_task_id=mission,
        )

        linked = _request(db, second_request)
        first = _request(db, first_request)
        assert linked["status"] == "pr_open"
        assert linked["pr_url"] == PR_URL
        assert linked["pr_state"] == "open"
        assert linked["completed_at"] is None
        assert linked["evidence"] == first["evidence"]
        for resolver_id in (first_resolver, second_resolver):
            assert db.task_waiting_on_sources(resolver_id) is True
            assert db.get_task(resolver_id)["ready_at"] is None

        descriptors = Catalog(config.sources_path, db).load_descriptors()
        ready = apply_catalog_sources(db, descriptors, flags={})
        assert ready == [first_resolver, second_resolver]
        for request_id in (first_request, second_request):
            request = _request(db, request_id)
            assert request["status"] == "added"
            assert request["completed_at"] is not None
        for resolver_id in (first_resolver, second_resolver):
            assert db.task_waiting_on_sources(resolver_id) is False
            assert db.get_task(resolver_id)["ready_at"] is not None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_open_keeps_pr_open(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_open")
        calls: list[tuple[str, str]] = []

        async def fetch(method, url, headers):
            calls.append((method, url))
            return {"state": "open", "merged": False}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "open"
        assert request["completed_at"] is None
        assert db.get_task(resolver)["ready_at"] is None
        assert calls == [
            ("GET", "https://api.github.com/repos/example/mnemosyne/pulls/7")
        ]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_closed_without_merge_fails_and_wakes(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_closed")

        async def fetch(method, url, headers):
            return {"state": "closed", "merged": False}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == [resolver]
        request = _request(db, request_id)
        assert request["status"] == "failed"
        assert request["pr_state"] == "closed"
        assert request["closed_by"] == "github"
        assert request["completed_at"] is not None
        evidence = json.loads(request["evidence"])
        assert "fermée" in evidence["evidence"]
        assert db.task_waiting_on_sources(resolver) is False
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_merged_without_descriptor_or_connector_fails(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_docs")

        async def fetch(method, url, headers):
            if "/files" in url:
                return {"files": [{"filename": "docs/README.md"}]}
            return {"state": "closed", "merged": True}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == [resolver]
        request = _request(db, request_id)
        assert request["status"] == "failed"
        assert request["pr_state"] == "merged"
        assert request["closed_by"] == "github"
        evidence = json.loads(request["evidence"])
        assert "descripteur" in evidence["evidence"]
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_merged_with_descriptor_stays_pr_open_until_sync(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="gallica")

        async def fetch(method, url, headers):
            if "/files" in url:
                assert "per_page=100" in url
                return {"files": [{"filename": "config/sources/gallica.yaml"}]}
            return {"state": "closed", "merged": True}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "merged"
        assert request["completed_at"] is None
        assert db.task_waiting_on_sources(resolver) is True
        assert db.get_task(resolver)["ready_at"] is None

        Catalog(config.sources_path, db).sync()

        request = _request(db, request_id)
        assert request["status"] == "added"
        assert request["completed_at"] is not None
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_file",
    [
        "config/sources/gallica.yaml",
        "src/mnemosyne/sources/gallica.py",
    ],
)
async def test_refresh_pr_states_finds_source_on_later_files_page(
    config, source_file
):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="gallica")
        requested_urls: list[str] = []

        async def fetch(method, url, headers):
            if "/files" in url:
                requested_urls.append(url)
                if "&page=1" in url:
                    return {
                        "files": [
                            {"filename": f"docs/page-one-{i}.md"}
                            for i in range(100)
                        ]
                    }
                if "&page=2" in url:
                    return {"files": [{"filename": source_file}]}
                return {"files": []}
            return {"state": "closed", "merged": True}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "merged"
        assert db.task_waiting_on_sources(resolver) is True
        assert len(requested_urls) == 2
        assert "per_page=100" in requested_urls[0]
        assert "&page=1" in requested_urls[0]
        assert "&page=2" in requested_urls[1]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_fetch_errors_leave_state_unchanged(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_error")

        async def failing_fetch(method, url, headers):
            raise RuntimeError("network down")

        assert await refresh_pr_states(config, db, fetch=failing_fetch) == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "open"
        assert db.get_task(resolver)["ready_at"] is None
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_files_fetch_error_leaves_merged_state_unchanged(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_merged_err")

        async def fetch(method, url, headers):
            if "/files" in url:
                raise RuntimeError("files api down")
            return {"state": "closed", "merged": True}

        assert await refresh_pr_states(config, db, fetch=fetch) == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "open"
        assert db.get_task(resolver)["ready_at"] is None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_filters_status_pr_open_explicitly(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_cancelled")
        cancel_request(db, request_id, actor="operator", reason="PR refusée")
        calls: list[str] = []

        async def fetch(method, url, headers):
            calls.append(url)
            return {"state": "closed", "merged": False}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == []
        assert calls == []
        request = _request(db, request_id)
        assert request["status"] == "cancelled"
        assert request["pr_state"] == "open"
        assert request["closed_by"] == "operator"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_fails_and_wakes_all_linked_requests(config):
    db = _db(config)
    try:
        first_resolver = _resolver(db)
        second_resolver = _resolver(db)
        mission, first_request = _pr_open_request(
            db, first_resolver, source_id="source_linked"
        )
        second_request = link_existing_mission(
            db,
            resolver_task_id=second_resolver,
            sentence_id="yt_2",
            source_id="source_linked",
            source_name="Source Linked",
            agent_task_id=mission,
        )

        async def fetch(method, url, headers):
            return {"state": "closed", "merged": False}

        ready = await refresh_pr_states(config, db, fetch=fetch)

        assert ready == [first_resolver, second_resolver]
        for request_id in (first_request, second_request):
            assert _request(db, request_id)["status"] == "failed"
        for resolver_id in (first_resolver, second_resolver):
            assert db.task_waiting_on_sources(resolver_id) is False
            assert db.get_task(resolver_id)["ready_at"] is not None
    finally:
        db.close()


def test_wake_next_resolver_lists_structured_state_and_evidence(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_x",
            source_name="Source X",
            objective="Mission X",
        )
        record_mission_outcome(
            db,
            mission,
            outcome="covered",
            summary="déjà couverte",
            evidence="gallica couvre cette demande",
            canonical_source_id="gallica",
        )

        assert wake_next_resolver(db, Mailbox(db)) == resolver
        body = db.pending_task_messages(resolver, "resolver")[0]["body"]
        assert "covered" in body
        assert "déjà couverte" in body
        assert "gallica couvre cette demande" in body
        assert "gallica" in body
        assert _request(db, request_id)["status"] == "covered"
    finally:
        db.close()


def test_cli_resolve_cancel_request_cancels_with_proof_and_wakes(config, monkeypatch):
    from mnemosyne.cli import main

    db = _db(config)
    try:
        resolver = _resolver(db, {"_search_calls": 2})
        _, request_id = _pr_open_request(db, resolver, source_id="source_cli")
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert (
        main(
            [
                "resolve",
                "cancel-request",
                str(request_id),
                "--reason",
                "PR abandonnée",
            ]
        )
        == 0
    )

    db = _db(config)
    try:
        request = _request(db, request_id)
        assert request["status"] == "cancelled"
        assert request["closed_by"] == "operator"
        assert request["completed_at"] is not None
        evidence = json.loads(request["evidence"])
        assert evidence["actor"] == "operator"
        assert "PR abandonnée" in evidence["evidence"]
        assert db.task_waiting_on_sources(resolver) is False
        task = db.get_task(resolver)
        assert task["ready_at"] is not None
        assert json.loads(task["payload"])["_search_calls"] == 0
    finally:
        db.close()

    assert (
        main(["resolve", "cancel-request", str(request_id), "--reason", "again"])
        == 1
    )


def test_stale_ready_flag_is_cleared_and_never_wakes_active_resolver(config):
    db = _db(config)
    try:
        resolver = _resolver(db, {"_search_calls": 3})
        first_mission, _ = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_a",
            source_name="Source A",
            verification_query='"Citroën" 1933',
            objective="Mission A",
        )
        assert first_mission

        # Stale flag written before a new active request existed.
        db.set_resolver_ready(resolver)
        assert db.get_task(resolver)["ready_at"] is not None
        assert wake_next_resolver(db, Mailbox(db)) is None
        assert db.get_task(resolver)["ready_at"] is None
        assert not [
            message
            for message in db.list_messages()
            if message["task_id"] == resolver
            and "[SOURCES READY]" in message["body"]
        ]

        # Creating another active request clears a stale ready flag.
        db.set_resolver_ready(resolver)
        create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_2",
            source_id="source_b",
            source_name="Source B",
            verification_query='"Citroën" 1933',
            objective="Mission B",
        )
        assert db.get_task(resolver)["ready_at"] is None

        # An active request makes mark_resolver_ready_if_idle false and clears
        # any stale ready flag instead of leaving it armed.
        db.set_resolver_ready(resolver)
        assert mark_resolver_ready_if_idle(db, resolver) is False
        assert db.get_task(resolver)["ready_at"] is None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_refresh_pr_states_reads_bare_files_list_and_skips_refetch_when_merged(
    config,
):
    db = _db(config)
    try:
        resolver = _resolver(db)
        _, request_id = _pr_open_request(db, resolver, source_id="source_bare")
        calls: list[str] = []

        async def fetch(method, url, headers):
            calls.append(url)
            if "/files" in url:
                return [{"filename": "config/sources/source_bare.yaml"}]
            return {"state": "closed", "merged": True}

        ready = await refresh_pr_states(config, db, fetch=fetch)
        assert ready == []
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "merged"
        assert db.get_task(resolver)["ready_at"] is None
        assert sum("/files" in url for url in calls) == 1

        calls.clear()
        assert await refresh_pr_states(config, db, fetch=fetch) == []
        assert all("/files" not in url for url in calls)
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "merged"
    finally:
        db.close()


def test_cli_cancel_request_reports_not_rearmed_when_another_request_is_active(
    config, monkeypatch, capsys
):
    from mnemosyne.cli import main

    db = _db(config)
    try:
        resolver = _resolver(db)
        _, first_request = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_1",
            source_id="source_a",
            source_name="Source A",
            verification_query='"Citroën" 1933',
            objective="Mission A",
        )
        _, second_request = create_source_mission(
            db,
            resolver_task_id=resolver,
            sentence_id="yt_2",
            source_id="source_b",
            source_name="Source B",
            verification_query='"Citroën" 1933',
            objective="Mission B",
        )
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert (
        main(
            [
                "resolve",
                "cancel-request",
                str(first_request),
                "--reason",
                "abandon",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert f"demande #{first_request} annulée" in out
    assert "non réarmée" in out
    assert "encore active" in out
    assert "réarmée" not in out.replace("non réarmée", "")

    db = _db(config)
    try:
        assert _request(db, first_request)["status"] == "cancelled"
        assert _request(db, second_request)["status"] == "open"
        assert db.get_task(resolver)["ready_at"] is None
    finally:
        db.close()
