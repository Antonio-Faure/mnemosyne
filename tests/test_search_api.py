from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mnemosyne.models import Asset


class _Catalog:
    def __init__(self, descriptors):
        self._descriptors = list(descriptors)

    def list(self):
        return list(self._descriptors)


class FakeEngine:
    def __init__(self, config, descriptors, events, *, fail: bool = False):
        self.config = config
        self.catalog = _Catalog(descriptors)
        self.events = events
        self.fail = fail
        self.calls = []

    async def search_stream(
        self,
        query,
        source_ids=None,
        limit=60,
        *,
        date_from=None,
        date_to=None,
        deadline_s=None,
    ):
        self.calls.append(
            {
                "query": query,
                "source_ids": source_ids,
                "limit": limit,
                "date_from": date_from,
                "date_to": date_to,
                "deadline_s": deadline_s,
            }
        )
        if self.fail:
            raise RuntimeError("boom")
        for event in self.events:
            yield event


def _asset(source_id: str, source_asset_id: str, title: str, **kwargs) -> Asset:
    defaults = {
        "creator": "Anonyme",
        "image_url": f"https://example.invalid/{source_id}/{source_asset_id}.jpg",
        "page_url": f"https://example.invalid/{source_id}/{source_asset_id}",
    }
    defaults.update(kwargs)
    return Asset.build(source_id, source_asset_id, title=title, **defaults)


def _fixture_data():
    fast_avant = _asset(
        "fast",
        "avant",
        "Citroën traction avant",
        creator="André Citroën",
        year=1934,
        license="Public Domain",
        description="Automobile",
    )
    fast_usine = _asset(
        "fast",
        "usine",
        "Même usine",
        year=1932,
        license="Public Domain",
        description="Atelier",
    )
    slow_paysage = _asset(
        "slow",
        "paysage",
        "Paysage",
        year=1931,
        license="Public Domain",
        description="Paysage industriel près de l'usine Citroën",
    )
    slow_usine = _asset(
        "slow",
        "usine-copy",
        "Même usine",
        year=1932,
        license="CC BY-NC",
        description="Atelier",
    )
    descriptors = [
        SimpleNamespace(id="fast", name="Fast Archive", priority=80),
        SimpleNamespace(id="slow", name="Slow Archive", priority=30),
    ]
    all_assets = [fast_avant, fast_usine, slow_paysage, slow_usine]
    events = [
        {
            "type": "batch",
            "source_id": "fast",
            "assets": [fast_avant, fast_usine],
            "elapsed_ms": 40,
        },
        {
            "type": "batch",
            "source_id": "slow",
            "assets": [slow_paysage, slow_usine],
            "elapsed_ms": 90,
        },
        {"type": "batch", "source_id": "empty", "assets": [], "elapsed_ms": 95},
        {
            "type": "done",
            "assets": all_assets,
            "timed_out_sources": ["slow"],
            "elapsed_ms": 120,
        },
    ]
    return descriptors, events


@pytest.fixture
def fake(config):
    descriptors, events = _fixture_data()
    return FakeEngine(config, descriptors, events)


@pytest.fixture
def client_with_fake(fake, monkeypatch):
    import mnemosyne.api.app as api_module

    monkeypatch.setattr(api_module, "get_config", lambda: fake.config)
    app = api_module.create_app()
    app.state.engine = fake
    return TestClient(app)


def test_search_returns_ranked_global_limit_and_metadata(client_with_fake):
    response = client_with_fake.get("/search", params={"q": "Citroën", "limit": 2})
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "Citroën"
    assert data["count"] == 2
    assert [r["title"] for r in data["results"]] == ["Citroën traction avant", "Paysage"]
    assert all("score" in r and "source_name" in r for r in data["results"])
    assert data["elapsed_ms"] == 120
    assert data["timed_out_sources"] == ["slow"]


def test_search_stream_emits_ndjson_batch_and_done(client_with_fake):
    response = client_with_fake.get("/search/stream", params={"q": "Citroën"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[0]["type"] == "batch"
    assert lines[0]["results"][0]["source_name"]
    assert all("score" in r for r in lines[0]["results"])
    assert lines[-1]["type"] == "done"
    assert lines[-1]["query"] == "Citroën"
    assert lines[-1]["count"] == len(lines[-1]["results"])
    assert lines[-1]["timed_out_sources"] == ["slow"]
    assert all(line.get("results") for line in lines if line["type"] == "batch")


def test_search_stream_is_not_gzip_compressed(client_with_fake):
    response = client_with_fake.get(
        "/search/stream",
        params={"q": "Citroën"},
        headers={"Accept-Encoding": "gzip"},
    )
    assert response.status_code == 200
    assert response.headers.get("content-encoding") is None
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[0]["type"] == "batch"
    assert lines[-1]["type"] == "done"


def test_search_dedups_same_work_deterministically(client_with_fake):
    data = client_with_fake.get("/search", params={"q": "Citroën"}).json()
    titles = [r["title"] for r in data["results"]]
    assert titles.count("Même usine") == 1
    assert next(r for r in data["results"] if r["title"] == "Même usine")["source_id"] == "fast"


def test_search_applies_year_and_license_filters(client_with_fake):
    data = client_with_fake.get(
        "/search",
        params={
            "q": "Citroën",
            "year_from": 1930,
            "year_to": 1935,
            "license_contains": "public",
        },
    ).json()
    assert data["results"]
    assert all(1930 <= r["year"] <= 1935 for r in data["results"])
    assert all("public" in (r["license"] or "").lower() for r in data["results"])


def test_search_limit_is_capped_by_config(client_with_fake, fake, config):
    config.api.search_max_results = 2
    data = client_with_fake.get("/search", params={"q": "Citroën", "limit": 50}).json()
    assert data["count"] == 2
    assert fake.calls[-1]["limit"] == 2
    assert fake.calls[-1]["deadline_s"] == config.api.search_deadline_s


def test_search_stream_ignores_empty_batches_and_applies_filters(client_with_fake):
    response = client_with_fake.get(
        "/search/stream",
        params={
            "q": "Citroën",
            "year_from": 1930,
            "year_to": 1935,
            "license_contains": "public",
        },
    )
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert all(line["type"] in {"batch", "done"} for line in lines)
    for line in lines:
        assert line["type"] != "batch" or line["source_id"] not in {"empty"}
        for result in line["results"]:
            assert 1930 <= result["year"] <= 1935
            assert "public" in (result["license"] or "").lower()


def test_search_error_returns_json_500(config, monkeypatch):
    import mnemosyne.api.app as api_module

    descriptors, events = _fixture_data()
    engine = FakeEngine(config, descriptors, events, fail=True)
    monkeypatch.setattr(api_module, "get_config", lambda: config)
    app = api_module.create_app()
    app.state.engine = engine
    client = TestClient(app)
    response = client.get("/search", params={"q": "Citroën"})
    assert response.status_code == 500
    assert response.json()


def test_search_stream_error_emits_clean_done(config, monkeypatch):
    import mnemosyne.api.app as api_module

    descriptors, events = _fixture_data()
    engine = FakeEngine(config, descriptors, events, fail=True)
    monkeypatch.setattr(api_module, "get_config", lambda: config)
    app = api_module.create_app()
    app.state.engine = engine
    client = TestClient(app)
    response = client.get("/search/stream", params={"q": "Citroën"})
    assert response.status_code == 200
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["type"] == "done"
    assert lines[0]["results"] == []
    assert lines[0]["count"] == 0
    assert lines[0]["timed_out_sources"] == []
