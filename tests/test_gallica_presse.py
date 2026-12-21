"""Gallica presse page-level connector — offline parsing tests."""

from __future__ import annotations

from typing import Any

import httpx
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

CONTENT_BOTH = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item>
      <p_id>PAG_2</p_id>
      <content>General Motors et Citroën : une absorption complète.</content>
    </item>
  </items>
</results>"""

ECHOS = "ark:/12148/bd6t51116589"
SRU_ECHOS = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Les Échos</dc:title>
          <dc:date>19290520</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:identifier>https://gallica.bnf.fr/{ECHOS}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    def __init__(
        self,
        sru: str = SRU,
        content: str = CONTENT,
        *,
        title_sru: str | None = None,
        contents: dict[str, str] | None = None,
    ) -> None:
        self.sru = sru
        self.content = content
        self.title_sru = title_sru
        self.contents = contents or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        if "ContentSearch" in url:
            query = str((kwargs.get("params") or {}).get("query") or "")
            return _Response(self.contents.get(query, self.content))
        query = str((kwargs.get("params") or {}).get("query") or "")
        if self.title_sru is not None and "dc.title all" in query:
            return _Response(self.title_sru)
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
        "https://openapi.bnf.fr/image/iiif/gallica/1.0.0/image/v3/"
        f"{ISSUE}/f4/full/max/0/default.jpg"
    )
    assert first.thumbnail_url == (
        "https://openapi.bnf.fr/image/iiif/gallica/1.0.0/image/v3/"
        f"{ISSUE}/f4/full/384,/0/default.jpg"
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
async def test_dated_specific_query_surfaces_generic_press_match_before_title_pass():
    class SplitHttp(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> _Response:
            self.calls.append((url, kwargs))
            if "ContentSearch" in url:
                return _Response(CONTENT_BOTH)
            query = str((kwargs.get("params") or {}).get("query") or "")
            if "dc.title all" in query:
                return _Response(SRU)
            return _Response(SRU_ECHOS)

    http = SplitHttp()
    connector = GallicaPresseConnector(_descriptor(), http)
    assets = await connector.search(
        "General Motors Lazard Morgan Citroën absorption",
        limit=10,
        date_from=1929,
        date_to=1929,
    )
    ids = [asset.source_asset_id for asset in assets]
    assert "bd6t51116589_f2" in ids
    sru_queries = [
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    ]
    assert len(sru_queries) == 2
    assert "dc.title all" in sru_queries[0]
    assert "dc.title all" not in sru_queries[1]


@pytest.mark.asyncio
async def test_generic_pass_examines_enough_distinct_periodicals_to_reach_target():
    sru_three = """<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record><recordData><dc xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>L'Auto-vélo</dc:title><dc:date>19280719</dc:date>
      <dc:identifier>https://gallica.bnf.fr/ark:/12148/bpt6k4632402w</dc:identifier>
    </dc></recordData></record>
    <record><recordData><dc xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>La Dépêche financière</dc:title><dc:date>19280905</dc:date>
      <dc:identifier>https://gallica.bnf.fr/ark:/12148/bpt6k9528155c</dc:identifier>
    </dc></recordData></record>
    <record><recordData><dc xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:title>Les Échos</dc:title><dc:date>19290520</dc:date>
      <dc:identifier>https://gallica.bnf.fr/ark:/12148/bd6t51116589</dc:identifier>
    </dc></recordData></record>
  </records>
</searchRetrieveResponse>"""

    content_target = """<?xml version="1.0" encoding="UTF-8"?>
<results><items><item><p_id>PAG_2</p_id><content>Citroën et la banque
Lazard : une absorption.</content></item></items></results>"""

    class ThreePapersHttp(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> _Response:
            self.calls.append((url, kwargs))
            if "ContentSearch" in url:
                params = kwargs.get("params") or {}
                if params.get("ark") == "bd6t51116589":
                    return _Response(content_target)
                return _Response(CONTENT_EMPTY)
            return _Response(sru_three)

    connector = GallicaPresseConnector(_descriptor(), ThreePapersHttp())
    assets = await connector.search(
        "Citroën Lazard absorption",
        limit=10,
        date_from=1928,
        date_to=1930,
    )
    assert [asset.source_asset_id for asset in assets] == ["bd6t51116589_f2"]


@pytest.mark.asyncio
async def test_content_search_http_error_is_not_swallowed():
    """A 429/HTTP failure must surface as a source error, not a false empty page."""

    class FlakyHttp(FakeHttp):
        async def get(self, url: str, **kwargs: Any) -> _Response:
            if "ContentSearch" in url:
                raise httpx.HTTPError("429 Too Many Requests")
            return await super().get(url, **kwargs)

    connector = GallicaPresseConnector(_descriptor(), FlakyHttp())
    with pytest.raises(httpx.HTTPError, match="429"):
        await connector.search("Citroën", limit=1)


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


TEMPS = "ark:/12148/bpt6k249806k"
TITLE_SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Temps</dc:title>
          <dc:date>19341220</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:description>Le Temps du 20 décembre 1934</dc:description>
          <dc:source>https://gallica.bnf.fr/{PAPER}</dc:source>
          <dc:rights>Domaine public</dc:rights>
          <dc:identifier>https://gallica.bnf.fr/{TEMPS}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

CONTENT_CITRO = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item><p_id>PAG_7</p_id><content>L'Agence économique publie la
      solution Citroën.</content></item>
    <item><p_id>PAG_8</p_id><content>La chute des cours de l'action
      Citroën.</content></item>
  </items>
</results>"""

CONTENT_MICHELIN = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item><p_id>PAG_7</p_id><content>La part Michelin et la firme Michelin.</content></item>
    <item><p_id>PAG_9</p_id><content>Les pneumatiques Michelin.</content></item>
  </items>
</results>"""


@pytest.mark.asyncio
async def test_dated_query_targets_national_dailies_and_intersects_entities():
    combined = """<?xml version="1.0" encoding="UTF-8"?>
<results>
  <items>
    <item><p_id>PAG_7</p_id><content>Citroën et Michelin : la solution.</content></item>
    <item><p_id>PAG_8</p_id><content>La chute des cours de l'action Citroën.</content></item>
    <item><p_id>PAG_9</p_id><content>Les pneumatiques Michelin.</content></item>
  </items>
</results>"""
    http = FakeHttp(
        title_sru=TITLE_SRU,
        contents={"Citroën Michelin": combined},
    )
    connector = GallicaPresseConnector(_descriptor(), http)

    assets = await connector.search(
        "Citroën Michelin", limit=1, date_from=1934, date_to=1935
    )

    assert len(assets) == 1
    assert assets[0].source_asset_id == f"{TEMPS.rsplit('/', 1)[-1]}_f7"
    assert assets[0].date_text == "19341220"
    assert "Citroën" in assets[0].description

    sru_queries = [
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    ]
    assert len(sru_queries) == 1
    assert 'dc.title all "Le Temps"' in sru_queries[0]

    content_queries = [
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" in url
        and kwargs["params"]["ark"] == TEMPS.rsplit("/", 1)[-1]
    ]
    assert content_queries == ["Citroën Michelin"]


@pytest.mark.asyncio
async def test_title_pass_is_skipped_without_a_date_window():
    http = FakeHttp(title_sru=TITLE_SRU)
    connector = GallicaPresseConnector(_descriptor(), http)

    await connector.search("Citroën Michelin", limit=1)

    sru_queries = [
        kwargs["params"]["query"]
        for url, kwargs in http.calls
        if "ContentSearch" not in url
    ]
    assert len(sru_queries) == 1
    assert "dc.title all" not in sru_queries[0]
