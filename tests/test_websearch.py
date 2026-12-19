import asyncio

from mnemosyne.websearch import (
    TinyFishError,
    resolve_tinyfish_key,
    tiny_fetch,
    tiny_search,
)


def test_resolve_tinyfish_key_from_env_then_vault(monkeypatch):
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    monkeypatch.delenv("tinyfish_api_key", raising=False)
    assert resolve_tinyfish_key(lambda name: "vault-key") == "vault-key"

    monkeypatch.setenv("tinyfish_api_key", "lower-key")
    assert resolve_tinyfish_key(lambda name: "vault-key") == "lower-key"

    monkeypatch.setenv("TINYFISH_API_KEY", "upper-key")
    assert resolve_tinyfish_key(lambda name: "vault-key") == "upper-key"


def test_tiny_search_normalises_and_limits(monkeypatch):
    calls = {}

    async def fake(label, **kwargs):
        calls["label"] = label
        calls.update(kwargs)
        return {
            "results": [
                {
                    "title": "  Archives   nationales ",
                    "url": "https://archives.example/photo",
                    "snippet": " fonds  photographique ",
                    "site_name": "archives.example",
                },
                {"title": "ignored", "url": "ftp://bad"},
            ]
        }

    monkeypatch.setattr("mnemosyne.websearch._request_json", fake)
    rows = asyncio.run(tiny_search("Citroën", key="k", limit=1, purpose="source"))
    assert rows == [
        {
            "title": "Archives nationales",
            "url": "https://archives.example/photo",
            "snippet": "fonds photographique",
            "site_name": "archives.example",
        }
    ]
    assert calls["label"] == "search"
    assert calls["params"]["purpose"] == "source"
    assert calls["params"]["language"] == "fr"


def test_tiny_search_rejects_a_malformed_response(monkeypatch):
    async def fake(label, **kwargs):
        return {"oops": []}

    monkeypatch.setattr("mnemosyne.websearch._request_json", fake)
    try:
        asyncio.run(tiny_search("q", key="k"))
    except TinyFishError as exc:
        assert "results" in str(exc)
    else:
        raise AssertionError("TinyFishError expected")


def test_tiny_fetch_returns_markdown_and_skips_empty(monkeypatch):
    async def fake(label, **kwargs):
        return {
            "results": [
                {
                    "url": "https://example.org/a",
                    "final_url": "https://example.org/a/",
                    "title": "A",
                    "description": "desc",
                    "text": "# A\n\nTexte historique.",
                },
                {"url": "https://example.org/empty", "text": ""},
            ]
        }

    monkeypatch.setattr("mnemosyne.websearch._request_json", fake)
    pages = asyncio.run(
        tiny_fetch(["https://example.org/a", "https://example.org/empty"], key="k")
    )
    assert list(pages) == ["https://example.org/a"]
    assert pages["https://example.org/a"].text.startswith("# A")
    assert pages["https://example.org/a"].final_url.endswith("/")
