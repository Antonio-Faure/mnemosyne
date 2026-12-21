"""HttpClient: retry policy and governor block reporting (403/429)."""

from __future__ import annotations

import httpx
import pytest

from mnemosyne.access import AccessIncident
from mnemosyne.browser.session import BrowserCookieSession, BrowserFetchResult
from mnemosyne.http import ChallengeUnresolvedError, HttpClient


class _Governor:
    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.blocks: list[str] = []
        self.retry_afters: list[float | None] = []
        self.successes: list[str] = []

    async def acquire(self, domain: str) -> None:
        self.acquired.append(domain)

    async def report_block(
        self, domain: str, retry_after: float | None = None
    ) -> None:
        self.blocks.append(domain)
        self.retry_afters.append(retry_after)

    def report_success(self, domain: str) -> None:
        self.successes.append(domain)


def _client(handler, governor=None, **kwargs) -> HttpClient:
    client = HttpClient(governor=governor, **kwargs)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    )
    return client


@pytest.mark.asyncio
async def test_403_is_reported_to_the_governor_and_not_retried():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(403, request=request)

    governor = _Governor()
    client = _client(handler, governor)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.get("https://blocked.example.org/page")
    finally:
        await client.aclose()

    assert governor.blocks == ["blocked.example.org"]
    assert calls == ["https://blocked.example.org/page"]  # no retry on a denial


@pytest.mark.asyncio
async def test_403_on_gallica_retries_with_the_browser_session(monkeypatch):
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("cookie"))
        if len(calls) == 1:
            return httpx.Response(403, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    async def fake_session(_url, *, force=False, lease_timeout_s=0.5):
        return BrowserCookieSession(
            host="gallica.bnf.fr",
            user_agent="Chrome-test",
            cookies={"cf_clearance": "token"},
            fetched_at=0.0,
        )

    monkeypatch.setattr("mnemosyne.browser.session.cookies_for", fake_session)
    governor = _Governor()
    client = _client(handler, governor)
    try:
        payload = await client.get_json("https://gallica.bnf.fr/SRU?operation=searchRetrieve")
    finally:
        await client.aclose()

    assert payload == {"ok": True}
    assert calls == [None, "cf_clearance=token"]
    # the Chrome-session replay is the same attempt: pace once, no false block
    assert governor.acquired == ["gallica.bnf.fr"]
    assert governor.blocks == []


@pytest.mark.asyncio
async def test_403_with_browser_session_retries_once_then_gives_up_and_invalidates(
    monkeypatch,
):
    calls: list[str | None] = []
    invalidated: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("cookie"))
        return httpx.Response(403, request=request)

    async def fake_session(_url, *, force=False, lease_timeout_s=0.5):
        return BrowserCookieSession(
            host="gallica.bnf.fr",
            user_agent="Chrome-test",
            cookies={"cf_clearance": "token"},
            fetched_at=0.0,
        )

    monkeypatch.setattr("mnemosyne.browser.session.cookies_for", fake_session)
    monkeypatch.setattr(
        "mnemosyne.browser.session.invalidate",
        lambda url_or_host: invalidated.append(url_or_host),
    )
    client = _client(handler)
    url = "https://gallica.bnf.fr/SRU?operation=searchRetrieve"
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.get_json(url)
    finally:
        await client.aclose()

    assert calls == [None, "cf_clearance=token"]
    assert invalidated == [url]


@pytest.mark.asyncio
async def test_403_challenge_falls_back_to_the_chrome_page(monkeypatch):
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("cookie"))
        return httpx.Response(
            403,
            headers={"cf-mitigated": "challenge"},
            content=b"<html>Just a moment...</html>",
            request=request,
        )

    async def fake_session(_url, *, force=False, lease_timeout_s=0.5):
        return BrowserCookieSession(
            host="gallica.bnf.fr",
            user_agent="Chrome-test",
            cookies={"cf_clearance": "token"},
            fetched_at=0.0,
        )

    async def fake_fetch(url, *, headers=None, data_path=None, **kwargs):
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "application/json"},
            content=b'{"ok": true}',
        )

    monkeypatch.setattr("mnemosyne.browser.session.cookies_for", fake_session)
    monkeypatch.setattr("mnemosyne.http.browser_fetch", fake_fetch)
    monkeypatch.setattr("mnemosyne.http.browser_fetch_preferred", lambda _url: False)
    governor = _Governor()
    client = _client(handler, governor)
    try:
        payload = await client.get_json(
            "https://gallica.bnf.fr/SRU?operation=searchRetrieve"
        )
    finally:
        await client.aclose()

    assert payload == {"ok": True}
    assert calls == [None, "cf_clearance=token"]
    assert governor.blocks == []
    assert governor.successes == ["gallica.bnf.fr"]


