"""Reuse the local Chrome session when a host refuses a plain HTTP client.

Some public institutions sit behind a bot filter that returns 403 to every
non-browser client, even from the same IP. The container already runs a real
Chrome (Xvfb + CDP) for the browser agent. On a 403 from an allow-listed host,
we open the host once in that Chrome, collect the cookies it obtained, and
replay them with the same User-Agent.

This is not a proxy or a mirror: the request still reaches the institution's
own server, from the same machine and the same address. The browser session is
the operator's own; no captcha is solved by the agent.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from mnemosyne.browser import cdp_url
from mnemosyne.logger import get_logger

log = get_logger("browser.cookies")

DEFAULT_HOSTS = ("gallica.bnf.fr",)
_COOKIE_TTL = float(os.environ.get("MNEMOSYNE_BROWSER_COOKIE_TTL", "900"))
_NEGATIVE_TTL = 120.0
_HARVEST_TIMEOUT = 12.0
_LOAD_SETTLE = 4.0


@dataclass(frozen=True)
class BrowserSession:
    host: str
    user_agent: str
    cookies: dict[str, str]
    fetched_at: float

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{name}={value}" for name, value in self.cookies.items())

    def headers(self) -> dict[str, str]:
        return {"User-Agent": self.user_agent, "Cookie": self.cookie_header}


#: host -> (expiry on the monotonic clock, session or None for a negative hit)
_CACHE: dict[str, tuple[float, BrowserSession | None]] = {}


def enabled() -> bool:
    raw = os.environ.get("MNEMOSYNE_BROWSER_COOKIES", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def allowed_hosts() -> tuple[str, ...]:
    raw = os.environ.get("MNEMOSYNE_BROWSER_COOKIE_HOSTS")
    if raw is None:
        return DEFAULT_HOSTS
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


def host_allowed(url_or_host: str) -> bool:
    value = (url_or_host or "").strip().lower()
    if "://" in value:
        try:
            value = httpx.URL(value).host or ""
        except (httpx.InvalidURL, ValueError):
            return False
    host = value.rstrip(".")
    if not host:
        return False
    return any(host == allowed or host.endswith("." + allowed) for allowed in allowed_hosts())


def clear() -> None:
    _CACHE.clear()


def _domain_matches(cookie_domain: str, host: str) -> bool:
    domain = (cookie_domain or "").lstrip(".").lower()
    return bool(domain) and (host == domain or host.endswith("." + domain))


def _select_cookies(raw: list[dict[str, Any]], host: str) -> dict[str, str]:
    now = time.time()
    selected: dict[str, str] = {}
    for cookie in raw:
        if not _domain_matches(str(cookie.get("domain") or ""), host):
            continue
        value = cookie.get("value")
        if value is None:
            continue
        expires = cookie.get("expires")
        if isinstance(expires, (int, float)) and 0 < expires < now:
            continue
        selected[str(cookie.get("name") or "")] = str(value)
    selected.pop("", None)
    return selected


async def _cdp_json(
    client: httpx.AsyncClient, method: str, path: str
) -> Any:
    response = await client.request(method, cdp_url().rstrip("/") + path)
    response.raise_for_status()
    return response.json()


async def _wait_for_load(ws: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            message = json.loads(await asyncio.wait_for(ws.recv(), timeout=1.0))
        except TimeoutError:
            continue
        if message.get("method") == "Page.loadEventFired":
            return True
    return False


async def _harvest(host: str) -> BrowserSession | None:
    """Open https://host/ in the local Chrome and return its cookies."""
    base = cdp_url().rstrip("/")
    target_id: str | None = None
    ws: Any = None
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
            version = await _cdp_json(http, "GET", "/json/version")
            user_agent = str(version.get("User-Agent") or "")
            target = await _cdp_json(
                http,
                "PUT",
                "/json/new?" + quote(f"https://{host}/", safe=""),
            )
        target_id = target.get("id")
        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            return None

        import websockets

        ws = await websockets.connect(
            ws_url,
            open_timeout=5.0,
            close_timeout=2.0,
            max_size=2**24,
        )
        sequence = 0

        async def call(method: str, params: dict[str, Any] | None = None) -> Any:
            nonlocal sequence
            sequence += 1
            await ws.send(
                json.dumps({"id": sequence, "method": method, "params": params or {}})
            )
            while True:
                message = json.loads(
                    await asyncio.wait_for(ws.recv(), timeout=_HARVEST_TIMEOUT)
                )
                if message.get("id") == sequence:
                    return message

        await call("Network.enable")
        await call("Page.enable")
        await call("Page.navigate", {"url": f"https://{host}/"})
        await _wait_for_load(ws, _HARVEST_TIMEOUT)
        # Cloudflare may serve a JS challenge first; let it finish and set the
        # clearance cookie before reading the jar.
        await asyncio.sleep(_LOAD_SETTLE)
        response = await call("Network.getAllCookies")
        cookies = _select_cookies(response.get("result", {}).get("cookies", []), host)
        if not cookies:
            log.debug("no browser cookie obtained for %s", host)
            return None
        return BrowserSession(
            host=host,
            user_agent=user_agent,
            cookies=cookies,
            fetched_at=time.time(),
        )
    except Exception as exc:  # noqa: BLE001 - the fallback is best-effort
        log.debug("browser session for %s unavailable: %s", host, exc)
        return None
    finally:
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        if target_id:
            try:
                async with httpx.AsyncClient(timeout=3.0, trust_env=False) as http:
                    await http.request("DELETE", base + "/json/close/" + target_id)
            except Exception:  # noqa: BLE001
                pass


async def session_for(url: str, *, force: bool = False) -> BrowserSession | None:
    """Return a cached or freshly harvested Chrome session for this URL's host."""
    if not enabled() or not host_allowed(url):
        return None
    try:
        host = (httpx.URL(url).host or "").lower()
    except (httpx.InvalidURL, ValueError):
        return None
    if not host:
        return None

    now = time.monotonic()
    cached = _CACHE.get(host)
    if cached and not force and cached[0] > now:
        return cached[1]

    session = await _harvest(host)
    _CACHE[host] = (
        now + (_COOKIE_TTL if session is not None else _NEGATIVE_TTL),
        session,
    )
    if session is not None:
        log.info(
            "browser session for %s: %d cookie(s), UA %s",
            host,
            len(session.cookies),
            session.user_agent.split(" ", 1)[0],
        )
    return session
