"""Durable access incidents: the harness-side link between a blocked fetch
(anti-bot challenge unresolved after Chrome/CDP) and the operator/agent who can
unblock it.

The browser/HTTP layers only emit an ``AccessIncident`` value; persistence,
notification, throttling and resolution live here, outside the low-level
browser module.
"""

from __future__ import annotations

import html
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from mnemosyne.db import Database
from mnemosyne.logger import get_logger
from mnemosyne.notify import Notifier

log = get_logger("access")

_SOURCE_ID: ContextVar[str | None] = ContextVar("access_source_id", default=None)
_TASK_ID: ContextVar[int | None] = ContextVar("access_task_id", default=None)


@dataclass(frozen=True)
class AccessIncident:
    host: str
    url: str
    reason: str
    status_code: int | None = None
    source_id: str | None = None
    task_id: int | None = None


@contextmanager
def access_scope(
    *, source_id: str | None = None, task_id: int | None = None
) -> Iterator[None]:
    """Attach the current source/task to incidents raised in this coroutine."""
    tokens = []
    if source_id is not None:
        tokens.append((_SOURCE_ID, _SOURCE_ID.set(source_id)))
    if task_id is not None:
        tokens.append((_TASK_ID, _TASK_ID.set(task_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def current_access_scope() -> tuple[str | None, int | None]:
    return _SOURCE_ID.get(), _TASK_ID.get()


def format_access_incident(record: dict[str, Any]) -> str:
    host = html.escape(str(record.get("host") or ""))
    url = html.escape(str(record.get("url") or "")[:500])
    reason = html.escape(str(record.get("reason") or "")[:400])
    bits = [f"accès bloqué sur <b>{host}</b>", f"URL : {url}"]
    status_code = record.get("status_code")
    if status_code is not None:
        bits.append(f"HTTP {status_code}")
    if record.get("source_id"):
        bits.append(f"source : {html.escape(str(record['source_id']))}")
    if record.get("task_id") is not None:
        bits.append(f"tâche #{record['task_id']}")
    bits.append(reason)
    bits.append(
        f"incident #{record['id']} — {record.get('attempts', 1)} tentative(s) ; "
        "déblocage requis (Chrome/CDP ou source)."
    )
    return " ; ".join(bits)


class AccessIncidentService:
    """Persist incidents, notify the operator once per TTL, keep the state."""

    def __init__(
        self,
        db: Database,
        notifier: Notifier | None = None,
        *,
        notify_ttl_s: float = 3600.0,
    ) -> None:
        self.db = db
        self.notifier = notifier
        self.notify_ttl_s = notify_ttl_s

    async def report(self, incident: AccessIncident) -> dict[str, Any]:
        context_source, context_task = current_access_scope()
        task_id = incident.task_id if incident.task_id is not None else context_task
        record, should_notify = self.db.record_access_incident(
            host=incident.host,
            url=incident.url,
            reason=incident.reason,
            status_code=incident.status_code,
            source_id=incident.source_id or context_source,
            task_id=task_id,
            notify_ttl_s=self.notify_ttl_s,
        )
        if not should_notify:
            return record
        if task_id is None:
            # Background source verification / crawling: keep the durable trace
            # but never spam the operator with one Telegram alert per host.
            log.info(
                "access incident #%s on %s traced without operator alert",
                record.get("id"),
                record.get("host"),
            )
            return record
        sent = False
        if self.notifier is not None:
            try:
                sent = bool(
                    await self.notifier.send(
                        format_access_incident(record), "blocked"
                    )
                )
            except Exception as exc:  # noqa: BLE001 - alerting must not break fetches
                log.warning("access incident notification failed: %s", exc)
        else:
            log.warning(
                "access incident #%s on %s recorded without notifier",
                record.get("id"),
                record.get("host"),
            )
        self.db.mark_access_incident_notified(int(record["id"]), sent)
        return self.db.get_access_incident(int(record["id"])) or record

    async def resolved(self, host: str, url: str) -> bool:
        """Close the open incident once the same URL finally succeeds."""
        return self.db.resolve_access_incident_url(host, url)
