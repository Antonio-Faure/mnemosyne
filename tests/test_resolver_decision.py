"""OpenRouter Decisions API client: request shape and error handling."""

from __future__ import annotations

import httpx
import pytest

from mnemosyne.resolver import decision as decision_module
from mnemosyne.resolver.decision import DecisionClient, DecisionError


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = {}
        self.text = text

    def json(self):
        return self._payload


@pytest.mark.asyncio
async def test_decision_client_posts_typed_questions(monkeypatch):
    seen: dict = {}

    async def fake_post(self, url, headers=None, json=None):
        seen["url"] = url
        seen["headers"] = headers
        seen["json"] = json
        return FakeResponse(
            payload={
                "model": "perplexity/pplx-decider-v1.3:free",
                "answers": {"matches": {"type": "noul", "noul": 0.82}},
                "usage": {"cost": 0},
            }
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = DecisionClient(api_key="secret", model="perplexity/pplx-decider-v1.3:free")
    result = await client.decide(
        state=["brief", "candidate"],
        questions={
            "matches": {
                "type": "noul",
                "instructions": "Does it match?",
            }
        },
    )
    assert result.answers["matches"]["noul"] == 0.82
    assert seen["url"].endswith("/api/alpha/decisions")
    assert seen["headers"]["Authorization"] == "Bearer secret"
    assert seen["json"]["model"] == "perplexity/pplx-decider-v1.3:free"
    assert seen["json"]["state"] == ["brief", "candidate"]


@pytest.mark.asyncio
async def test_decision_client_surfaces_http_error(monkeypatch):
    async def fake_post(self, url, headers=None, json=None):
        return FakeResponse(
            status_code=400,
            payload={"error": {"message": "INVALID_REQUEST_BODY"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = DecisionClient(api_key="secret", model="model", retries=0)
    with pytest.raises(DecisionError, match="INVALID_REQUEST_BODY"):
        await client.decide(state="x", questions={"q": {"type": "noul"}})


@pytest.mark.asyncio
async def test_decision_client_requires_a_key():
    client = DecisionClient(api_key=None, model="model")
    with pytest.raises(DecisionError, match="OpenRouter"):
        await client.decide(state="x", questions={"q": {"type": "noul"}})


@pytest.fixture(autouse=True)
def _reset_decision_model_fallbacks():
    decision_module.reset_model_fallbacks()
    yield
    decision_module.reset_model_fallbacks()


@pytest.mark.asyncio
async def test_decision_client_429_on_free_falls_back_to_paid_model(monkeypatch):
    models: list[str] = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        if len(models) == 1:
            return FakeResponse(
                status_code=429,
                payload={
                    "error": {
                        "message": "Token rate limit exceeded, please try again later."
                    }
                },
            )
        return FakeResponse(
            payload={
                "model": "perplexity/pplx-decider-v1.3",
                "answers": {"matches": {"type": "noul", "noul": 0.91}},
                "usage": {"cost": 0.01},
            }
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    result = await client.decide(
        state="x",
        questions={"matches": {"type": "noul", "instructions": "Does it match?"}},
    )
    assert models == [
        "perplexity/pplx-decider-v1.3:free",
        "perplexity/pplx-decider-v1.3",
    ]
    assert result.answers["matches"]["noul"] == 0.91
    assert client.model == "perplexity/pplx-decider-v1.3"


@pytest.mark.asyncio
async def test_decision_client_paid_fallback_is_sticky_for_later_clients(monkeypatch):
    models: list[str] = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        if json["model"].endswith(":free"):
            return FakeResponse(status_code=429, payload={"error": {"message": "rate"}})
        return FakeResponse(
            payload={
                "model": json["model"],
                "answers": {"q": {"type": "noul", "noul": 0.5}},
                "usage": {},
            }
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    first = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    await first.decide(state="x", questions={"q": {"type": "noul"}})
    assert models == [
        "perplexity/pplx-decider-v1.3:free",
        "perplexity/pplx-decider-v1.3",
    ]

    models.clear()
    second = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    assert second.model == "perplexity/pplx-decider-v1.3"
    await second.decide(state="x", questions={"q": {"type": "noul"}})
    assert models == ["perplexity/pplx-decider-v1.3"]


@pytest.mark.asyncio
async def test_failed_paid_fallback_does_not_poison_later_clients(monkeypatch):
    models: list[str] = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        if json["model"].endswith(":free"):
            if len(models) == 1:
                return FakeResponse(status_code=429, payload={"error": {"message": "rate"}})
            return FakeResponse(
                payload={
                    "model": "perplexity/pplx-decider-v1.3-20261112",
                    "answers": {"q": {"type": "noul", "noul": 0.7}},
                    "usage": {},
                }
            )
        return FakeResponse(
            status_code=404,
            payload={"error": {"message": "No endpoints found"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    first = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    with pytest.raises(DecisionError, match="404"):
        await first.decide(state="x", questions={"q": {"type": "noul"}})
    assert models == [
        "perplexity/pplx-decider-v1.3:free",
        "perplexity/pplx-decider-v1.3",
    ]

    second = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    assert second.model == "perplexity/pplx-decider-v1.3:free"
    result = await second.decide(state="x", questions={"q": {"type": "noul"}})
    assert result.answers["q"]["noul"] == 0.7


@pytest.mark.asyncio
async def test_decision_client_429_without_free_suffix_does_not_fall_back(monkeypatch):
    models: list[str] = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        return FakeResponse(status_code=429, payload={"error": {"message": "rate"}})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = DecisionClient(api_key="secret", model="model", retries=0)
    with pytest.raises(DecisionError, match="429"):
        await client.decide(state="x", questions={"q": {"type": "noul"}})
    assert models == ["model"]


@pytest.mark.asyncio
async def test_decision_client_400_does_not_switch_to_paid(monkeypatch):
    models: list[str] = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        return FakeResponse(
            status_code=400,
            payload={"error": {"message": "INVALID_REQUEST_BODY"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = DecisionClient(
        api_key="secret",
        model="perplexity/pplx-decider-v1.3:free",
        retries=0,
    )
    with pytest.raises(DecisionError, match="INVALID_REQUEST_BODY"):
        await client.decide(state="x", questions={"q": {"type": "noul"}})
    assert models == ["perplexity/pplx-decider-v1.3:free"]
