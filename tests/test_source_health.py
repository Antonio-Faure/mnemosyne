"""Source health: transient failures must not flip a source to degraded."""

from __future__ import annotations

import asyncio

import pytest

from mnemosyne.connectors.base import Connector
from mnemosyne.db import Database
from mnemosyne.engine import Engine
from mnemosyne.models import SourceState
from mnemosyne.util import utcnow_iso


def _db(config) -> Database:
    return Database(config.db_file())


def test_two_consecutive_failures_degrade_and_success_recovers(config):
    db = _db(config)
    try:
        db.upsert_source("s1", {"id": "s1"}, SourceState.CONNECTED)
        assert db.record_source_failure("s1", "HTTP 520") is False
        record = db.get_source("s1")
        assert record["state"] == "connected"
        assert record["failure_count"] == 1
        assert "520" in record["last_error"]

        assert db.record_source_failure("s1", "HTTP 520") is True
        record = db.get_source("s1")
        assert record["state"] == "degraded"
        assert record["failure_count"] == 2

        db.record_source_success("s1")
        record = db.get_source("s1")
        assert record["state"] == "connected"
        assert record["failure_count"] == 0
        assert record["last_error"] is None
        assert record["last_ok_at"]
    finally:
        db.close()


def test_auth_error_degrades_immediately(config):
    db = _db(config)
    try:
        db.upsert_source("s1", {"id": "s1"}, SourceState.CONNECTED)
        assert db.record_source_failure("s1", "clé API absente", threshold=1) is True
        assert db.get_source("s1")["state"] == "degraded"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_auth_error_during_search_degrades_immediately(config, monkeypatch):
    class Unauthorized(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError("401 Unauthorized")

    engine = Engine(config)
    engine.catalog.sync()
    engine.db.set_source_state("gallica", SourceState.CONNECTED)
    monkeypatch.setattr(
        "mnemosyne.engine.build_connector",
        lambda descriptor, http: Unauthorized(descriptor, http),
    )
    try:
        assert await engine.search("test", source_ids=["gallica"]) == []
        record = engine.db.get_source("gallica")
        assert record["state"] == "degraded"
        assert "401" in record["last_error"]
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_successful_search_clears_a_degraded_state(config, monkeypatch):
    class EmptyButHealthy(Connector):
        async def search(self, query, limit=20, **filters):
            return []

    engine = Engine(config)
    engine.catalog.sync()
    engine.db.set_source_state("gallica", SourceState.DEGRADED, "transient 520")
    monkeypatch.setattr(
        "mnemosyne.engine.build_connector",
        lambda descriptor, http: EmptyButHealthy(descriptor, http),
    )
    try:
        assert await engine.search("test", source_ids=["gallica"]) == []
        record = engine.db.get_source("gallica")
        assert record["state"] == "connected"
        assert record["failure_count"] == 0
        assert record["last_error"] is None
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_verify_retries_a_transient_failure(config, monkeypatch):
    class Flaky(Connector):
        calls = 0

        async def search(self, query, limit=20, **filters):
            return []

        async def health(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("HTTP 520")
            return True

    async def no_sleep(_seconds):
        return None

    engine = Engine(config)
    engine.catalog.sync()
    engine.db.set_source_state("gallica", SourceState.DEGRADED, "old 520")
    monkeypatch.setattr(
        "mnemosyne.engine.build_connector",
        lambda descriptor, http: Flaky(descriptor, http),
    )
    monkeypatch.setattr("mnemosyne.engine.asyncio.sleep", no_sleep)
    try:
        assert await engine.verify("gallica") is True
        record = engine.db.get_source("gallica")
        assert record["state"] == "connected"
        assert record["failure_count"] == 0
    finally:
        await engine.aclose()


@pytest.mark.asyncio
async def test_permanent_auth_failure_degrades_after_one_verify(config, monkeypatch):
    class NoKey(Connector):
        async def search(self, query, limit=20, **filters):
            return []

        async def health(self):
            raise RuntimeError("clé API absente")

    async def no_sleep(_seconds):
        return None

    engine = Engine(config)
    engine.catalog.sync()
    monkeypatch.setattr(
        "mnemosyne.engine.build_connector",
        lambda descriptor, http: NoKey(descriptor, http),
    )
    monkeypatch.setattr("mnemosyne.engine.asyncio.sleep", no_sleep)
    try:
        assert await engine.verify("gallica") is False
        record = engine.db.get_source("gallica")
        assert record["state"] == "degraded"
        assert record["failure_count"] == 1
    finally:
        await engine.aclose()


def test_retry_at_is_used_even_after_a_recent_verify(config):
    from mnemosyne.heartbeat import Heartbeat

    hb = Heartbeat(config)
    try:
        hb.engine.db.set_kv("verify_at:gallica", utcnow_iso())
        hb.engine.db.set_kv("verify_retry_at:gallica", "2020-01-01T00:00:00+00:00")
        hb.bootstrap()
        claimed = hb.engine.db.claim_due_jobs(utcnow_iso(), 20)
        assert any(
            job.kind == "verify" and job.payload.get("source_id") == "gallica"
            for job in claimed
        )
    finally:
        asyncio.run(hb.aclose())


@pytest.mark.asyncio
async def test_governor_cooldown_is_not_a_source_failure(config, monkeypatch):
    from mnemosyne.reputation import GovernorBlocked

    class CoolingDown(Connector):
        async def search(self, query, limit=20, **filters):
            raise GovernorBlocked("cooldown")

        async def health(self):
            raise GovernorBlocked("cooldown")

    engine = Engine(config)
    engine.catalog.sync()
    engine.db.record_source_success("gallica")
    monkeypatch.setattr(
        "mnemosyne.engine.build_connector",
        lambda descriptor, http: CoolingDown(descriptor, http),
    )
    try:
        assert await engine.verify("gallica") is None
        record = engine.db.get_source("gallica")
        assert record["state"] == "connected"
        assert record["failure_count"] == 0
    finally:
        await engine.aclose()
