"""Focused regression tests for the blocked source ``musee_arts_metiers``.

Companion to ``tests/test_musee_arts_metiers.py`` (which exercises the
descriptor/connector object model). This module locks the *catalogue state* the
source must keep until a written authorisation (CGU) arrives:

* the descriptor stays disabled (so ``Engine.search`` never queries it) while
  recording the API meta — "blocked, pending authorization", not a permanent
  failure;
* the inventory ``docs/SOURCES.md`` lists it in the disabled table.

Every assertion is read-only and idempotent.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DESC = ROOT / "config" / "sources" / "musee_arts_metiers.yaml"
DOC = ROOT / "docs" / "SOURCES.md"


def _descriptor() -> dict:
    return yaml.safe_load(DESC.read_text(encoding="utf-8"))


def test_descriptor_is_disabled_with_api_meta() -> None:
    raw = _descriptor()
    assert raw["id"] == "musee_arts_metiers"
    assert raw.get("enabled") is False
    assert raw["base_url"].startswith("https://collections.arts-et-metiers.net")
    extra = raw["extra"]
    assert extra["status"] == "blocked_pending_authorization"
    assert extra["api"]["search_endpoint"].endswith("/ccProxy.ashx")
    assert extra["cgu"]["section"] == 3
    assert extra["outreach"]["status"] == "pending"
    assert extra["outreach"]["to"] == "musee-doc@cnam.fr"


def test_listed_in_disabled_inventory() -> None:
    text = DOC.read_text(encoding="utf-8")
    after = text.split("## Sources désactivées", 1)[1]
    disabled_block = re.split(r"\n## ", after, maxsplit=1)[0]
    assert re.search(r"^\|\s*musee_arts_metiers\s*\|", disabled_block, re.MULTILINE)
