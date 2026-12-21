"""Single owner of the local Chrome/CDP session.

Some public institutions sit behind a bot filter that returns 403 to every
non-browser client, even from the same IP. The container already runs a real
Chrome (Xvfb + CDP) for the browser agent. On a 403 from an allow-listed host,
we open the host once in that Chrome, collect the cookies it obtained, and
replay them with the same User-Agent.

This is not a proxy or a mirror: the request still reaches the institution's
own server, from the same machine and the same address. The browser session is
the operator's own; no captcha is solved by the agent.

One Chrome means one CDP pilot at a time: every harvest takes the shared
activation lock (``data/.browser-cdp.lock``), so it can never open a tab while
the browser agent is working. A busy lock fails cleanly (``None``) and the
caller may retry later.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import json
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

import httpx

from mnemosyne.browser import cdp_url
from mnemosyne.logger import get_logger

log = get_logger("browser.session")

DEFAULT_HOSTS = ("gallica.bnf.fr",)
_COOKIE_TTL = float(os.environ.get("MNEMOSYNE_BROWSER_COOKIE_TTL", "900"))
_NEGATIVE_TTL = 120.0
_HARVEST_TIMEOUT = 12.0
_LOAD_SETTLE = 4.0
_LOCK_FILENAME = ".browser-cdp.lock"
LOCK_POLL_S = 0.05

T = TypeVar("T")


@dataclass(frozen=True)
class BrowserCookieSession:
    host: str
    user_agent: str
    cookies: dict[str, str]
    fetched_at: float

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{name}={value}" for name, value in self.cookies.items())

    def headers(self) -> dict[str, str]:
        return {"User-Agent": self.user_agent, "Cookie": self.cookie_header}


@dataclass(frozen=True)
class BrowserFetchResult:
    status_code: int
    headers: dict[str, str]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


_CHALLENGE_TITLE_MARKERS = (
    "just a moment",
    "vérification que vous n'êtes pas un robot",
    "vérification que vous n’êtes pas un robot",
    "verification que vous n'etes pas un robot",
    "verification that you are not a robot",
    "verification you are not a robot",
    "making sure you're not a bot",
    "making sure you are not a bot",
    "attention required! | cloudflare",
    "checking your browser",
)
#: Structural HTML markers: vendor-specific script/endpoint/DOM names.
_CHALLENGE_HTML_MARKERS = (
    "/.within.website/x/cmd/anubis",
    "anubis_challenge",
    "anubis-auth",
    "techaro.lol-anubis",
    "cf-chl-",
    "cf_chl_opt",
    "cf_chl_",
    "challenge-platform",
    "cf-turnstile",
    "challenges.cloudflare.com/turnstile",
)
#: Short-page text fallback only (interstitials, never long articles).
_CHALLENGE_BODY_MARKERS = (
    "vérification que vous n'êtes pas un robot",
    "vérification que vous n’êtes pas un robot",
    "verification que vous n'etes pas un robot",
    "verification that you are not a robot",
    "verification you are not a robot",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "this website requires js enabled and cookies",
    "making sure you're not a bot",
    "making sure you are not a bot",
)


def _html_title(text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", text or "", re.I | re.S)
    if not match:
        return ""
    return " ".join(match.group(1).split())


def is_challenge_text(text: str, title: str = "") -> bool:
    """True for a JS anti-bot interstitial (Anubis, Cloudflare, Turnstile…).

    Structured markers (titles, vendor scripts/endpoints) are checked first;
    the plain-text fallback only applies to short interstitials so a long
    article mentioning "just a moment" cannot be misclassified.
    """
    body = (text or "").lower()
    head = (title or _html_title(text or "") or "").lower()
    if head and any(marker in head for marker in _CHALLENGE_TITLE_MARKERS):
        return True
    if any(marker in body for marker in _CHALLENGE_HTML_MARKERS):
        return True
    if len(body.strip()) < 8000:
        if any(marker in body for marker in _CHALLENGE_BODY_MARKERS):
            return True
        if re.search(
            r"window\.location\.href\s*=\s*['\"]/?redirect_[a-z0-9_=-]+",
            body,
        ):
            return True
        if "anubis" in body and any(
            word in body for word in ("challenge", "bot", "proof", "vérif", "verif")
        ):
            return True
        if "turnstile" in body and any(
            word in body
            for word in ("challenge", "bot", "verify", "vérif", "verif", "checking")
        ):
            return True
        if "captcha" in body and any(
            word in body
            for word in ("challenge", "robot", "human", "verify", "vérif", "verif")
        ):
            return True
    return False


def _challenge_headers(
    status_code: int, headers: dict[str, str] | None
) -> bool:
    if status_code not in (200, 403, 503):
        return False
    for key, value in (headers or {}).items():
        if str(key).lower() == "cf-mitigated" and "challenge" in str(value).lower():
            return True
    return False


def is_challenge_payload(
    status_code: int,
    headers: dict[str, str] | None,
    body: bytes | str,
    *,
    title: str = "",
) -> bool:
    if status_code not in (200, 403, 503):
        return False
    if _challenge_headers(status_code, headers):
        return True
    content_type = ""
    for key, value in (headers or {}).items():
        if str(key).lower() == "content-type":
            content_type = str(value).lower()
            break
    if content_type and any(
        content_type.startswith(prefix)
        for prefix in ("image/", "audio/", "video/", "font/", "application/octet")
    ):
        return False
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace")
    else:
        text = str(body or "")
    return is_challenge_text(text, title)


def is_challenge_response(response: Any) -> bool:
    """Detect a JS challenge served as a normal HTTP 200 (or 403/503) response."""
    status = getattr(response, "status_code", None)
    if not isinstance(status, int):
        return False
    headers = getattr(response, "headers", None) or {}
    try:
        clean_headers = {
            str(key).lower(): str(value) for key, value in dict(headers).items()
        }
    except Exception:  # noqa: BLE001 - exotic response headers
        clean_headers = {}
    body = getattr(response, "content", None)
    if body is None:
        body = getattr(response, "text", "") or ""
    return is_challenge_payload(status, clean_headers, body)


#: host -> (expiry on the monotonic clock, session or None for a negative hit)
_CACHE: dict[str, tuple[float, BrowserCookieSession | None]] = {}
#: host -> in-flight harvest so concurrent 403 retries share one CDP trip
_IN_FLIGHT: dict[str, asyncio.Task[BrowserCookieSession | None]] = {}
#: host -> expiry of a Chrome-page fetch preference after a persistent challenge
_BROWSER_ONLY: dict[str, float] = {}
_FETCH_LOCKS: dict[str, asyncio.Lock] = {}



def enabled() -> bool:
    raw = os.environ.get("MNEMOSYNE_BROWSER_COOKIES", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def allowed_hosts() -> tuple[str, ...]:
    raw = os.environ.get("MNEMOSYNE_BROWSER_COOKIE_HOSTS")
    if raw is None:
        return DEFAULT_HOSTS
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


def _normalise_host(url_or_host: str) -> str:
    value = (url_or_host or "").strip().lower()
    if "://" in value:
        try:
            value = httpx.URL(value).host or ""
        except (httpx.InvalidURL, ValueError):
            return ""
    return value.rstrip(".")


def host_allowed(url_or_host: str) -> bool:
    host = _normalise_host(url_or_host)
    if not host:
        return False
    return any(
        host == allowed or host.endswith("." + allowed) for allowed in allowed_hosts()
    )


def clear() -> None:
    _CACHE.clear()
    _BROWSER_ONLY.clear()


def invalidate(url_or_host: str) -> None:
    """Forget the cached browser session for this URL or host."""
    host = _normalise_host(url_or_host)
    if host:
        _CACHE.pop(host, None)


def _default_data_path() -> Path:
    raw = os.environ.get("MNEMOSYNE_DATA_DIR")
    if raw:
        return Path(raw)
    try:
        from mnemosyne.config import get_config

        return Path(get_config().data_path)
    except Exception:  # noqa: BLE001 - keep the lock working outside the app
        return Path("data")


def _lock_path(data_path: str | Path | None = None) -> Path:
    base = Path(data_path) if data_path is not None else _default_data_path()
    return base / _LOCK_FILENAME


@contextlib.asynccontextmanager
async def cdp_activation_lock(
    data_path: str | Path | None = None,
    *,
    timeout_s: float | None = 5.0,
) -> AsyncIterator[Path]:
    """Cross-process exclusive CDP lock stored under the data directory.

    Non-blocking ``flock`` attempts in a short async loop. Raises ``TimeoutError``
    when the lock cannot be taken within ``timeout_s`` (``None`` waits forever).
    """
    path = _lock_path(data_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    acquired = False
    try:
        deadline = None if timeout_s is None else time.monotonic() + max(0.0, timeout_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError(f"CDP activation lock busy: {path}") from None
                await asyncio.sleep(LOCK_POLL_S)
        yield path
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


async def cdp_ready(timeout_s: float = 3.0) -> bool:
    """True when the local Chrome DevTools endpoint answers /json/version."""
    try:
        async with httpx.AsyncClient(timeout=timeout_s, trust_env=False) as http:
            response = await http.get(cdp_url().rstrip("/") + "/json/version")
        return response.status_code == 200
    except Exception:  # noqa: BLE001 - readiness is a boolean, never an exception
        return False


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


async def _cdp_json(client: httpx.AsyncClient, method: str, path: str) -> Any:
    response = await client.request(method, cdp_url().rstrip("/") + path)
    response.raise_for_status()
    return response.json()


def _same_host(href: str, host: str) -> bool:
    try:
        parsed = httpx.URL(href)
    except (httpx.InvalidURL, ValueError):
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    target = host.lower().rstrip(".")
    actual = (parsed.host or "").lower().rstrip(".")
    if actual == target:
        return True
    return actual == f"www.{target}" or target == f"www.{actual}"


def _page_info_ready(info: dict[str, Any], host: str) -> bool:
    """True once the target page finished loading and is not a challenge."""
    if info.get("state") != "complete":
        return False
    href = str(info.get("href") or "")
    if not _same_host(href, host):
        return False
    title = str(info.get("title") or "")
    text = str(info.get("text") or "")
    return not is_challenge_text(text, title)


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


async def _harvest(host: str) -> BrowserCookieSession | None:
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
        return BrowserCookieSession(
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


async def _harvest_session(
    host: str,
    *,
    force: bool,
    lease_timeout_s: float,
    data_path: str | Path | None,
) -> BrowserCookieSession | None:
    try:
        async with cdp_activation_lock(data_path, timeout_s=lease_timeout_s):
            now = time.monotonic()
            cached = _CACHE.get(host)
            if cached and not force and cached[0] > now:
                return cached[1]
            if not await cdp_ready():
                _CACHE[host] = (time.monotonic() + _NEGATIVE_TTL, None)
                return None
            session = await _harvest(host)
            now = time.monotonic()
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
    except TimeoutError:
        log.debug("browser cookie harvest for %s skipped: CDP lock busy", host)
        return None
    except OSError as exc:
        log.debug("browser cookie harvest for %s skipped: lock unavailable (%s)", host, exc)
        return None


def _forget_harvest(host: str, task: asyncio.Task[BrowserCookieSession | None]) -> None:
    if _IN_FLIGHT.get(host) is task:
        _IN_FLIGHT.pop(host, None)
    if not task.cancelled():
        with contextlib.suppress(Exception):
            task.exception()


async def cookies_for(
    url: str,
    *,
    force: bool = False,
    lease_timeout_s: float = 0.5,
    data_path: str | Path | None = None,
) -> BrowserCookieSession | None:
    """Return a cached or freshly harvested Chrome session for this URL's host.

    Concurrent callers for the same host share one in-flight harvest instead
    of fighting over the CDP lock (the losers used to return 403 immediately
    and poison the governor's cooldown for everyone). Busy CDP lock => ``None``
    without touching CDP and without caching a negative hit.
    """
    if not enabled() or not host_allowed(url):
        return None
    host = _normalise_host(url)
    if not host:
        return None

    now = time.monotonic()
    cached = _CACHE.get(host)
    if cached and not force and cached[0] > now:
        return cached[1]

    task = _IN_FLIGHT.get(host)
    if task is not None and task.done():
        _IN_FLIGHT.pop(host, None)
        task = None
    if task is None:
        task = asyncio.create_task(
            _harvest_session(
                host,
                force=force,
                lease_timeout_s=lease_timeout_s,
                data_path=data_path,
            )
        )
        _IN_FLIGHT[host] = task
        task.add_done_callback(lambda done, h=host: _forget_harvest(h, done))
    return await asyncio.shield(task)


def browser_fetch_preferred(url_or_host: str) -> bool:
    """True when this host recently needed a real Chrome page after a challenge."""
    if not enabled():
        return False
    host = _normalise_host(url_or_host)
    if not host or not host_allowed(host):
        return False
    until = _BROWSER_ONLY.get(host)
    if until is None:
        return False
    if until <= time.monotonic():
        _BROWSER_ONLY.pop(host, None)
        return False
    return True


async def _browser_fetch_page(
    host: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_s: float = 20.0,
) -> BrowserFetchResult | None:
    base = cdp_url().rstrip("/")
    target_id: str | None = None
    ws: Any = None
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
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
            max_size=2**27,
        )
        sequence = 0

        async def call(
            method: str,
            params: dict[str, Any] | None = None,
            *,
            call_timeout: float | None = None,
        ) -> Any:
            nonlocal sequence
            sequence += 1
            want = sequence
            await ws.send(
                json.dumps({"id": want, "method": method, "params": params or {}})
            )
            budget = timeout_s if call_timeout is None else call_timeout
            deadline = time.monotonic() + budget
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(method)
                message = json.loads(await asyncio.wait_for(ws.recv(), timeout=left))
                if message.get("id") == want:
                    return message

        deadline = time.monotonic() + timeout_s

        def remaining() -> float:
            return max(0.0, deadline - time.monotonic())

        await call("Runtime.enable", call_timeout=5.0)

        async def page_state() -> dict[str, Any]:
            res = await call(
                "Runtime.evaluate",
                {
                    "expression": (
                        "JSON.stringify({state:document.readyState,"
                        "title:document.title,href:location.href,"
                        "text:(document.body?document.body.innerText:'').slice(0,2000)})"
                    ),
                    "returnByValue": True,
                },
                call_timeout=5.0,
            )
            raw_info = res.get("result", {}).get("result", {}).get("value")
            try:
                return json.loads(raw_info) if isinstance(raw_info, str) else {}
            except ValueError:
                return {}

        async def wait_until_ready(cap: float) -> None:
            until = time.monotonic() + min(cap, remaining())
            while time.monotonic() < until:
                if _page_info_ready(await page_state(), host):
                    break
                await asyncio.sleep(0.25)

        # Fetch from the page context: the request then uses Chrome's own TLS,
        # HTTP/2 fingerprint, cookies and clearance instead of httpx's.
        fetch_headers = {
            str(key): str(value)
            for key, value in (headers or {}).items()
            if str(key).lower()
            not in ("cookie", "user-agent", "host", "content-length", "origin")
        }
        headers_json = json.dumps(fetch_headers, ensure_ascii=False)
        url_json = json.dumps(url, ensure_ascii=False)
        expression = (
            "(async () => { try {"
            f" const r = await fetch({url_json}, {{credentials: 'include', "
            f"headers: {headers_json}}});"
            " const blob = await r.blob();"
            " const dataUrl = await new Promise((resolve, reject) => {"
            "   const fr = new FileReader();"
            "   fr.onload = () => resolve(fr.result);"
            "   fr.onerror = () => reject(fr.error);"
            "   fr.readAsDataURL(blob);"
            " });"
            " const rh = {};"
            " r.headers.forEach((v, k) => { rh[k] = v; });"
            " const body = (typeof dataUrl === 'string' && dataUrl.includes(','))"
            "   ? dataUrl.slice(dataUrl.indexOf(',') + 1) : '';"
            " return JSON.stringify({status: r.status, headers: rh, body: body});"
            " } catch (e) { return JSON.stringify({error: String(e)}); } })()"
        )

        async def fetch_from_page() -> BrowserFetchResult | None:
            res = await call(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "awaitPromise": True,
                    "returnByValue": True,
                },
                call_timeout=max(0.2, min(timeout_s, remaining())),
            )
            raw = res.get("result", {}).get("result", {}).get("value")
            if not isinstance(raw, str):
                log.debug("browser fetch for %s failed: no result", host)
                return None
            payload = json.loads(raw)
            if payload.get("error"):
                log.debug("browser fetch for %s failed: %s", host, payload["error"])
                return None
            content = base64.b64decode(payload.get("body") or "")
            # Chrome's fetch decodes Content-Encoding already; replaying the raw
            # header would make httpx try to gunzip plain bytes a second time.
            dropped = {
                "content-encoding",
                "content-length",
                "transfer-encoding",
                "connection",
            }
            return BrowserFetchResult(
                status_code=int(payload.get("status") or 0),
                headers={
                    str(key).lower(): str(value)
                    for key, value in (payload.get("headers") or {}).items()
                    if str(key).lower() not in dropped
                },
                content=content,
            )

        await wait_until_ready(10.0)
        result = await fetch_from_page()
        if result is None or not is_challenge_response(result):
            return result

        # A JS challenge can be served as HTTP 200. Navigate the tab to the
        # target URL so Chrome executes the challenge script, wait for it to
        # clear within the same overall budget, then retry the fetch.
        if remaining() > 0.25:
            await call(
                "Page.enable",
                call_timeout=max(0.2, min(5.0, remaining())),
            )
            await call(
                "Page.navigate",
                {"url": url},
                call_timeout=max(0.2, min(5.0, remaining())),
            )
            await wait_until_ready(timeout_s)
        return await fetch_from_page()
    except Exception as exc:  # noqa: BLE001 - best-effort browser fallback
        log.debug("browser fetch for %s unavailable: %s", host, exc)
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


async def browser_fetch(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data_path: str | Path | None = None,
    lease_timeout_s: float = 0.5,
    timeout_s: float = 20.0,
) -> BrowserFetchResult | None:
    """Fetch a URL from the local Chrome page context (same-origin fetch).

    Used after a plain 403 persists even with the harvested cookies (Cloudflare
    challenges a non-browser TLS fingerprint). Fetches to one host are
    serialised in-process; the shared CDP lock still protects the browser
    agent. A successful fetch marks the host Chrome-preferred for the cookie
    cache TTL so later requests do not repeat the doomed plain attempts.
    """
    if not enabled() or not host_allowed(url):
        return None
    host = _normalise_host(url)
    if not host:
        return None
    lock = _FETCH_LOCKS.setdefault(host, asyncio.Lock())
    async with lock:
        try:
            async with cdp_activation_lock(data_path, timeout_s=lease_timeout_s):
                if not await cdp_ready():
                    return None
                result = await _browser_fetch_page(
                    host, url, headers=headers, timeout_s=timeout_s
                )
                if (
                    result is not None
                    and result.status_code < 400
                    and not is_challenge_response(result)
                ):
                    _BROWSER_ONLY[host] = time.monotonic() + _COOKIE_TTL
                return result
        except TimeoutError:
            log.debug("browser fetch for %s skipped: CDP lock busy", host)
            return None
        except OSError as exc:
            log.debug(
                "browser fetch for %s skipped: lock unavailable (%s)", host, exc
            )
            return None


def _is_403_response(response: Any) -> bool:
    return getattr(response, "status_code", None) == 403


async def with_cookie_retry(
    url: str,
    request_fn: Callable[[BrowserCookieSession | None], Awaitable[T]],
    *,
    is_403: Callable[[T], bool] | None = None,
    retry_without_cookie: bool = False,
    data_path: str | Path | None = None,
) -> T:
    """Run ``request_fn(None)``, retrying once with a Chrome session on 403.

    The retry uses the same URL and the session's User-Agent/cookies. A second
    403 invalidates the cached session for this host. ``retry_without_cookie``
    lets callers that used to make one polite plain retry on 403 (imagecheck)
    keep that behaviour when no Chrome session is available.
    """
    check_403 = is_403 or _is_403_response
    response = await request_fn(None)
    if not check_403(response):
        return response
    if data_path is None:
        session = await cookies_for(url)
    else:
        session = await cookies_for(url, data_path=data_path)
    if session is None and not retry_without_cookie:
        return response
    retry = await request_fn(session)
    if session is not None and check_403(retry):
        invalidate(url)
    return retry
