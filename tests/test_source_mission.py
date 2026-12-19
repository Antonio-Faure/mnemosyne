"""Structured end of an Atelier source mission: the `finish_source` tool."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("stirrup")
pytest.importorskip("openai")

from mnemosyne.agents import supervisor  # noqa: E402
from mnemosyne.agents.outcome import AgentOutcome  # noqa: E402
from mnemosyne.agents.source_mission import (  # noqa: E402
    FinishSourceParams,
    build_finish_source_tool,
)
from mnemosyne.db import Database  # noqa: E402
from mnemosyne.resolver.source_requests import create_source_mission  # noqa: E402


def _db(config) -> Database:
    return Database(config.db_file())


def _resolver(db: Database, payload: dict | None = None) -> int:
    task_id = db.enqueue_task("resolver", "illustrer une phrase", payload=payload or {})
    db.set_task_status(task_id, "running", agent="resolver")
    return task_id


def _mission(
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
        source_name="Source X",
        verification_query='"Citroën" 1933',
        reason="photos d'usine en 1933",
        agent=agent,
        objective="Intégrer Source X",
    )


def _request(db: Database, request_id: int) -> dict:
    row = db._conn.execute(
        "SELECT * FROM resolver_requests WHERE id = ?", (request_id,)
    ).fetchone()
    assert row is not None
    return dict(row)


def _run(tool, params: FinishSourceParams):
    return asyncio.run(tool.executor(params))


def test_finish_source_refuses_a_non_source_task(config):
    db = _db(config)
    try:
        task_id = db.enqueue_task("coder", "mission technique ordinaire")
        tool = build_finish_source_tool(config, db, task_id)
        result = _run(
            tool,
            FinishSourceParams(
                outcome="abandoned",
                summary="impasse",
                evidence="aucun endpoint exploitable",
            ),
        )
        assert result.success is False
        assert "resolver_source" in result.content
        assert db.get_task(task_id)["outcome"] is None
    finally:
        db.close()


def test_added_requires_github_pr_url_and_verification(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        tool = build_finish_source_tool(config, db, mission)

        missing_pr = _run(
            tool,
            FinishSourceParams(
                outcome="added",
                summary="source ajoutée",
                evidence="descripteur + connecteur + test",
                verification={"query": "Citroën 1933", "assets": 1},
            ),
        )
        assert missing_pr.success is False
        assert "pr_url" in missing_pr.content

        bad_pr = _run(
            tool,
            FinishSourceParams(
                outcome="added",
                summary="source ajoutée",
                evidence="descripteur + connecteur + test",
                pr_url="https://example.invalid/pull/1",
                verification={"query": "Citroën 1933", "assets": 1},
            ),
        )
        assert bad_pr.success is False
        assert "GitHub" in bad_pr.content

        missing_verification = _run(
            tool,
            FinishSourceParams(
                outcome="added",
                summary="source ajoutée",
                evidence="descripteur + connecteur + test",
                pr_url="https://github.com/Antonio-Faure/mnemosyne/pull/1",
                verification=None,
            ),
        )
        assert missing_verification.success is False
        assert "verification" in missing_verification.content

        assert db.get_task(mission)["outcome"] is None
        assert _request(db, request_id)["status"] == "open"

        pr_url = "https://github.com/Antonio-Faure/mnemosyne/pull/7"
        verification = {
            "query": '"Citroën" 1933',
            "assets": 2,
            "example": "https://example.org/a",
        }
        result = _run(
            tool,
            FinishSourceParams(
                outcome="added",
                summary="source ajoutée",
                evidence="descripteur + connecteur + test",
                pr_url=pr_url,
                verification=verification,
            ),
        )
        assert result.success is True
        task = db.get_task(mission)
        assert task["outcome"] == "added"
        assert task["pr_url"] == pr_url
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "open"
        assert request["pr_url"] == pr_url
        assert request["completed_at"] is None
        evidence = json.loads(request["evidence"])
        assert evidence["summary"] == "source ajoutée"
        assert evidence["evidence"] == "descripteur + connecteur + test"
        assert evidence["verification"] == verification
        assert evidence["pr_url"] == pr_url
        # pr_open is still active: the resolution stays parked.
        assert db.get_task(resolver)["ready_at"] is None
        assert db.task_waiting_on_sources(resolver) is True
    finally:
        db.close()


def test_covered_requires_an_existing_canonical_source(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        tool = build_finish_source_tool(config, db, mission)

        missing = _run(
            tool,
            FinishSourceParams(
                outcome="covered",
                summary="déjà couverte",
                evidence="couverture existante",
            ),
        )
        assert missing.success is False
        assert "canonical_source_id" in missing.content

        unknown = _run(
            tool,
            FinishSourceParams(
                outcome="covered",
                summary="déjà couverte",
                evidence="couverture existante",
                canonical_source_id="source_absente",
            ),
        )
        assert unknown.success is False
        assert "source_absente" in unknown.content

        assert db.get_task(mission)["outcome"] is None
        assert _request(db, request_id)["status"] == "open"

        result = _run(
            tool,
            FinishSourceParams(
                outcome="covered",
                summary="déjà couverte par Gallica",
                evidence="les notices Gallica couvrent le sujet",
                canonical_source_id="gallica",
            ),
        )
        assert result.success is True
        task = db.get_task(mission)
        assert task["outcome"] == "covered"
        assert task["pr_url"] is None
        request = _request(db, request_id)
        assert request["status"] == "covered"
        assert request["pr_url"] is None
        assert request["completed_at"] is not None
        assert json.loads(request["evidence"])["canonical_source_id"] == "gallica"
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


def test_terminal_outcomes_arm_resolver_without_pr(config):
    db = _db(config)
    try:
        for outcome in ("covered", "refused", "no_access", "abandoned"):
            resolver = _resolver(db, {"_search_calls": 3})
            mission, request_id = _mission(db, resolver, source_id=f"source_{outcome}")
            tool = build_finish_source_tool(config, db, mission)
            kwargs = {
                "outcome": outcome,
                "summary": f"issue {outcome}",
                "evidence": f"preuve {outcome}",
            }
            if outcome == "covered":
                kwargs["canonical_source_id"] = "gallica"
            result = _run(tool, FinishSourceParams(**kwargs))
            assert result.success is True, (outcome, result.content)
            task = db.get_task(mission)
            assert task["outcome"] == outcome
            assert task["pr_url"] is None
            request = _request(db, request_id)
            assert request["status"] == outcome
            assert request["pr_url"] is None
            assert request["pr_state"] is None
            assert request["completed_at"] is not None
            assert db.get_task(resolver)["ready_at"] is not None
            payload = json.loads(db.get_task(resolver)["payload"])
            assert payload["_search_calls"] == 0
    finally:
        db.close()


def test_refused_and_summary_validation(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        tool = build_finish_source_tool(config, db, mission)

        empty_evidence = _run(
            tool,
            FinishSourceParams(outcome="refused", summary="refus", evidence="   "),
        )
        assert empty_evidence.success is False
        assert "evidence" in empty_evidence.content

        empty_summary = _run(
            tool,
            FinishSourceParams(outcome="refused", summary=" ", evidence="CGU"),
        )
        assert empty_summary.success is False
        assert "summary" in empty_summary.content

        assert db.get_task(mission)["outcome"] is None
        assert _request(db, request_id)["status"] == "open"
    finally:
        db.close()


def test_abandon_never_creates_a_branch_or_pr(config, monkeypatch):
    calls: list[str] = []

    def forbidden(name):
        def _inner(self, *args, **kwargs):
            calls.append(name)
            raise AssertionError(f"git {name} must not run for an abandoned mission")

        return _inner

    for name in ("start_branch", "commit", "push", "open_pr"):
        monkeypatch.setattr(f"mnemosyne.dev.git_ops.Git.{name}", forbidden(name))

    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        tool = build_finish_source_tool(config, db, mission)
        result = _run(
            tool,
            FinishSourceParams(
                outcome="abandoned",
                summary="impasse technique",
                evidence="API inaccessible et aucun mirror autorisé",
            ),
        )
        assert result.success is True
        assert calls == []
        task = db.get_task(mission)
        assert task["outcome"] == "abandoned"
        assert task["pr_url"] is None
        request = _request(db, request_id)
        assert request["status"] == "abandoned"
        assert request["pr_url"] is None
    finally:
        db.close()


def test_native_finish_without_finish_source_fails_the_mission(config, monkeypatch):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
    finally:
        db.close()

    async def fake_coder(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None
    ):
        # old free-text note that used to park the request as "review"
        return AgentOutcome(
            finish="BILAN — PR ouverte, en attente de merge (non mergée)", turns=1
        )

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    asyncio.run(supervisor.drain_queue(config))

    db = _db(config)
    try:
        task = db.get_task(mission)
        assert task["status"] == "failed"
        assert task["outcome"] == "failed"
        request = _request(db, request_id)
        assert request["status"] == "failed"
        assert request["status"] not in ("review", "pr_open")
        evidence = json.loads(request["evidence"])
        assert "finish_source" in evidence["evidence"]
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()


def test_finish_source_outcome_is_not_reclassified_by_supervisor(config, monkeypatch):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
    finally:
        db.close()

    pr_url = "https://github.com/Antonio-Faure/mnemosyne/pull/11"

    async def fake_coder(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None
    ):
        tool = build_finish_source_tool(cfg, mailbox.db, task_id)
        result = await tool.executor(
            FinishSourceParams(
                outcome="added",
                summary="source ajoutée via PR",
                evidence="descripteur + connecteur + test",
                pr_url=pr_url,
                verification={
                    "query": '"Citroën" 1933',
                    "assets": 2,
                    "example": "https://example.org/a",
                },
            )
        )
        assert result.success is True
        return AgentOutcome(finish="source ajoutée via PR", turns=1)

    monkeypatch.setitem(supervisor._RUNNERS, "coder", fake_coder)
    asyncio.run(supervisor.drain_queue(config))

    db = _db(config)
    try:
        task = db.get_task(mission)
        assert task["status"] == "done"
        assert task["outcome"] == "added"
        assert task["pr_url"] == pr_url
        request = _request(db, request_id)
        assert request["status"] == "pr_open"
        assert request["pr_state"] == "open"
        assert request["pr_url"] == pr_url
        assert db.get_task(resolver)["ready_at"] is None
    finally:
        db.close()


def test_added_refuses_a_pr_from_another_repository(config):
    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        tool = build_finish_source_tool(config, db, mission)
        for pr_url in (
            "https://github.com/other/repo/pull/3",
            "https://github.com/example/mnemosyne/pull/3",
        ):
            result = _run(
                tool,
                FinishSourceParams(
                    outcome="added",
                    summary="source ajoutée",
                    evidence="descripteur + connecteur + test",
                    pr_url=pr_url,
                    verification={"query": '"Citroën" 1933', "assets": 1},
                ),
            )
            assert result.success is False
            assert "configuré" in result.content
            assert db.get_task(mission)["outcome"] is None
            assert _request(db, request_id)["status"] == "open"
    finally:
        db.close()


def test_queue_cancel_source_mission_records_cancelled_outcome(config, monkeypatch):
    from mnemosyne.cli import main

    db = _db(config)
    try:
        resolver = _resolver(db)
        mission, request_id = _mission(db, resolver)
        db.set_task_status(mission, "running", agent="coder")
    finally:
        db.close()

    monkeypatch.setattr("mnemosyne.cli.get_config", lambda: config)
    assert main(["queue", "cancel", str(mission)]) == 0

    db = _db(config)
    try:
        task = db.get_task(mission)
        assert task["status"] == "cancelled"
        assert task["outcome"] == "cancelled"
        request = _request(db, request_id)
        assert request["status"] == "cancelled"
        assert request["status"] != "failed"
        assert request["completed_at"] is not None
        evidence = json.loads(request["evidence"])
        assert evidence["summary"] == "mission annulée par l'opérateur"
        assert "annulée par l'opérateur" in evidence["evidence"]
        assert db.get_task(resolver)["ready_at"] is not None
    finally:
        db.close()
