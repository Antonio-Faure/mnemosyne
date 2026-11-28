"""Gallica presse/fascicules (SRU + « Recherche dans le document ») — offline."""

from __future__ import annotations

from typing import Any

import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse_fascicules import GallicaPresseFasciculesConnector

BASE = "https://gallica.bnf.fr/SRU"
RECHERCHE_URL = "https://gallica.bnf.fr/services/Recherche"
RUN_ARK = "ark:/12148/cb327716304/date"
#: Vue datée où « Citroën » apparaît réellement (fascicule/page + OCR).
PAGE_URL = "https://gallica.bnf.fr/ark:/12148/cb327716304/date/f5.item"

SRU = """<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>L'Éveil ouvrier</dc:title>
          <dc:date>1934-1939</dc:date>
          <dc:type>fascicule</dc:type>
          <dc:rights>Domaine public</dc:rights>
          <dc:identifier>https://gallica.bnf.fr/ark:/12148/cb327716304/date</dc:identifier>
        </dc>
      </recordData>
    </record>
  </records>
</searchRetrieveResponse>"""

#: Réponse du service « Recherche dans le document » : une page OCR trouvée.
#: (L'extrait est coupé sur deux lignes : le parseur normalise les espaces.)
RECHERCHE = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    "<ENV>\n"
    "  <CONTENU>\n"
    "    <resultat>\n"
    "      <num>5</num>\n"
    "      <titre>L'Éveil ouvrier</titre>\n"
    "      <intitule>La situation de la maison Citroën</intitule>\n"
    "      <legende>Le <b>plan de remboursement</b> des dettes de Citroën\n"
    "        est arrêté, daté du 21 décembre 1934.</legende>\n"
    "      <lien>/ark:/12148/cb327716304/date/f5.item</lien>\n"
    "    </resultat>\n"
    "  </CONTENU>\n"
    "</ENV>"
)

SNIPPET = "Le plan de remboursement des dettes de Citroën est arrêté, daté du 21 décembre 1934."


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeHttp:
    """Routes SRU discovery and in-document OCR search to distinct payloads."""

    def __init__(self, sru: str, recherche: str = "") -> None:
        self.sru = sru
        self.recherche = recherche
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append((url, kwargs))
        if url.endswith("/services/Recherche"):
            return _Response(self.recherche)
        return _Response(self.sru)


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="gallica_presse_fascicules",
        name="Gallica (BnF) — Presse : fascicules et pages de journaux",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_descends_to_page_level():
    http = FakeHttp(SRU, RECHERCHE)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)

    assets = await connector.search("Citroën plan de remboursement", limit=10)
    assert len(assets) == 1
    asset = assets[0]

    assert asset.title == "L'Éveil ouvrier"
    assert asset.year == 1934
    assert asset.date_text == "21 décembre 1934"
    # L'extrait OCR porte le contenu de l'article.
    assert asset.description == SNIPPET
    assert "plan de remboursement" in asset.description

    assert asset.page_url == PAGE_URL
    assert asset.image_url == (
        "https://gallica.bnf.fr/iiif/ark:/12148/cb327716304/f5/full/full/0/native.jpg"
    )
    assert asset.thumbnail_url == (
        "https://gallica.bnf.fr/iiif/ark:/12148/cb327716304/f5/full/384,/0/native.jpg"
    )
    assert asset.iiif_id == "ark:/12148/cb327716304/f5"

    # Normalisation : niveau page + extrait OCR exposé côté asset.
    assert asset.extra.get("niveau") == "page"
    assert asset.extra.get("journal") == "L'Éveil ouvrier"
    assert asset.extra.get("fascicule_ark") == RUN_ARK
    assert asset.extra.get("ocr_extrait") == SNIPPET
    assert asset.extra.get("page") == "5"
    assert "presse:fascicule" in asset.tags


@pytest.mark.asyncio
async def test_sru_query_restricts_to_presse():
    http = FakeHttp(SRU, RECHERCHE)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)
    await connector.search("Citroën", limit=5)

    sru_call = next(call for call in http.calls if call[0] == BASE)
    params = sru_call[1]["params"]
    assert params["operation"] == "searchRetrieve"
    assert 'gallica all "Citroën"' in params["query"]
    # La restriction presse (fascicule) est forcée au niveau de la requête SRU.
    assert 'dc.type all "fascicule"' in params["query"]


@pytest.mark.asyncio
async def test_within_document_search_uses_run_ark():
    http = FakeHttp(SRU, RECHERCHE)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)
    await connector.search("Citroën", limit=5)

    doc_call = next(call for call in http.calls if call[0] == RECHERCHE_URL)
    params = doc_call[1]["params"]
    assert params["url"] == RUN_ARK
    assert params["query"] == "Citroën"
    assert params["page"] == "1"


@pytest.mark.asyncio
async def test_doc_type_is_overridable_via_extra():
    http = FakeHttp(SRU, RECHERCHE)
    connector = GallicaPresseFasciculesConnector(_descriptor(doc_type="periodique"), http)
    await connector.search("Citroën", limit=5)

    params = http.calls[0][1]["params"]
    assert 'dc.type all "periodique"' in params["query"]
    assert 'dc.type all "fascicule"' not in params["query"]


@pytest.mark.asyncio
async def test_rubric_titre_is_appended_to_journal():
    recherche = RECHERCHE.replace(
        "<titre>L'Éveil ouvrier</titre>", "<titre>Chronique financière</titre>"
    )
    connector = GallicaPresseFasciculesConnector(_descriptor(), FakeHttp(SRU, recherche))

    assets = await connector.search("Citroën", limit=5)
    assert assets[0].title == "L'Éveil ouvrier — Chronique financière"


@pytest.mark.asyncio
async def test_search_ignores_runs_without_ark():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(SRU.replace(RUN_ARK, "no-ark"), RECHERCHE)
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_survives_malformed_xml():
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp("<not-xml", "<also-not-xml")
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_run_fallback_when_no_pages_found():
    # Run pertinent mais le plein texte ne remonte aucune page : on renvoie une
    # fiche coarse du run (niveau fascicule) plutôt que rien.
    empty_recherche = "<ENV><CONTENU></CONTENU></ENV>"
    connector = GallicaPresseFasciculesConnector(
        _descriptor(), FakeHttp(SRU, empty_recherche)
    )

    assets = await connector.search("Citroën", limit=5)
    assert len(assets) == 1
    asset = assets[0]
    assert asset.extra.get("niveau") == "fascicule"
    assert asset.title == "L'Éveil ouvrier"
    assert asset.year == 1934
    assert asset.page_url == f"https://gallica.bnf.fr/{RUN_ARK}"


@pytest.mark.asyncio
async def test_zero_limit_returns_empty_and_skips_network():
    http = FakeHttp(SRU, RECHERCHE)
    connector = GallicaPresseFasciculesConnector(_descriptor(), http)
    assert await connector.search("Citroën", limit=0) == []
    assert http.calls == []
