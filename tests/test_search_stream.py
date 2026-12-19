import asyncio

import pytest
import yaml

from mnemosyne.connectors.base import Connector
from mnemosyne.engine import Engine
from mnemosyne.models import Asset


@pytest.fixture
def sources_dir(tmp_path):
    d = tmp_path / "sources"
    d.mkdir()
    return d


def _add_source(sources_dir, source_id):
    (sources_dir / f"{source_id}.yaml").write_text(
        yaml.safe_dump(
            {
                "id": source_id,
                "name": source_id.title(),
                "protocol": "rest",
                "base_url": f"https://{source_id}.invalid",
                "auth": "none",
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_search_stream_emits_fast_batch_before_deadline(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "fast")
    _add_source(sources_dir, "slow")

    class Source(Connector):
        async def search(self, query, limit=20, **filters):
            if self.id == "slow":
                await asyncio.sleep(0.2)
            return [Asset.build(self.id, "1", title="Citroën traction", image_url="https://x/1.jpg")]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Source(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [event async for event in engine.search_stream("Citroën", deadline_s=1.0)]
    finally:
        await engine.aclose()
    assert events[0]["type"] == "batch"
    assert events[0]["source_id"] == "fast"
    assert events[-1]["type"] == "done"
    assert events[-1]["timed_out_sources"] == []
    assert {a.source_id for a in events[-1]["assets"]} == {"fast", "slow"}


@pytest.mark.asyncio
async def test_search_stream_cancels_a_hung_source_at_deadline(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "fast")
    _add_source(sources_dir, "hung")

    class Source(Connector):
        async def search(self, query, limit=20, **filters):
            if self.id == "hung":
                await asyncio.sleep(10)
                return []
            return [Asset.build(self.id, "1", title="Citroën", image_url="https://x/1.jpg")]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Source(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [event async for event in engine.search_stream("Citroën", deadline_s=0.05)]
    finally:
        await engine.aclose()
    assert any(e["type"] == "batch" and e["source_id"] == "fast" for e in events)
    done = events[-1]
    assert done["type"] == "done"
    assert "hung" in done["timed_out_sources"]


@pytest.mark.asyncio
async def test_search_stream_uses_per_source_limit_in_multi_source(
    config, sources_dir, monkeypatch
):
    config.api.search_per_source_limit = 2
    _add_source(sources_dir, "a")
    _add_source(sources_dir, "b")

    class Many(Connector):
        async def search(self, query, limit=20, **filters):
            return [
                Asset.build(
                    self.id, str(i), title=f"Citroën {i}", image_url=f"https://x/{self.id}/{i}.jpg"
                )
                for i in range(10)
            ]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Many(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [
            event
            async for event in engine.search_stream("Citroën", limit=60, deadline_s=1.0)
        ]
    finally:
        await engine.aclose()
    assert all(len(e["assets"]) <= 2 for e in events if e["type"] == "batch")
    assert len(events[-1]["assets"]) == 4
