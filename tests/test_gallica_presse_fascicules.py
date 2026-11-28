"""Gallica presse fascicules (SRU plein texte → ContentSearch → IIIF), offline."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse_fascicules import (
    GallicaPresseFasciculesConnector,
)

BASE = "https://gallica.bnf.fr/SRU"
#: ark court (fascicule de presse, arks `bpt6k…` sur Gallica).
ARK = "bpt6k1234567"
FULL_ARK = f"ark:/12148/{ARK}"

SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Monde</dc:title>
          <dc:date>1955-10-06</dc:date>
          <dc:description>Quotidien du soir</dc:description>
          <dc:identifier>https://gallica.bnf.fr/{FULL_ARK}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

CONTENT_SEARCH = """<?xml version="1.0" encoding="UTF-8"?>
<contentSearch>
  <page number="1">
    <highlight>La nouvelle DS 19 est presentee au Salon.</highlight>
  </page>
  <page number="7">
    <highlight>Michelin reprend Citroen et lance la DS 19 et la 2 CV.</highlight>
  </page>
</contentSearch>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    def __init__(
        self,
        sru: str = "",
        content_search: str = "",
        raise_content_search: bool = False,
    ) -> None:
        self.sru = sru
        self.content_search = content_search
        self.raise_content_search = raise_content_search
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        if "ContentSearch" in url:
            if self.raise_content_search:
                raise httpx.HTTPError("content search blocked")
            return _Response(self.content_search)
        return _Response(self.sru)


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse_fascicules",
        name="Gallica (BnF) — Presse au niveau fascicule/page",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_expands_record_to_pages():
    http = FakeHttp(sru=SRU, content_search=CONTENT_SEARCH)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)

    assets = await connector.search("DS 19", limit=10)
    assert len(assets) == 2

    by_page = {asset.extra["page"]: asset for asset in assets}
    assert set(by_page) == {1, 7}

    first = by_page[1]
    assert first.source_asset_id == f"{ARK}_f1"
    assert first.title == "Le Monde — 1955-10-06 (p. 1)"
    assert first.year == 1955
    assert first.date_text == "1955-10-06"
    assert first.iiif_id == FULL_ARK
    assert first.page_url == f"https://gallica.bnf.fr/ark:/12148/{ARK}/f1.item"
    assert (
        first.image_url
        == f"https://gallica.bnf.fr/iiif/{FULL_ARK}/f1/full/full/0/native.jpg"
    )
    assert (
        first.thumbnail_url
        == f"https://gallica.bnf.fr/iiif/{FULL_ARK}/f1/full/384,/0/native.jpg"
    )
    assert first.extra["fascicule"] == ARK
    assert first.extra["fascicule_url"] == f"https://gallica.bnf.fr/ark:/12148/{ARK}/date"
    assert first.extra["fascicule_date"] == "1955-10-06"
    assert (
        first.extra["fascicule_date_url"]
        == f"https://gallica.bnf.fr/ark:/12148/{ARK}/date19551006"
    )
    assert "snippet" in first.extra
    assert f"fascicule:{ARK}" in first.tags

    seventh = by_page[7]
    assert seventh.page_url == f"https://gallica.bnf.fr/ark:/12148/{ARK}/f7.item"
    assert seventh.extra["page"] == 7

    # Le SRU est bien l'API officielle et plein texte.
    params = http.calls[0][1]["params"]
    assert params["operation"] == "searchRetrieve"
    assert 'gallica all "DS 19"' in params["query"]


@pytest.mark.asyncio
async def test_search_adds_date_facet():
    http = FakeHttp(sru=SRU, content_search=CONTENT_SEARCH)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)

    await connector.search("DS 19", year=1955)
    sru_call = next(c for c in http.calls if "ContentSearch" not in c[0])
    assert sru_call[1]["params"]["query"] == (
        '(gallica all "DS 19") and (dc.date all "1955")'
    )


@pytest.mark.asyncio
async def test_search_survives_malformed_sru_xml():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(sru="<not-xml")
    )
    assert await connector.search("DS 19") == []


@pytest.mark.asyncio
async def test_search_ignores_records_without_ark():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(),
        FakeHttp(sru=SRU.replace(FULL_ARK, "no-ark-here"), content_search=CONTENT_SEARCH),
    )
    assert await connector.search("DS 19") == []


@pytest.mark.asyncio
async def test_search_skips_fascicule_when_content_search_empty():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(sru=SRU, content_search="<root/>")
    )
    assert await connector.search("DS 19") == []


@pytest.mark.asyncio
async def test_search_skips_fascicule_when_content_search_errors():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(sru=SRU, raise_content_search=True)
    )
    assert await connector.search("DS 19") == []


@pytest.mark.asyncio
async def test_pages_deduped_and_sorted():
    messy = """<?xml version="1.0" encoding="UTF-8"?>
<contentSearch>
  <page number="7"><highlight>page sept</highlight></page>
  <page number="1"><highlight>page un</highlight></page>
  <page number="7"><highlight>doublon</highlight></page>
</contentSearch>"""
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(sru=SRU, content_search=messy)
    )
    assets = await connector.search("DS 19")
    assert [asset.extra["page"] for asset in assets] == [1, 7]
    assert assets[0].extra["snippet"] == "page un"


@pytest.mark.asyncio
async def test_empty_query_returns_nothing():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(sru=SRU, content_search=CONTENT_SEARCH)
    )
    assert await connector.search("   ") == []
