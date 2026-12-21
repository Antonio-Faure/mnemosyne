"""Resolver search budgets: a crash resume gets a fresh attempt, not a dead end."""

from __future__ import annotations

import pytest

from mnemosyne.agents import supervisor
from mnemosyne.db import Database


def _db(config) -> Database:
    return Database(config.db_file())


def test_reset_budgets_keeps_assets_scope_and_source_ids(config):
    db = _db(config)
    try:
        task = db.enqueue_task(
            "resolver",
            "phrase",
            payload={
                "kind": "resolver",
                "segment_id": "seg",
                "_search_calls": 6,
                "_source_search_calls": 4,
                "_source_probe_calls": 6,
                "_web_research_calls": 4,
                "_preview_calls": 5,
                "_previewed_assets": ["a"],
                "_catalog_assets": {"a": {"image_url": "https://example.org/a.jpg"}},
                "_source_scope": ["gallica"],
            },
        )
        assert db.reset_resolver_budgets(task) is True
        import json

        payload = json.loads(db.get_task(task)["payload"])
        assert payload["_search_calls"] == 0
        assert payload["_source_search_calls"] == 0
        assert payload["_source_probe_calls"] == 0
        assert payload["_web_research_calls"] == 0
        assert payload["_preview_calls"] == 0
        assert payload["_previewed_assets"] == []
        assert payload["_source_scope"] == ["gallica"]
        assert payload["_catalog_assets"]["a"]["image_url"].endswith("a.jpg")
    finally:
        db.close()


@pytest.mark.asyncio
async def test_crash_resume_resets_the_resolver_budget(config, monkeypatch):
    db = _db(config)
    try:
        task = db.enqueue_task(
            "resolver",
            "phrase",
            payload={"kind": "resolver", "segment_id": "seg", "_search_calls": 6},
        )
        db.set_task_status(task, "running", agent="resolver")
        seen: list[int] = []

        async def fake_resolver(
            cfg,
            task_text,
            mailbox,
            journal,
            vault_get,
            task_id=None,
            max_turns=None,
            **kwargs,
        ):
            import json

            from mnemosyne.agents.outcome import AgentOutcome

            payload = json.loads(db.get_task(task_id)["payload"])
            seen.append(payload["_search_calls"])
            return AgentOutcome(finish="", turns=1)

        monkeypatch.setitem(supervisor._RUNNERS, "resolver", fake_resolver)
        result = await supervisor.run_pending_once(
            config, agents=("resolver",), lease="resolver"
        )
        assert result is not None
        assert seen == [0]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_transient_provider_retry_keeps_the_resolver_budget(config, monkeypatch):
    """A provider blip resumes the same attempt: its counters are not reset."""
    db = _db(config)
    try:
        task = db.enqueue_task(
            "resolver",
            "phrase",
            payload={"kind": "resolver", "segment_id": "seg", "_search_calls": 2},
        )
        seen: list[int] = []
        calls = {"n": 0}

        async def flaky_resolver(
            cfg,
            task_text,
            mailbox,
            journal,
            vault_get,
            task_id=None,
            max_turns=None,
            **kwargs,
        ):
            import json

            from mnemosyne.agents.outcome import AgentOutcome

            calls["n"] += 1
            payload = json.loads(db.get_task(task_id)["payload"])
            seen.append(payload["_search_calls"])
            if calls["n"] == 1:
                payload["_search_calls"] = 5
                db.update_task_payload(task_id, payload)
                raise RuntimeError("Error code: 503")
            return AgentOutcome(finish="ok après reprise", turns=2)

        monkeypatch.setitem(supervisor._RUNNERS, "resolver", flaky_resolver)
        first = await supervisor.run_pending_once(
            config, agents=("resolver",), lease="resolver"
        )
        assert first is not None and first["error"]
        assert db.get_kv(f"transient:{task}") == 1
        second = await supervisor.run_pending_once(
            config, agents=("resolver",), lease="resolver"
        )
        assert second is not None and second["finish"] == "ok après reprise"
        assert seen == [2, 5]
        assert db.get_kv(f"transient:{task}") is None
        assert db.get_task(task)["status"] == "done"
    finally:
        db.close()
