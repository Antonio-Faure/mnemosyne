"""Engine: wires catalog, connectors, governor and store together.

Shared by the CLI, the aggregation API and the heartbeat.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal

from mnemosyne.access import AccessIncidentService, access_scope
from mnemosyne.catalog import Catalog
from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.http import HttpClient, domain_of
from mnemosyne.logger import get_logger
from mnemosyne.models import Asset, SourceDescriptor, SourceState
from mnemosyne.normalize import DedupIndex, dedup_across_sources, normalize
from mnemosyne.notify import Notifier
from mnemosyne.reputation import Governor, GovernorBlocked
from mnemosyne.secrets import export_vault_secrets
from mnemosyne.source_flags import active_flags, active_source_ids, flag_summary
from mnemosyne.sources import build_connector

log = get_logger("engine")

#: A single provider must not hold an entire catalog search hostage: connectors
#: page through APIs (10 s pacing, 30 s HTTP timeout, 3 retries) and one dead
#: host would otherwise stall every caller — the resolver included.
SOURCE_SEARCH_TIMEOUT_S = 60.0

SearchStatus = Literal["ok", "empty", "error", "blocked", "skipped", "timeout"]


@dataclass
class SourceSearchStatus:
    source_id: str
    status: SearchStatus
    error: str | None = None
    asset_count: int = 0


@dataclass
class SearchReport:
    assets: list[Asset]
    sources: list[SourceSearchStatus]


SEARCH_ERROR_MAX_CHARS = 300
_URL_QUERY_RE = re.compile(r"((?:https?|ftp)://[^\s?'\"<>)]+)\?[^\s'\"<>)]*")
_SECRET_PARAM_RE = re.compile(
    r"(?i)\b(api[_-]?key|wskey|apikey|key|token|access[_-]?token|secret|password)"
    r"=([^&\s'\"<>)]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)([^\s'\"<>)]+)")


def _known_secret_values() -> list[str]:
    values: set[str] = set()
    for name, value in os.environ.items():
        upper = name.upper()
        if not any(marker in upper for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
            continue
        cleaned = value.strip()
        if len(cleaned) >= 4:
            values.add(cleaned)
    return sorted(values, key=len, reverse=True)


def sanitize_search_error(error: BaseException | str) -> str:
    """Bound and redact a search error before it reaches status/tool output.

    Connector exceptions can embed request URLs with query-string API keys
    (Europeana ``wskey``, DPLA/Smithsonian ``api_key``) and arbitrary server
    text. Keep the useful status/domain summary, strip query strings, redact
    known secret env values, and truncate to a few hundred characters.
    """
    text = " ".join(str(error).split())
    text = _URL_QUERY_RE.sub(r"\1", text)
    for secret in _known_secret_values():
        text = text.replace(secret, "<redacted>")
    text = _SECRET_PARAM_RE.sub(r"\1=<redacted>", text)
    text = _BEARER_RE.sub(r"\1<redacted>", text)
    if len(text) > SEARCH_ERROR_MAX_CHARS:
        text = text[: SEARCH_ERROR_MAX_CHARS - 1].rstrip() + "…"
    return text or "erreur inconnue"


def _is_permanent_failure(exc: Exception) -> bool:
    """Auth/config errors are real immediately; network/anti-bot errors get a retry."""
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "clé api absente",
            "api key",
            "unauthorized",
            "401",
            "invalid token",
        )
    )


class Engine:
    def __init__(self, config: Config):
        self.config = config
        self.db = Database(config.db_file())
        self.catalog = Catalog(config.sources_path, self.db)
        export_vault_secrets(config.vault_file, self.catalog.list())
        self.governor = Governor(config.reputation, self.db)
        self.access_incidents = AccessIncidentService(
            self.db, Notifier(config.notify.telegram)
        )
        self.http = HttpClient(
            governor=self.governor,
            contact=None,
            data_path=config.data_path,
            on_access_incident=self.access_incidents.report,
            on_access_resolved=self.access_incidents.resolved,
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    # ── search ───────────────────────────────────────────────────────────
    async def search(
        self,
        query: str,
        source_ids: list[str] | None = None,
        limit: int = 20,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> list[Asset]:
        report = await self.search_report(
            query,
            source_ids=source_ids,
            limit=limit,
            date_from=date_from,
            date_to=date_to,
        )
        return report.assets

    async def search_report(
        self,
        query: str,
        source_ids: list[str] | None = None,
        limit: int = 20,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> SearchReport:
        flags = active_flags()
        descriptors_by_id = {d.id: d for d in self.catalog.list()}
        outcomes: dict[str, tuple[list[Asset], SourceSearchStatus]] = {}
        ordered_ids: list[str] = []
        targets: list[SourceDescriptor] = []

        if source_ids is None:
            for descriptor in self.catalog.list():
                if not descriptor.enabled or descriptor.id in flags:
                    continue
                ordered_ids.append(descriptor.id)
                targets.append(descriptor)
        else:
            seen: set[str] = set()
            for source_id in source_ids:
                if source_id in seen:
                    continue
                seen.add(source_id)
                ordered_ids.append(source_id)
                descriptor = descriptors_by_id.get(source_id)
                if descriptor is None:
                    outcomes[source_id] = (
                        [],
                        SourceSearchStatus(
                            source_id, "skipped", error="source inconnue"
                        ),
                    )
                elif not descriptor.enabled:
                    outcomes[source_id] = (
                        [],
                        SourceSearchStatus(
                            source_id, "skipped", error="source désactivée"
                        ),
                    )
                elif source_id in flags:
                    summary = flag_summary(source_id, flags[source_id])
                    reason = str(summary.get("reason") or "désactivation temporaire")
                    outcomes[source_id] = (
                        [],
                        SourceSearchStatus(
                            source_id,
                            "skipped",
                            error=f"pause temporaire : {reason}",
                        ),
                    )
                else:
                    targets.append(descriptor)

        if targets:
            if not self.governor.allowed("search"):
                log.warning(
                    "daily catalog-search cap reached (%d); no provider queried",
                    self.governor.cap("search") or 0,
                )
                for descriptor in targets:
                    outcomes[descriptor.id] = (
                        [],
                        SourceSearchStatus(
                            descriptor.id,
                            "blocked",
                            error=(
                                "plafond quotidien de recherches atteint "
                                f"({self.governor.cap('search') or 0})"
                            ),
                        ),
                    )
            else:
                results = await asyncio.gather(
                    *(
                        self._search_one_report(
                            descriptor,
                            query,
                            limit,
                            date_from=date_from,
                            date_to=date_to,
                        )
                        for descriptor in targets
                    ),
                    return_exceptions=True,
                )
                for descriptor, result in zip(targets, results, strict=True):
                    if isinstance(result, BaseException):
                        log.debug("source search failed: %s", result)
                        outcomes[descriptor.id] = (
                            [],
                            SourceSearchStatus(
                                descriptor.id,
                                "error",
                                error=sanitize_search_error(result),
                            ),
                        )
                    else:
                        outcomes[descriptor.id] = result

        merged: list[Asset] = []
        statuses: list[SourceSearchStatus] = []
        for source_id in ordered_ids:
            assets, status = outcomes[source_id]
            merged.extend(assets)
            statuses.append(status)
        # a work aggregated by several providers (Europeana/DPLA/Commons…) is
        # one record: collapse identical title+creator across sources
        return SearchReport(
            assets=dedup_across_sources(normalize(merged)),
            sources=statuses,
        )

    async def search_stream(
        self,
        query: str,
        source_ids: list[str] | None = None,
        limit: int = 60,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
        deadline_s: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Query sources in parallel and yield each batch as soon as it arrives.

        Slow or dead sources are cancelled at the deadline and reported in the
        final ``done`` event; they never hold the other sources hostage.
        """
        started = time.monotonic()

        def elapsed_ms() -> int:
            return int((time.monotonic() - started) * 1000)

        if deadline_s is None:
            deadline_s = self.config.api.search_deadline_s
        deadline = started + max(0.0, deadline_s)

        blocked = active_source_ids()
        descriptors = sorted(
            (
                d
                for d in self.catalog.list()
                if d.enabled
                and d.id not in blocked
                and (source_ids is None or d.id in source_ids)
            ),
            key=lambda d: (-d.priority, d.id),
        )
        if not descriptors:
            yield {
                "type": "done",
                "assets": [],
                "timed_out_sources": [],
                "elapsed_ms": elapsed_ms(),
            }
            return

        per_source = (
            limit
            if len(descriptors) == 1
            else min(limit, self.config.api.search_per_source_limit)
        )
        tasks: dict[asyncio.Task[list[Asset]], SourceDescriptor] = {
            asyncio.create_task(
                self._search_one(
                    d,
                    query,
                    per_source,
                    date_from=date_from,
                    date_to=date_to,
                )
            ): d
            for d in descriptors
        }
        pending: set[asyncio.Task[list[Asset]]] = set(tasks)
        seen_ids: set[str] = set()
        accumulated: list[Asset] = []
        timed_out_sources: list[str] = []

        try:
            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(
                    pending,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    break
                for task in tasks:
                    if task not in done:
                        continue
                    descriptor = tasks[task]
                    if task.cancelled():
                        timed_out_sources.append(descriptor.id)
                        continue
                    exc = task.exception()
                    if exc is not None:
                        log.debug("source search failed: %s", exc)
                        continue
                    fresh = [
                        asset
                        for asset in normalize(task.result() or [])
                        if asset.id not in seen_ids
                    ][:per_source]
                    seen_ids.update(asset.id for asset in fresh)
                    accumulated.extend(fresh)
                    yield {
                        "type": "batch",
                        "source_id": descriptor.id,
                        "assets": fresh,
                        "elapsed_ms": elapsed_ms(),
                    }

            if pending:
                expired = [task for task in tasks if task in pending]
                for task in expired:
                    task.cancel()
                await asyncio.gather(*expired, return_exceptions=True)
                timed_out_sources.extend(tasks[task].id for task in expired)
                pending.clear()
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        yield {
            "type": "done",
            "assets": accumulated,
            "timed_out_sources": timed_out_sources,
            "elapsed_ms": elapsed_ms(),
        }

    async def _search_one(
        self,
        descriptor: SourceDescriptor,
        query: str,
        limit: int,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> list[Asset]:
        assets, _status = await self._search_one_report(
            descriptor,
            query,
            limit,
            date_from=date_from,
            date_to=date_to,
        )
        return assets

    async def _search_one_report(
        self,
        descriptor: SourceDescriptor,
        query: str,
        limit: int,
        *,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> tuple[list[Asset], SourceSearchStatus]:
        connector = build_connector(descriptor, self.http)
        if connector is None:
            log.debug(
                "no connector for %s (declared protocol=%s)",
                descriptor.id,
                descriptor.protocol,
            )
            return [], SourceSearchStatus(
                descriptor.id,
                "skipped",
                error=f"aucun connecteur (protocole {descriptor.protocol})",
            )
        if not self.governor.allowed("search"):
            # read-only query: it has its own daily budget. The per-domain
            # pacing is the politeness guard here.
            log.debug("search cap reached for today; skipping %s", descriptor.id)
            return [], SourceSearchStatus(
                descriptor.id,
                "blocked",
                error=(
                    "plafond quotidien de recherches atteint "
                    f"({self.governor.cap('search') or 0})"
                ),
            )
        rate = descriptor.rate_limit_per_s
        if rate and rate > 0 and self.governor is not None:
            # make the descriptor's declared politeness real (seconds per call)
            self.governor.set_domain_interval(domain_of(descriptor.base_url), 1.0 / float(rate))
        index = DedupIndex()
        try:
            with access_scope(source_id=descriptor.id):
                raw_assets = await asyncio.wait_for(
                    connector.search(
                        query,
                        limit=limit,
                        date_from=date_from,
                        date_to=date_to,
                    ),
                    timeout=SOURCE_SEARCH_TIMEOUT_S,
                )
        except TimeoutError:
            log.warning(
                "%s search timed out after %.0fs; skipping it",
                descriptor.id,
                SOURCE_SEARCH_TIMEOUT_S,
            )
            return [], SourceSearchStatus(
                descriptor.id,
                "timeout",
                error=f"délai dépassé ({SOURCE_SEARCH_TIMEOUT_S:.0f}s)",
            )
        except GovernorBlocked as exc:
            log.warning("%s: %s", descriptor.id, exc)
            return [], SourceSearchStatus(
                descriptor.id, "blocked", error=sanitize_search_error(exc)
            )
        except Exception as exc:  # noqa: BLE001 - one provider must not break the call
            log.warning("%s search error: %s", descriptor.id, exc)
            await self._degrade(
                descriptor.id,
                str(exc),
                permanent=_is_permanent_failure(exc),
            )
            return [], SourceSearchStatus(
                descriptor.id, "error", error=sanitize_search_error(exc)
            )
        self.governor.record("search")
        record = self.db.get_source(descriptor.id)
        if record and (
            record.get("state") != SourceState.CONNECTED.value
            or int(record.get("failure_count") or 0) > 0
        ):
            # A real successful search is stronger evidence than a failed
            # probe: clear a transient degraded state immediately.
            self.db.record_source_success(descriptor.id)
        raw = list(raw_assets or [])
        fresh = [a for a in normalize(raw) if not index.is_duplicate(a)]
        for a in fresh:
            index.add(a)
        status: SourceSearchStatus = SourceSearchStatus(
            descriptor.id,
            "ok" if fresh else "empty",
            asset_count=len(raw),
        )
        return fresh, status

    # ── verify ───────────────────────────────────────────────────────────
    async def verify(self, source_id: str) -> bool | None:
        """Check one source. None means the check was deferred by the governor."""
        descriptor = self.catalog.get(source_id)
        if descriptor is None:
            return False
        connector = build_connector(descriptor, self.http)
        if connector is None:
            return False
        last_error: Exception | str | None = None
        for attempt in range(2):
            try:
                ok = await connector.health()
            except GovernorBlocked as exc:
                # Local cooldown: not evidence about the source. Retry later.
                log.info("verify %s deferred: %s", source_id, exc)
                return None
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt == 0:
                    # Cloudflare/429/timeouts are often a one-shot glitch.
                    await asyncio.sleep(1.5)
                    continue
                threshold = 1 if _is_permanent_failure(exc) else 2
                self.db.record_source_failure(
                    source_id, sanitize_search_error(exc), threshold=threshold
                )
                return False
            if ok:
                self.db.record_source_success(source_id)
                return True
            last_error = "health check returned False"
            if attempt == 0:
                await asyncio.sleep(1.5)
        self.db.record_source_failure(
            source_id,
            sanitize_search_error(str(last_error or "health check failed")),
        )
        return False

    async def _degrade(
        self, source_id: str, error: str, *, permanent: bool = False
    ) -> None:
        try:
            self.db.record_source_failure(
                source_id,
                sanitize_search_error(error),
                threshold=1 if permanent else 2,
            )
        except Exception:  # noqa: BLE001
            pass

    # ── introspection ────────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        sources = []
        flags = active_flags()
        for record in self.db.list_sources():
            descriptor = record["descriptor"]
            source_id = str(record["id"])
            sources.append(
                {
                    "id": source_id,
                    "name": descriptor.get("name"),
                    "state": record["state"],
                    "protocol": descriptor.get("protocol"),
                    "auth": descriptor.get("auth"),
                    "last_error": record["last_error"],
                    "failure_count": record.get("failure_count", 0),
                    "last_ok_at": record.get("last_ok_at"),
                    "last_checked_at": record.get("last_checked_at"),
                    "temporary_flag": (
                        flag_summary(source_id, flags[source_id])
                        if source_id in flags
                        else None
                    ),
                }
            )
        return {
            "sources": sources,
            "governor": self.governor.status(),
        }