@pytest.mark.asyncio
async def test_preferred_chrome_host_skips_the_plain_requests(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"from": "httpx"}, request=request)

    async def fake_fetch(url, *, headers=None, data_path=None, **kwargs):
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "application/json"},
            content=b'{"from": "chrome"}',
        )

    monkeypatch.setattr("mnemosyne.http.browser_fetch_preferred", lambda _url: True)
    monkeypatch.setattr("mnemosyne.http.browser_fetch", fake_fetch)
    client = _client(handler)
    try:
        payload = await client.get_json(
            "https://gallica.bnf.fr/SRU?operation=searchRetrieve"
        )
    finally:
        await client.aclose()

    assert payload == {"from": "chrome"}
    assert calls == []


@pytest.mark.asyncio
async def test_200_challenge_falls_back_to_the_chrome_page(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<title>V\xc3\xa9rification que vous n'\xc3\xaates pas un robot !</title>",
            request=request,
        )

    async def fake_fetch(url, *, headers=None, data_path=None, **kwargs):
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "application/json"},
            content=b'{"ok": true}',
        )

    resolved: list[tuple[str, str]] = []

    async def fake_resolved(host: str, url: str) -> None:
        resolved.append((host, url))

    monkeypatch.setattr("mnemosyne.http.browser_fetch_preferred", lambda _url: False)
    monkeypatch.setattr("mnemosyne.http.browser_fetch", fake_fetch)
    governor = _Governor()
    client = _client(handler, governor, on_access_resolved=fake_resolved)
    try:
        payload = await client.get_json("https://archives.example.org/api/search")
    finally:
        await client.aclose()

    assert payload == {"ok": True}
    assert len(calls) == 1
    assert governor.blocks == []
    assert resolved == [
        ("archives.example.org", "https://archives.example.org/api/search")
    ]


@pytest.mark.asyncio
async def test_unresolved_200_challenge_raises_a_dedicated_error(monkeypatch):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=b"<title>Just a moment...</title>",
            request=request,
        )

    async def fake_fetch(url, *, headers=None, data_path=None, **kwargs):
        return BrowserFetchResult(
            status_code=200,
            headers={"content-type": "text/html"},
            content=b"<title>Just a moment...</title>",
        )

    incidents: list[AccessIncident] = []

    async def fake_incident(incident: AccessIncident) -> None:
        incidents.append(incident)

    monkeypatch.setattr("mnemosyne.http.browser_fetch_preferred", lambda _url: False)
    monkeypatch.setattr("mnemosyne.http.browser_fetch", fake_fetch)
    governor = _Governor()
    client = _client(handler, governor, on_access_incident=fake_incident)
    try:
        with pytest.raises(ChallengeUnresolvedError):
            await client.get_json("https://archives.example.org/api/search")
    finally:
        await client.aclose()

    assert len(calls) == 1
    assert governor.blocks == ["archives.example.org"]
    assert len(incidents) == 1
    assert incidents[0].host == "archives.example.org"
    assert incidents[0].url == "https://archives.example.org/api/search"
    assert incidents[0].status_code == 200
    assert "challenge" in incidents[0].reason


@pytest.mark.asyncio
async def test_unresolved_challenge_calls_chrome_fallback_only_once(monkeypatch):
    browser_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<title>Just a moment...</title>",
            request=request,
        )

    async def fake_fetch(url, *, headers=None, data_path=None, **kwargs):
        browser_calls.append(url)
        return BrowserFetchResult(
            status_code=403,
            headers={"content-type": "text/html"},
            content=b"<title>Just a moment...</title>",
        )

    monkeypatch.setattr("mnemosyne.http.browser_fetch_preferred", lambda _url: False)
    monkeypatch.setattr("mnemosyne.http.browser_fetch", fake_fetch)
    client = _client(handler)
    try:
        with pytest.raises(ChallengeUnresolvedError):
            await client.get("https://archives.example.org/api/search")
    finally:
        await client.aclose()
    assert browser_calls == ["https://archives.example.org/api/search"]


@pytest.mark.asyncio
async def test_429_is_reported_and_retried():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    governor = _Governor()
    client = _client(handler, governor)
    try:
        payload = await client.get_json("https://rate.example.org/x")
    finally:
        await client.aclose()

    assert payload == {"ok": True}
    assert governor.blocks == ["rate.example.org"]
    assert governor.retry_afters == [0.0]
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_other_errors_do_not_reach_the_governor():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    governor = _Governor()
    client = _client(handler, governor)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.get("https://missing.example.org/x")
    finally:
        await client.aclose()

    assert governor.blocks == []
    assert governor.acquired == ["missing.example.org"]


@pytest.mark.asyncio
async def test_a_served_request_relaxes_the_domain_penalty():
    """AIMD: the success path must tell the governor to halve its pressure."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True}, request=request)

    governor = _Governor()
    client = _client(handler, governor)
    try:
        await client.get_json("https://ok.example.org/x")
    finally:
        await client.aclose()

    assert governor.successes == ["ok.example.org"]
