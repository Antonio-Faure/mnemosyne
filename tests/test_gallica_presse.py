"""Gallica presse page-level connector — offline parsing tests."""

from __future__ import annotations

from typing import Any

import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse import GallicaPresseConnector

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

CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item>
      <p_id>PAG_4</p_id>
      <content>Le &lt;span class='highlight'&gt;Citroën&lt;/span&gt; annonce
      son plan de remboursement.</content>
    </item>
    <item>
      <p_id>PAG_7</p_id>
      <content>Les créanciers de la société Citroën.</content>
    </item>
  </items>
</results>"""

CONTENT_EMPTY = """<?xml version="1.0" encoding="UTF-8"?><results><items/></results>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    def __init__(self, sru: str = SRU, content: str = CONTENT) -> None:
        self.sru = sru
        self.content = content
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        if "ContentSearch" in url:
            return _Response(self.content)
        return _Response(self.sru)


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse",
        name="Gallica (BnF) — Presse, pages et coupures",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_returns_pages_with_ocr_snippets():
    http = FakeHttp()
    connector = GallicaPresseConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=10)

    assert [asset.source_asset_id for asset in assets] == [
        f"{ISSUE.rsplit('/', 1)[-1]}_f4",
        f"{ISSUE.rsplit('/', 1)[-1]}_f7",
    ]
    first = assets[0]
    assert first.source_id == "gallica_presse"
    assert first.title == "Le Figaro — 19350512 (p. 4)"
    assert first.date_text == "19350512"
    assert first.year == 1935
    assert first.rights == "Domaine public"
    assert first.page_url == (
        f"https://gallica.bnf.fr/ark:/12148/{ISSUE.rsplit('/', 1)[-1]}/f4.item"
    )
    assert first.image_url == (
        f"https://gallica.bnf.fr/iiif/{ISSUE}/f4/full/full/0/native.jpg"
    )
    assert first.thumbnail_url == (
        f"https://gallica.bnf.fr/iiif/{ISSUE}/f4/full/384,/0/native.jpg"
    )
    assert "Citroën" in first.description
    assert "<span" not in first.description
    assert first.extra.get("page") == 4
    assert first.extra.get("fascicule") == ISSUE.rsplit("/", 1)[-1]
    assert first.extra.get("periodique") == PAPER
    assert first.extra.get("document_type") == "press"
    assert "presse:page" in first.tags

    sru_params = next(
        kwargs["params"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    )
    assert sru_params["collapsing"] == "false"
    assert 'dc.type all "fascicule"' in sru_params["query"]
    assert 'gallica all "Citroën"' in sru_params["query"]


@pytest.mark.asyncio
async def test_search_uses_date_window_and_pages():
    http = FakeHttp()
    connector = GallicaPresseConnector(_descriptor(max_pages_per_issue=1), http)

    assets = await connector.search(
        "Citroën", limit=10, date_from=1934, date_to=1935
    )

    assert len(assets) == 1
    assert assets[0].source_asset_id.endswith("_f4")
    query = next(
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    )
    assert 'dc.date >= "1934"' in query
    assert 'dc.date <= "1935"' in query


@pytest.mark.asyncio
async def test_search_skips_periodical_notice_and_empty_pages():
    connector = GallicaPresseConnector(
        _descriptor(), FakeHttp(sru=SRU_NOTICE, content=CONTENT)
    )
    assert await connector.search("Citroën") == []

    connector = GallicaPresseConnector(
        _descriptor(), FakeHttp(sru=SRU, content=CONTENT_EMPTY)
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_survives_malformed_content_search():
    connector = GallicaPresseConnector(
        _descriptor(), FakeHttp(sru=SRU, content="<not-xml")
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_doc_type_and_collapsing_are_overridable():
    http = FakeHttp()
    connector = GallicaPresseConnector(
        _descriptor(doc_type="monographie", collapsing=True), http
    )
    await connector.search("Citroën", limit=1)
    params = next(
        kwargs["params"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    )
    assert 'dc.type all "monographie"' in params["query"]
    assert params["collapsing"] == "true"


@pytest.mark.asyncio
async def test_legacy_year_filter_still_works():
    http = FakeHttp()
    connector = GallicaPresseConnector(_descriptor(), http)
    await connector.search("Citroën", limit=1, year=1935)
    query = next(
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    )
    assert 'dc.date all "1935"' in query


@pytest.mark.asyncio
async def test_sru_failure_is_not_swallowed():
    class BrokenHttp(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> _Response:
            raise RuntimeError("SRU down")

    connector = GallicaPresseConnector(_descriptor(), BrokenHttp())
    with pytest.raises(RuntimeError, match="SRU down"):
        await connector.search("Citroën")


CONTENT_PARTIAL = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item><p_id>PAG_4</p_id><content>Le tribunal de commerce de Paris.</content></item>
    <item><p_id>PAG_7</p_id><content>La société Citroën et ses créanciers.</content></item>
  </items>
</results>"""


@pytest.mark.asyncio
async def test_pages_without_the_query_anchor_are_filtered():
    connector = GallicaPresseConnector(
        _descriptor(), FakeHttp(sru=SRU, content=CONTENT_PARTIAL)
    )
    assets = await connector.search("Citroën tribunal de commerce", limit=10)
    assert [asset.source_asset_id for asset in assets] == [
        f"{ISSUE.rsplit('/', 1)[-1]}_f7"
    ]


@pytest.mark.asyncio
async def test_two_letter_model_query_is_refused():
    connector = GallicaPresseConnector(_descriptor(), FakeHttp())
    assert await connector.search("DS 19", limit=10) == []
