"""TinyFish retrieval clients (TinySearch + TinyFetch).

TinyFish is a **retrieval** layer, not a decision model: it returns ranked web
results and clean page text. The resolver still decides what to do with them.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any

import httpx

from mnemosyne.logger import get_logger

log = get_logger("resolver.websearch")

TINYSEARCH_URL = "https://api.search.tinyfish.ai"
TINYFETCH_URL = "https://api.fetch.tinyfish.ai"
_RETRY_STATUS = {429, 500, 502, 503, 504}


class TinyFishError(RuntimeError):
    """TinyFish refused or failed; callers fall back to Bing/plain fetch."""


def resolve_tinyfish_key(vault_get=None) -> str | None:
    """TinyFish key from env (upper or lower case), then the vault."""
    for name in ("TINYFISH_API_KEY", "tinyfish_api_key"):
        key = os.environ.get(name)
        if key:
            return key
    if vault_get is not None:
        stored = vault_get("tinyfish_api_key")
        if stored:
            return str(stored)
    return None


async def tiny_search(
    query: str,
    *,
    key: str,
    limit: int = 10,
    language: str = "fr",
    location: str = "FR",
    purpose: str | None = None,
    timeout: float = 25.0,
) -> list[dict[str, str]]:
    """Structured web results, normalised to the {title,url,snippet} shape."""
    if not key:
        raise TinyFishError("clé TinyFish absente")
    params: dict[str, Any] = {
        "query": query,
        "language": language,
        "location": location,
    }
    if purpose:
        params["purpose"] = purpose[:2000]
    data = await _request_json(
        "search",
        method="GET",
        url=TINYSEARCH_URL,
        params=params,
        key=key,
        timeout=timeout,
    )
    results = data.get("results")
    if not isinstance(results, list):
        raise TinyFishError("TinySearch : réponse sans `results`")
    rows: list[dict[str, str]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        rows.append(
            {
                "title": " ".join(str(item.get("title") or "").split())[:300],
                "url": url,
                "snippet": " ".join(str(item.get("snippet") or "").split())[:1200],
                "site_name": str(item.get("site_name") or "").strip(),
            }
        )
        if len(rows) >= max(1, int(limit)):
            break
    return rows


@dataclass(frozen=True)
class FetchedPage:
    url: str
    final_url: str
    title: str
    description: str
    text: str


async def tiny_fetch(
    urls: list[str],
    *,
    key: str,
    purpose: str | None = None,
    timeout: float = 30.0,
    max_chars: int = 2500,
) -> dict[str, FetchedPage]:
    """Fetch up to 10 URLs and return clean markdown, keyed by original URL."""
    if not key:
        raise TinyFishError("clé TinyFish absente")
    unique = [url for url in dict.fromkeys(urls) if url.startswith(("http://", "https://"))]
    if not unique:
        return {}
    payload: dict[str, Any] = {"urls": unique[:10], "format": "markdown"}
    if purpose:
        payload["purpose"] = purpose[:2000]
    data = await _request_json(
        "fetch",
        method="POST",
        url=TINYFETCH_URL,
        json=payload,
        key=key,
        timeout=timeout,
    )
    results = data.get("results")
    if not isinstance(results, list):
        raise TinyFishError("TinyFetch : réponse sans `results`")
    pages: dict[str, FetchedPage] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        text = str(item.get("text") or "").strip()
        if not url or not text:
            continue
        pages[url] = FetchedPage(
            url=url,
            final_url=str(item.get("final_url") or url),
            title=" ".join(str(item.get("title") or "").split())[:300],
            description=" ".join(str(item.get("description") or "").split())[:500],
            text=text[:max_chars],
        )
    return pages


async def _request_json(
    label: str,
    *,
    method: str,
    url: str,
    key: str,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    timeout: float,
) -> dict[str, Any]:
    headers = {
        "X-API-Key": key,
        "Accept": "application/json",
        "User-Agent": (
            "mnemosyne-agent/0.1 "
            "(+https://github.com/Antonio-Faure/mnemosyne)"
        ),
    }
    last_error: str | None = None
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        for attempt in range(3):
            try:
                response = await client.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.HTTPError as exc:
                last_error = str(exc) or type(exc).__name__
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise TinyFishError(f"TinyFish {label} injoignable : {last_error}") from exc
            if response.status_code in _RETRY_STATUS and attempt < 2:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            if response.status_code >= 400:
                detail = (response.text or "")[:300]
                raise TinyFishError(
                    f"TinyFish {label} HTTP {response.status_code} : {detail}"
                )
            try:
                data = response.json()
            except ValueError as exc:
                raise TinyFishError(
                    f"TinyFish {label} : réponse JSON invalide"
                ) from exc
            if not isinstance(data, dict):
                raise TinyFishError(f"TinyFish {label} : réponse inattendue")
            return data
    raise TinyFishError(f"TinyFish {label} : {last_error or 'échec inconnu'}")
