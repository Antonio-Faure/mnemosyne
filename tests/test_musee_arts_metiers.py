"""Musée des Arts et Métiers (Cnam): blocked descriptor + guard (strictly offline).

The portal's terms of service forbid automated extraction, so this source must
never be scraped until written authorization is received. These tests pin that
contract: the descriptor stays disabled with its API metadata documented, the
connector is wired but refuses every query, and no HTTP call is ever made.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources import CONNECTORS, build_connector
from mnemosyne.sources.musee_arts_metiers import (
    BLOCK_REASON,
    MuseeArtsMetiersConnector,
    SourceAwaitingAuthorizationError,
)

SOURCE_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "sources"
    / "musee_arts_metiers.yaml"
)
DOC_PATH = Path(__file__).resolve().parents[1] / "docs" / "SOURCES.md"


def _raw() -> dict[str, Any]:
    return yaml.safe_load(SOURCE_PATH.read_text(encoding="utf-8"))


def _descriptor() -> SourceDescriptor:
    return SourceDescriptor(**_raw())


class _ForbiddenHttp:
    """Any use of the network fails the test immediately."""

    def __getattr__(self, name: str) -> Any:  # pragma: no cover - guard only
        raise AssertionError(
            f"musee_arts_metiers must not touch the network (called {name!r})"
        )


def test_descriptor_is_a_disabled_rest_source() -> None:
    descriptor = _descriptor()
    assert descriptor.id == "musee_arts_metiers"
    assert descriptor.protocol == Protocol.REST
    # blocked, not archived: no active connector until written authorization
    assert descriptor.enabled is False
    assert descriptor.base_url == "https://collections.arts-et-metiers.net"


def test_descriptor_records_api_meta_and_block() -> None:
    extra = _raw()["extra"]
    # the real API is documented so activation is a one-line change later
    assert extra["api"]["search_endpoint"] == (
        "https://collections.arts-et-metiers.net/ccProxy.ashx"
    )
    assert extra["api"]["method"] == "POST"
    assert extra["image"]["proxy"].startswith(
        "https://collections.arts-et-metiers.net/ccImageProxy.ashx"
    )
    assert extra["permalink"].startswith("https://collections.arts-et-metiers.net?id=")
    # the actual coverage objects found during browser reconnaissance
    assert "00675-0000-" in extra["coverage_objects"]
    # the blocking clause and the traced outreach are both recorded
    assert extra["cgu"]["section"] == 3
    assert extra["status"] == "blocked_pending_authorization"
    outreach = extra["outreach"]
    assert outreach["to"] == "musee-doc@cnam.fr"
    assert outreach["sent"] == "2026-12-08"
    assert outreach["status"] == "pending"


def test_connector_is_registered_and_built() -> None:
    assert CONNECTORS.get("musee_arts_metiers") is MuseeArtsMetiersConnector
    connector = build_connector(_descriptor(), _ForbiddenHttp())
    assert isinstance(connector, MuseeArtsMetiersConnector)


def test_search_refuses_and_makes_no_network_call() -> None:
    connector = MuseeArtsMetiersConnector(_descriptor(), _ForbiddenHttp())
    with pytest.raises(SourceAwaitingAuthorizationError) as excinfo:
        asyncio.run(connector.search("engrenage à chevrons", limit=5))
    assert "CGU" in str(excinfo.value)
    assert str(excinfo.value) == BLOCK_REASON


def test_health_fails_without_network() -> None:
    # base health() runs one seed through search(): it must surface the block,
    # never a real request.
    connector = MuseeArtsMetiersConnector(_descriptor(), _ForbiddenHttp())
    with pytest.raises(SourceAwaitingAuthorizationError):
        asyncio.run(connector.health())


def test_listed_in_disabled_inventory() -> None:
    text = DOC_PATH.read_text(encoding="utf-8")
    after = text.split("## Sources désactivées", 1)[1]
    disabled_block = re.split(r"\n## ", after, maxsplit=1)[0]
    assert re.search(r"^\|\s*musee_arts_metiers\s*\|", disabled_block, re.MULTILINE)
