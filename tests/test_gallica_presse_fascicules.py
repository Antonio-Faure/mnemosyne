"""Gallica presse fascicules (SRU numéro-level) — XML parsing into assets (offline)."""

from __future__ import annotations

from typing import Any

import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse_fascicules import (
    GallicaPresseFasciculesConnector,
)

BASE = "https://gallica.bnf.fr/SRU"
ISSUE = "ark:/12148/bpt6k7620845r"
PAPER = "ark:/12148/cb34355551z"
SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Figaro</dc:title>
          <dc:date>19350512</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:description>Le Figaro du 12 mai 1935</dc:description>
          <dc:source>https://gallica.bnf.fr/{PAPER}</dc:source>
          <dc:rights>Domaine public</dc:rights>
          <dc:identifier>https://gallica.bnf.fr/{ISSUE}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

#: A collapsed *notice* (periodical title) whose only ark is a `cb…` — must be
#: skipped so the connector never emits a broken IIIF image for a title notice.
SRU_NOTICE = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Figaro</dc:title>
          <dc:type>fascicule</dc:type>
          <dc:identifier>https://gallica.bnf.fr/{PAPER}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        return _Response(self.text)


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse_fascicules",
        name="Gallica (BnF) — Presse, numéros (fascicules/pages)",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_parses_fascicule_records():
    http = FakeHttp(SRU)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)

    assets = await connector.search("Citroën Michelin 1935", limit=10)
    assert len(assets) == 1
    asset = assets[0]
    assert asset.title == "Le Figaro"
    assert asset.date_text == "19350512"
    assert asset.year == 1935
    assert asset.rights == "Domaine public"
    assert asset.page_url == f"https://gallica.bnf.fr/{ISSUE}"
    assert asset.image_url == f"https://gallica.bnf.fr/iiif/{ISSUE}/f1/full/full/0/native.jpg"
    assert asset.thumbnail_url == (
        f"https://gallica.bnf.fr/iiif/{ISSUE}/f1/full/384,/0/native.jpg"
    )
    assert asset.iiif_id == ISSUE
    # Le numéro est bien rattaché au périodique parent (notice `cb…`).
    assert asset.extra.get("doc_type") == "fascicule"
    assert asset.extra.get("periodique") == PAPER
    assert "presse:fascicule" in asset.tags

    params = http.calls[0][1]["params"]
    assert params["operation"] == "searchRetrieve"
    assert 'gallica all "Citroën Michelin 1935"' in params["query"]
    # Restriction numéro-level forcée au niveau de la requête SRU…
    assert 'dc.type all "fascicule"' in params["query"]
    # …et décollapse demandé pour obtenir un enregistrement par fascicule.
    assert params["collapsing"] == "false"


@pytest.mark.asyncio
async def test_search_skips_collapsed_periodical_notice():
    connector = GallicaPresseFasciculesConnector(_descriptor(), FakeHttp(SRU_NOTICE))
    # La notice de périodique (ark `cb…`) n'a pas d'image IIIF : on l'écarte.
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_ignores_records_without_ark():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(SRU.replace(ISSUE, "no-ark-here"))
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_survives_malformed_xml():
    connector = GallicaPresseFasciculesConnector(_descriptor(), FakeHttp("<not-xml"))
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_doc_type_and_collapsing_overridable_via_extra():
    http = FakeHttp(SRU)
    connector = GallicaPresseFasciculesConnector(
        _descriptor(doc_type="monographie", collapsing=True), http
    )
    await connector.search("Citroën", limit=5)
    params = http.calls[0][1]["params"]
    assert 'dc.type all "monographie"' in params["query"]
    assert params["collapsing"] == "true"


@pytest.mark.asyncio
async def test_year_filter_narrows_date_clause():
    http = FakeHttp(SRU)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)
    await connector.search("Citroën", year=1935)
    params = http.calls[0][1]["params"]
    assert 'dc.date all "1935"' in params["query"]
