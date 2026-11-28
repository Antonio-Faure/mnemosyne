"""Gallica presse (SRU fascicule + OCR page resolution) — offline parsing tests."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse import GallicaPresseConnector

BASE = "https://gallica.bnf.fr/SRU"
TITLE_ARK = "ark:/12148/cb32895624p"  # notice de TITRE de périodique (cb…)
ISSUE_ARK = "ark:/12148/bpt6k1234567x"  # fascicule numérisé (bpt6k…)

#: Deux notices : une de titre (plage 1891-1979, à rejeter) puis un fascicule daté.
SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>La République sociale</dc:title>
          <dc:date>1891-1979</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:identifier>https://gallica.bnf.fr/{TITLE_ARK}</dc:identifier>
        </dc>
      </recordData>
    </record>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Figaro</dc:title>
          <dc:creator>Pierre Brisson</dc:creator>
          <dc:date>1934-11-21</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:description>Édition du soir</dc:description>
          <dc:rights>Domaine public</dc:rights>
          <dc:identifier>https://gallica.bnf.fr/{ISSUE_ARK}</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

#: OCR de la recherche dans le fascicule : deux pages parlent de Citroën.
CONTENT_SEARCH = """<?xml version="1.0" encoding="UTF-8"?>
<contentSearch>
  <query>Citroën</query>
  <totalHits>3</totalHits>
  <pages>
    <page>
      <num>3</num>
      <content>Le tribunal prononce la liquidation de <highlight>Citroën</highlight>.</content>
    </page>
    <page>
      <num>5</num>
      <content>Les créanciers de <highlight>Citroën</highlight> se présentent.</content>
    </page>
  </pages>
</contentSearch>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    """Routes SRU vs ContentSearch by URL; can simulate an OCR failure."""

    def __init__(
        self, sru_text: str, cs_text: str = "", cs_error: Exception | None = None
    ):
        self.sru_text = sru_text
        self.cs_text = cs_text
        self.cs_error = cs_error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        if "ContentSearch" in url:
            if self.cs_error is not None:
                raise self.cs_error
            return _Response(self.cs_text)
        return _Response(self.sru_text)

    def content_calls(self) -> list[dict[str, Any]]:
        return [kw["params"] for url, kw in self.calls if "ContentSearch" in url]


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse",
        name="Gallica (BnF) — Presse (fascicules et articles)",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        rights="BnF — check per record (public domain / licensed)",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_resolves_article_pages_and_skips_title_notice():
    http = FakeHttp(SRU, cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=10)
    # La notice de titre (cb…, plage 1891-1979) est écartée ; on garde les pages
    # 3 et 5 du fascicule daté.
    assert len(assets) == 2

    first = assets[0]
    assert first.title == "Le Figaro"
    assert first.date_text == "1934-11-21"
    assert first.year == 1934
    assert first.rights == "Domaine public"
    assert "Citroën" in first.description
    assert first.page_url == f"https://gallica.bnf.fr/{ISSUE_ARK}/f3"
    assert (
        first.image_url
        == f"https://gallica.bnf.fr/iiif/{ISSUE_ARK}/f3/full/full/0/native.jpg"
    )
    assert (
        first.thumbnail_url
        == f"https://gallica.bnf.fr/iiif/{ISSUE_ARK}/f3/full/384,/0/native.jpg"
    )
    assert first.iiif_id == f"{ISSUE_ARK}/f3"
    assert first.extra.get("issue_ark") == ISSUE_ARK
    assert first.extra.get("issue_page") == 3
    assert first.extra.get("fascicule") is True
    assert assets[1].extra.get("issue_page") == 5

    # La recherche OCR dans le fascicule a bien été faite (sur le bon ark).
    content_params = http.content_calls()
    assert len(content_params) == 1
    assert content_params[0]["ark"] == ISSUE_ARK
    assert content_params[0]["query"] == "Citroën"


@pytest.mark.asyncio
async def test_sru_query_is_restricted_to_fascicule_notice():
    http = FakeHttp(SRU, cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(_descriptor(), http)
    await connector.search("Citroën", limit=10)

    params = http.calls[0][1]["params"]
    assert params["operation"] == "searchRetrieve"
    assert 'gallica all "Citroën"' in params["query"]
    assert 'dc.type all "fascicule"' in params["query"]
    # Sans année fournie, aucune contrainte de date n'est ajoutée.
    assert "dc.date" not in params["query"]


@pytest.mark.asyncio
async def test_year_filter_adds_date_clause_and_keeps_matching_issue():
    http = FakeHttp(SRU, cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(_descriptor(), http)
    await connector.search("Citroën", limit=10, year=1934)

    params = http.calls[0][1]["params"]
    assert 'dc.date all "1934"' in params["query"]


@pytest.mark.asyncio
async def test_year_filter_skips_issue_of_another_year():
    sru = SRU.replace("1934-11-21", "1931-06-02")
    http = FakeHttp(sru, cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(_descriptor(), http)
    # Aucun fascicule de 1934 dans la réponse -> aucun asset retenu.
    assert await connector.search("Citroën", year=1934) == []


@pytest.mark.asyncio
async def test_falls_back_to_fascicule_page_when_ocr_fails():
    http = FakeHttp(SRU, cs_error=httpx.HTTPError("OCR down"))
    connector = GallicaPresseConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=10)
    # Repli sûr : le fascicule daté lui-même, page 1, jamais d'erreur.
    assert len(assets) == 1
    asset = assets[0]
    assert asset.page_url == f"https://gallica.bnf.fr/{ISSUE_ARK}/f1"
    assert asset.extra.get("issue_page") == 1
    assert asset.year == 1934


@pytest.mark.asyncio
async def test_falls_back_when_ocr_response_is_malformed():
    http = FakeHttp(SRU, cs_text="<not-xml")
    connector = GallicaPresseConnector(_descriptor(), http)
    assets = await connector.search("Citroën", limit=10)
    assert len(assets) == 1
    assert assets[0].extra.get("issue_page") == 1


@pytest.mark.asyncio
async def test_title_only_result_yields_no_assets():
    # Ne garde que la notice de titre (cb…, plage) -> rien à exposer.
    http = FakeHttp(SRU.replace(ISSUE_ARK, TITLE_ARK), cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(_descriptor(), http)
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_survives_malformed_sru_xml():
    connector = GallicaPresseConnector(_descriptor(), FakeHttp("<not-xml"))
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_content_search_url_is_overridable_via_extra():
    http = FakeHttp(SRU, cs_text=CONTENT_SEARCH)
    connector = GallicaPresseConnector(
        _descriptor(content_search_url="https://example.test/CS"), http
    )
    await connector.search("Citroën", limit=2)
    assert any("example.test/CS" in url for url, _ in http.calls)
