"""Gallica presse/articles — SRU → numéros → OCR page → image IIIF (hors ligne)."""

from __future__ import annotations

from typing import Any

import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse_articles import GallicaPresseArticlesConnector

BASE = "https://gallica.bnf.fr/SRU"
PERIODICAL_ARK = "ark:/12148/cb34355551z"
ISSUE_ARK = "ark:/12148/bpt6k9999999"

SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Le Figaro</dc:title>
          <dc:type>publication en série imprimée</dc:type>
          <dc:date>1935</dc:date>
          <dc:identifier>https://gallica.bnf.fr/{PERIODICAL_ARK}/date</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

ISSUES = f"""<?xml version="1.0" encoding="UTF-8"?>
<issues>
  <issue>
    <ark>{ISSUE_ARK}</ark>
    <date>19350310</date>
  </issue>
</issues>"""

MANIFEST = {
    "sequences": [
        {
            "canvases": [
                {"@id": "https://gallica.bnf.fr/iiif/canvas/f1"},
                {"@id": "https://gallica.bnf.fr/iiif/canvas/f2"},
                {"@id": "https://gallica.bnf.fr/iiif/canvas/f3"},
            ]
        }
    ]
}


class _Resp:
    def __init__(self, text: str = "", data: Any = None) -> None:
        self.text = text
        self._data = data

    def json(self) -> Any:
        return self._data


class FakeHttp:
    """Répond hors ligne à chaque étape (SRU, Issues, manifeste, texteBrut)."""

    def __init__(
        self,
        sru: str = SRU,
        issues: str = ISSUES,
        manifest: Any = MANIFEST,
        pages: dict[int, str] | None = None,
    ) -> None:
        self.sru = sru
        self.issues = issues
        self.manifest = manifest
        self.pages = pages or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append((url, kwargs))
        if "services/Issues" in url:
            return _Resp(self.issues)
        if ".texteBrut" in url:
            page = int(url.rsplit("/f", 1)[1].split(".", 1)[0])
            return _Resp(self.pages.get(page, ""))
        return _Resp(self.sru)

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs))
        return self.manifest


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse_articles",
        name="Gallica (BnF) — Presse au niveau fascicule/article",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_locates_article_page_via_ocr():
    http = FakeHttp(
        pages={
            1: "Sommaire, publicité et petites annonces.",
            2: "M. Citroën dépose son bilan ; la maison Michelin prend la main.",
            3: "Suite du journal.",
        }
    )
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    assets = await connector.search("Citroën faillite 1935", limit=5)

    assert len(assets) == 1
    asset = assets[0]
    assert asset.title == "Le Figaro"
    assert asset.year == 1935
    assert asset.date_text == "1935-03-10"
    assert "Citroën" in asset.description
    assert asset.page_url == f"https://gallica.bnf.fr/{ISSUE_ARK}/f2.item"
    assert (
        asset.image_url
        == f"https://gallica.bnf.fr/iiif/{ISSUE_ARK}/f2/full/full/0/native.jpg"
    )
    assert (
        asset.thumbnail_url
        == f"https://gallica.bnf.fr/iiif/{ISSUE_ARK}/f2/full/384,/0/native.jpg"
    )
    assert asset.iiif_id == ISSUE_ARK
    assert asset.extra["page"] == 2
    assert asset.extra["periodical"] == "Le Figaro"
    assert "presse" in asset.tags


@pytest.mark.asyncio
async def test_sru_query_restricts_to_fascicules_and_year():
    http = FakeHttp(pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    await connector.search("Citroën 1935", limit=1)

    sru_call = http.calls[0]
    assert sru_call[0] == BASE
    params = sru_call[1]["params"]
    assert 'gallica all "Citroën"' in params["query"]
    assert 'dc.type all "fascicule"' in params["query"]
    assert 'dc.date all "1935"' in params["query"]


@pytest.mark.asyncio
async def test_issues_enumerated_for_periodical_and_year():
    http = FakeHttp(pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    await connector.search("Citroën 1935", limit=1)

    issues_calls = [call for call in http.calls if "services/Issues" in call[0]]
    assert issues_calls
    params = issues_calls[0][1]["params"]
    assert params["ark"] == f"{PERIODICAL_ARK}/date"
    assert params["date"] == "1935"


@pytest.mark.asyncio
async def test_explicit_ark_skips_sru_discovery():
    http = FakeHttp(pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=1, ark=PERIODICAL_ARK)

    assert assets and assets[0].extra["page"] == 2
    # Pas de découverte SRU : le premier appel vise déjà l'énumération des numéros.
    assert "services/Issues" in http.calls[0][0]


@pytest.mark.asyncio
async def test_no_keyword_on_any_page_returns_empty():
    http = FakeHttp(pages={1: "Rien ici.", 2: "Toujours rien."})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    assert await connector.search("Citroën 1935", limit=5) == []


@pytest.mark.asyncio
async def test_issue_without_pages_is_skipped():
    http = FakeHttp(manifest={"sequences": [{"canvases": []}]}, pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    assert await connector.search("Citroën 1935", limit=5) == []


@pytest.mark.asyncio
async def test_no_issues_for_the_year_returns_empty():
    http = FakeHttp(issues="<issues></issues>", pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(), http)

    assert await connector.search("Citroën 1935", limit=5) == []


@pytest.mark.asyncio
async def test_search_survives_malformed_sru():
    connector = GallicaPresseArticlesConnector(_descriptor(), FakeHttp(sru="<not-xml"))

    assert await connector.search("Citroën 1935", limit=5) == []


@pytest.mark.asyncio
async def test_doc_type_is_overridable_via_extra():
    http = FakeHttp(pages={2: "Citroën"})
    connector = GallicaPresseArticlesConnector(_descriptor(doc_type="carte"), http)

    await connector.search("Citroën 1935", limit=1)

    params = http.calls[0][1]["params"]
    assert 'dc.type all "carte"' in params["query"]
