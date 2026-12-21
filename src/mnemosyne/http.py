"""Async HTTP client with polite retries, backoff and governor pacing."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from mnemosyne.access import AccessIncident
from mnemosyne.browser.session import (
    BrowserFetchResult,
    browser_fetch,
    browser_fetch_preferred,
    is_challenge_response,
    with_cookie_retry,
)
from mnemosyne.logger import get_logger

if TYPE_CHECKING:
    from mnemosyne.reputation.governor import Governor

log = get_logger("http")

RETRY_STATUS = {429, 500, 502, 503, 504}


class ChallengeUnresolvedError(httpx.HTTPError):
    """A JS/anti-bot challenge page persisted after the Chrome fallback."""


def default_contact() -> str:
    return os.environ.get("MNEMOSYNE_CONTACT", "mnemosyne-agent (https://github.com/Antonio-Faure/mnemosyne)")


def domain_of(url: str) -> str:
    try:
        return httpx.URL(url).host or ""
    except Exception:
        return ""


class HttpClient:
    def __init__(
        self,
        contact: str | None = None,
        governor: Governor | None = None,
        timeout: float = 30.0,
        retries: int = 3,
        data_path: str | Path | None = None,
        on_access_incident: (
            Callable[[AccessIncident], Awaitable[Any]] | None
        ) = None,
        on_access_resolved: (
            Callable[[str, str], Awaitable[Any]] | None
        ) = None,
    ):
        self.contact = contact or default_contact()
        self.governor = governor
        self.retries = retries
        self.data_path = data_path
        self.on_access_incident = on_access_incident
        self.on_access_resolved = on_access_resolved
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": self.contact, "Accept-Language": "fr,en;q=0.8"},
        )

    async def __aenter__(self) -> HttpClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        merged = {"Accept": accept}
        if headers:
            merged.update(headers)
        domain = domain_of(url)
        target_url = str(httpx.URL(url, params=params)) if params else url
        last_exc: Exception | None = None

        async def _request(session):
            request_headers = dict(merged)
            if session is not None:
                request_headers.update(session.headers())
                log.info(
                    "HTTP 403 on %s: retrying with the local Chrome session",
                    domain,
                )
            return await self._client.get(url, params=params, headers=request_headers)

        for attempt in range(self.retries + 1):
            # Pace once per logical attempt: the browser-cookie retry replays
            # the same request and must not re-enter the governor's cooldown.
            if self.governor is not None:
                await self.governor.acquire(domain)
            # A browser-only filter (e.g. Gallica's Cloudflare WAF) refuses the
            # plain client even from the same IP. Once the host has required a
            # real Chrome page, use it directly; otherwise retry on 403 with
            # the local Chrome's cookies, then with its page context.
            resp: httpx.Response | None = None
            used_browser = False
            if browser_fetch_preferred(url):
                fetched = await browser_fetch(
                    target_url, headers=merged, data_path=self.data_path
                )
                if fetched is not None:
                    resp = _response_from_fetch(target_url, fetched)
                    used_browser = True
            if resp is None:
                try:
                    if self.data_path is None:
                        resp = await with_cookie_retry(url, _request)
                    else:
                        resp = await with_cookie_retry(
                            url, _request, data_path=self.data_path
                        )
                except httpx.HTTPError as exc:  # network error
                    last_exc = exc
                    await self._backoff(attempt)
                    continue

            # A 403 or an HTTP-200 JS challenge (Anubis, Cloudflare…) gets one
            # local-Chrome attempt per logical request. Never call it twice.
            if (
                resp.status_code == 403
                or is_challenge_response(resp)
            ) and not used_browser:
                fetched = await browser_fetch(
                    target_url, headers=merged, data_path=self.data_path
                )
                if fetched is not None and (
                    resp.status_code == 403
                    or not is_challenge_response(fetched)
                ):
                    log.info(
                        "HTTP %s on %s: fetched through the local Chrome page",
                        resp.status_code,
                        domain,
                    )
                    resp = _response_from_fetch(target_url, fetched)
                    used_browser = True
            if is_challenge_response(resp):
                reason = (
                    f"HTTP {resp.status_code} — challenge anti-bot non résolu après "
                    "le fallback Chrome local"
                )
                if self.on_access_incident is not None:
                    try:
                        await self.on_access_incident(
                            AccessIncident(
                                host=domain,
                                url=target_url,
                                reason=reason,
                                status_code=resp.status_code,
                            )
                        )
                    except Exception as exc:  # noqa: BLE001 - incident reporting too
                        log.warning("access incident callback failed on %s: %s", domain, exc)
                else:
                    log.warning("access incident on %s: %s", domain, reason)
                if self.governor is not None:
                    await self.governor.report_block(domain)
                raise ChallengeUnresolvedError(
                    f"challenge anti-bot non résolu sur {domain}"
                )

            # 403 is not retried (an explicit denial is not transient), but the
            # governor must still learn about the block: it is reported *before*
            # the retry branch, otherwise the `(403, 429)` test below is dead.
            retry_after = _retry_after(resp)
            if resp.status_code in (403, 429) and self.governor is not None:
                await self.governor.report_block(domain, retry_after)

            if resp.status_code in RETRY_STATUS:
                log.debug("HTTP %s on %s (attempt %d)", resp.status_code, domain, attempt + 1)
                await self._backoff(attempt, retry_after)
                last_exc = httpx.HTTPStatusError(
                    f"status {resp.status_code}", request=resp.request, response=resp
                )
                continue

            resp.raise_for_status()
            if self.governor is not None:
                # the host is answering: relax its own penalty (AIMD recovery)
                self.governor.report_success(domain)
            if self.on_access_resolved is not None:
                try:
                    await self.on_access_resolved(domain, target_url)
                except Exception as exc:  # noqa: BLE001 - resolution is best-effort
                    log.warning("access resolution callback failed on %s: %s", domain, exc)
            return resp

        raise last_exc or RuntimeError(f"GET failed: {url}")

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = await self.get(url, accept="application/json", **kwargs)
        return resp.json()

    async def get_bytes(self, url: str, **kwargs: Any) -> bytes:
        resp = await self.get(url, accept="image/*, */*;q=0.5", **kwargs)
        return resp.content

    async def _backoff(self, attempt: int, retry_after: float | None = None) -> None:
        if attempt >= self.retries:
            return
        delay = retry_after if retry_after is not None else min(2.0 * (attempt + 1), 15.0)
        await asyncio.sleep(min(delay, 30.0))


def _response_from_fetch(url: str, result: BrowserFetchResult) -> httpx.Response:
    return httpx.Response(
        status_code=result.status_code,
        headers=result.headers,
        content=result.content,
        request=httpx.Request("GET", url),
    )


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None
