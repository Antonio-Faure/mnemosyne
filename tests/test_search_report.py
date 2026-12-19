"""Per-source search report used by catalog_search (offline)."""

from __future__ import annotations

import asyncio
import json

import pytest
import yaml
from stirrup.core.models import EmptyParams

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.connectors.base import Connector
from mnemosyne.db import Database
from mnemosyne.engine import (
    SEARCH_ERROR_MAX_CHARS,
    Engine,
    sanitize_search_error,
)
from mnemosyne.models import Asset
from mnemosyne.resolver.agent import (
    CatalogSearchParams,
    CatalogToggleParams,
    ResolverToolProvider,
)


def _add_source(sources_dir, source_id: str, *, enabled: bool = True) -> None:
    (sources_dir / f"{source_id}.yaml").write_text(
        yaml.safe_dump(
            {
                "id": source_id,
                "name": source_id.title(),
                "protocol": "rest",
                "base_url": f"https://{source_id}.invalid/api",
                "auth": "none",
                "enabled": enabled,
            }
        ),
        encoding="utf-8",
    )


def _asset(source_id: str) -> Asset:
    return Asset.build(
        source_id,
        "1",
        title="Usine de Lacq en 1950",
        image_url=f"http://x/{source_id}.jpg",
    )


def _engine(config):
    engine = Engine(config)
    engine.catalog.sync()
    return engine


def _status_map(report):
    return {source.source_id: source for source in report.sources}


@pytest.mark.asyncio
async def test_one_asset_is_reported_as_ok(config, monkeypatch):
    class One(Connector):
        async def search(self, query, limit=20, **filters):
            return [_asset(self.id)]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    assert len(report.assets) == 1
    assert len(report.sources) == 1
    status = report.sources[0]
    assert status.source_id == "gallica"
    assert status.status == "ok"
    assert status.error is None
    assert status.asset_count == 1


@pytest.mark.asyncio
async def test_empty_result_list_is_reported_as_empty(config, monkeypatch):
    class Empty(Connector):
        async def search(self, query, limit=20, **filters):
            return []

    monkeypatch.setattr(
        "mnemosyne.engine.build_connector", lambda d, http: Empty(d, http)
    )
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    assert report.assets == []
    assert [(s.source_id, s.status, s.asset_count) for s in report.sources] == [
        ("gallica", "empty", 0)
    ]


