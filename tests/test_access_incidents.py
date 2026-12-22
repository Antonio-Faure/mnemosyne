"""Durable access-incident state and operator notification (offline)."""

from __future__ import annotations

import pytest

from mnemosyne.access import (
    AccessIncident,
    AccessIncidentService,
    access_scope,
)
from mnemosyne.db import Database


class _FakeNotifier:
    def __init__(self) -> None:
        self.enabled = True
        self.sent: list[tuple[str, str]] = []

    async def send(self, text: str, level: str = "info") -> bool:
        self.sent.append((text, level))
        return True


@pytest.mark.asyncio
async def test_access_incident_is_durable_and_notifies_once_across_restarts(tmp_path):
    db = Database(tmp_path / "access.db")
    notifier = _FakeNotifier()
    service = AccessIncidentService(db, notifier, notify_ttl_s=3600)
    incident = AccessIncident(
        host="archives.example.org",
        url="https://archives.example.org/notice/42",
        reason="HTTP 200 — challenge non résolu après le fallback Chrome local",
        status_code=200,
    )
    try:
        with access_scope(task_id=42):
            first = await service.report(incident)
        assert first["host"] == "archives.example.org"
        assert first["status"] == "notified"
        assert first["attempts"] == 1
        assert notifier.sent and notifier.sent[0][1] == "blocked"
        assert "archives.example.org" in notifier.sent[0][0]

        with access_scope(task_id=42):
            second = await service.report(incident)
        assert second["attempts"] == 2
        assert len(notifier.sent) == 1

        # A new process/service on the same DB does not spam the operator.
        other_db = Database(tmp_path / "access.db")
        try:
            other = AccessIncidentService(other_db, notifier, notify_ttl_s=3600)
            with access_scope(task_id=42):
                third = await other.report(incident)
            assert third["attempts"] == 3
            assert len(notifier.sent) == 1
            opened = other_db.list_access_incidents(status="notified")
            assert len(opened) == 1
            assert other_db.resolve_access_incident(int(opened[0]["id"])) is True
            assert other_db.list_access_incidents(status="open") == []
        finally:
            other_db.close()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_background_access_incident_is_traced_without_notifying_operator(tmp_path):
    db = Database(tmp_path / "access.db")
    notifier = _FakeNotifier()
    service = AccessIncidentService(db, notifier, notify_ttl_s=3600)
    try:
        for host in ("api.artic.edu", "www.nga.gov", "repository.wellesley.edu"):
            row = await service.report(
                AccessIncident(
                    host=host,
                    url=f"https://{host}/search",
                    reason="HTTP 403 — challenge non résolu après le fallback Chrome local",
                    status_code=403,
                )
            )
            assert row["host"] == host
            assert row["task_id"] is None
        assert notifier.sent == []
        rows = db.list_access_incidents()
        assert {row["host"] for row in rows} == {
            "api.artic.edu",
            "www.nga.gov",
            "repository.wellesley.edu",
        }
    finally:
        db.close()


@pytest.mark.asyncio
async def test_resolved_url_closes_an_open_incident(tmp_path):
    db = Database(tmp_path / "access.db")
    service = AccessIncidentService(db)
    try:
        db.record_access_incident(
            host="archives.example.org",
            url="https://archives.example.org/notice/42",
            reason="challenge",
        )
        assert await service.resolved(
            "archives.example.org", "https://archives.example.org/notice/42"
        ) is True
        assert db.list_access_incidents(status="open") == []
        assert await service.resolved(
            "archives.example.org", "https://archives.example.org/notice/42"
        ) is False
    finally:
        db.close()


@pytest.mark.asyncio
async def test_access_incident_carries_source_and_task_context(tmp_path):
    db = Database(tmp_path / "access.db")
    notifier = _FakeNotifier()
    service = AccessIncidentService(db, notifier)
    try:
        with access_scope(source_id="gallica_presse", task_id=42):
            row = await service.report(
                AccessIncident(
                    host="openapi.bnf.fr",
                    url="https://openapi.bnf.fr/occurence",
                    reason="challenge",
                    status_code=200,
                )
            )
        assert row["source_id"] == "gallica_presse"
        assert row["task_id"] == 42
        assert "gallica_presse" in notifier.sent[0][0]
        assert "#42" in notifier.sent[0][0]
        resolved = db.resolve_access_incident(int(row["id"]))
        assert resolved is True
        assert db.resolve_access_incident(int(row["id"])) is False
    finally:
        db.close()
