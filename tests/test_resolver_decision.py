"""OpenRouter Decisions API client: request shape and error handling."""

from __future__ import annotations

import httpx
import pytest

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