@pytest.mark.asyncio
async def test_error_is_isolated_from_other_sources(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "second")

    class Ok(Connector):
        async def search(self, query, limit=20, **filters):
            return [_asset(self.id)]

    class Broken(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError("HTTP 403")

    def build(descriptor, http):
        return Broken(descriptor, http) if descriptor.id == "second" else Ok(descriptor, http)

    monkeypatch.setattr("mnemosyne.engine.build_connector", build)
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica", "second"])
    finally:
        await engine.aclose()

    statuses = _status_map(report)
    assert statuses["gallica"].status == "ok"
    assert statuses["gallica"].asset_count == 1
    assert statuses["second"].status == "error"
    assert "HTTP 403" in (statuses["second"].error or "")
    assert statuses["second"].asset_count == 0
    assert [a.source_id for a in report.assets] == ["gallica"]


@pytest.mark.asyncio
async def test_timeout_is_reported_as_timeout(config, monkeypatch):
    class Slow(Connector):
        async def search(self, query, limit=20, **filters):
            raise TimeoutError()

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: Slow(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "timeout"
    assert status.error
    assert report.assets == []


@pytest.mark.asyncio
async def test_governor_block_is_reported_as_blocked(config, monkeypatch):
    called = False

    class One(Connector):
        async def search(self, query, limit=20, **filters):
            nonlocal called
            called = True
            return [_asset(self.id)]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    engine = _engine(config)
    try:
        engine.governor.allowed = lambda action: False
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "blocked"
    assert status.error
    assert report.assets == []
    assert called is False


@pytest.mark.asyncio
async def test_connector_governor_blocked_is_reported_as_blocked(config, monkeypatch):
    from mnemosyne.reputation import GovernorBlocked

    class CoolingDown(Connector):
        async def search(self, query, limit=20, **filters):
            raise GovernorBlocked("example.invalid cooling down")

    monkeypatch.setattr(
        "mnemosyne.engine.build_connector", lambda d, http: CoolingDown(d, http)
    )
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "blocked"
    assert "cooling down" in (status.error or "")


@pytest.mark.asyncio
async def test_unknown_source_is_skipped(config, monkeypatch):
    class One(Connector):
        async def search(self, query, limit=20, **filters):
            return []

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["missing"])
    finally:
        await engine.aclose()

    assert report.assets == []
    status = report.sources[0]
    assert status.source_id == "missing"
    assert status.status == "skipped"
    assert "inconnue" in (status.error or "")


@pytest.mark.asyncio
async def test_disabled_source_is_skipped(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "off", enabled=False)

    class One(Connector):
        async def search(self, query, limit=20, **filters):
            return []

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["off"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "skipped"
    assert "désactivée" in (status.error or "")


@pytest.mark.asyncio
async def test_flagged_source_is_skipped(config, monkeypatch, tmp_path):
    flags = tmp_path / "flags.json"
    flags.write_text(
        json.dumps({"gallica": {"reason": "maintenance", "temporary": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(flags))

    class One(Connector):
        async def search(self, query, limit=20, **filters):
            return [_asset(self.id)]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "skipped"
    assert "maintenance" in (status.error or "")
    assert report.assets == []


@pytest.mark.asyncio
async def test_error_redacts_url_query_secret_and_truncates(config, monkeypatch):
    leaked = (
        "Client error '403 Forbidden' for url "
        "'https://api.europeana.eu/record/v2/search.json?wskey=SUPERSECRET&query=usine' "
        + "server details " * 120
    )

    class Leaky(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError(leaked)

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: Leaky(d, http))
    engine = _engine(config)
    try:
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    error = report.sources[0].error or ""
    assert "SUPERSECRET" not in error
    assert "wskey=" not in error
    assert "403 Forbidden" in error
    assert "api.europeana.eu/record/v2/search.json" in error
    assert len(error) <= SEARCH_ERROR_MAX_CHARS
    assert error.endswith("…")


def test_sanitize_search_error_redacts_known_env_secret_values(monkeypatch):
    monkeypatch.setenv("EUROPEANA_API_KEY", "ENVSECRETVALUE")

    error = sanitize_search_error(
        "upstream said ENVSECRETVALUE bad api_key=OTHERKEY Authorization: Bearer TOPSECRET"
    )

    assert "ENVSECRETVALUE" not in error
    assert "OTHERKEY" not in error
    assert "TOPSECRET" not in error
    assert "upstream said" in error
    assert "<redacted>" in error


@pytest.mark.asyncio
async def test_degraded_source_last_error_is_sanitized_at_storage(config, monkeypatch):
    leaked = (
        "Client error '403 Forbidden' for url "
        "'https://api.europeana.eu/record/v2/search.json?wskey=SUPERSECRET&query=usine'"
    )

    class Leaky(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError(leaked)

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: Leaky(d, http))
    engine = _engine(config)
    try:
        await engine.search_report("usine", source_ids=["gallica"])
        record = engine.db.get_source("gallica")
    finally:
        await engine.aclose()
        engine.db.close()

    assert record is not None
    assert record["failure_count"] == 1
    last_error = record["last_error"] or ""
    assert "SUPERSECRET" not in last_error
    assert "wskey=" not in last_error
    assert "403 Forbidden" in last_error
    assert "api.europeana.eu/record/v2/search.json" in last_error


def test_catalog_inventory_sanitizes_stored_last_error(config):
    leaked = (
        "Client error '403 Forbidden' for url "
        "'https://api.europeana.eu/search.json?wskey=RAWSECRET&query=usine'"
    )
    engine = _engine(config)
    engine.db.record_source_failure("gallica", leaked, threshold=1)
    engine.db.close()
    db = _db(config)
    try:
        task_id = _seed_task(db)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        inventory = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        content = inventory.content
        assert "RAWSECRET" not in content
        assert "wskey=" not in content
        assert "last_error=" in content
        assert "api.europeana.eu/search.json" in content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


@pytest.mark.asyncio
async def test_search_report_fallback_exception_is_sanitized(config, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError(
            "boom https://api.smithsonian.example/search?api_key=SUPERSECRET&q=x "
            + "x" * 1000
        )

    engine = _engine(config)
    try:
        monkeypatch.setattr(engine, "_search_one_report", boom)
        report = await engine.search_report("usine", source_ids=["gallica"])
    finally:
        await engine.aclose()

    status = report.sources[0]
    assert status.status == "error"
    error = status.error or ""
    assert "SUPERSECRET" not in error
    assert "api.smithsonian.example" in error
    assert len(error) <= SEARCH_ERROR_MAX_CHARS


def _db(config) -> Database:
    return Database(config.db_file())


def _seed_task(db: Database) -> int:
    label = {
        "id": "yt_demo_1",
        "video": {
            "id": "demo",
            "title": "Demo",
            "channel": "History",
            "url": "https://www.youtube.com/watch?v=demo",
        },
        "segment": {"start_s": 1.0, "end_s": 4.0, "text": "In 1914, Belgium was invaded."},
        "gold": {"status": "no_match", "images": []},
    }
    db.upsert_resolver_golden([label])
    task_id = db.enqueue_task(
        "resolver",
        "illustrate the sentence",
        payload={"kind": "resolver", "segment_id": "yt_demo_1", "label": label},
    )
    db.set_task_status(task_id, "running", agent="resolver")
    return task_id


def test_catalog_search_warns_when_every_source_errors(config, monkeypatch):
    class Broken(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError("HTTP 403")

    monkeypatch.setattr(
        "mnemosyne.engine.build_connector", lambda d, http: Broken(d, http)
    )
    db = _db(config)
    try:
        task_id = _seed_task(db)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica"])
            )
        )
        result = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="usine"))
        )
    finally:
        db.close()

    assert result.success is True
    assert "Sources" in result.content
    assert "gallica: error" in result.content
    assert "HTTP 403" in result.content
    assert "ne peut pas conclure" in result.content or "trou de couverture" in result.content
    assert "aucun résultat pour" not in result.content


def test_catalog_search_output_never_exposes_query_secret(config, monkeypatch):
    class Leaky(Connector):
        async def search(self, query, limit=20, **filters):
            raise RuntimeError(
                "Client error '403 Forbidden' for url "
                "'https://api.europeana.eu/search.json?wskey=SUPERSECRET&query=usine'"
            )

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: Leaky(d, http))
    db = _db(config)
    try:
        task_id = _seed_task(db)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica"])
            )
        )
        result = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="usine"))
        )
    finally:
        db.close()

    assert result.success is True
    assert "SUPERSECRET" not in result.content
    assert "wskey=" not in result.content
    assert "403 Forbidden" in result.content
    assert "api.europeana.eu/search.json" in result.content


def test_catalog_search_lists_source_status_on_success(config, monkeypatch):
    asset = Asset.build(
        "gallica",
        "1",
        title="Usine de Lacq en 1950",
        image_url="https://example.org/1.jpg",
        page_url="https://example.org/1",
    )

    class One(Connector):
        async def search(self, query, limit=20, **filters):
            return [asset]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, http: One(d, http))
    db = _db(config)
    try:
        task_id = _seed_task(db)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica"])
            )
        )
        result = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="usine"))
        )
    finally:
        db.close()

    assert result.success is True
    assert "Sources" in result.content
    assert "gallica: ok" in result.content
    assert "Usine de Lacq en 1950" in result.content
