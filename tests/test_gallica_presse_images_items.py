"""Gallica presse images item-level (SRU dc.type=image) — parsing (offline)."""

from __future__ import annotations

from typing import Any

import pytest

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.gallica_presse_images_items import (
    GallicaPresseImagesItemsConnector,
)

BASE = "https://gallica.bnf.fr/SRU"
#: Exemple réel cité par la tâche (Meurisse 15930 A, faillite Citroën 1934).
ARK = "ark:/12148/btv1b90228393"
SRU = f"""<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
  <records>
    <record>
      <recordData>
        <dc xmlns:dc="http://purl.org/dc/elements/1.1/">
          <dc:title>Liquidation judiciaire Citroën, 21 décembre 1934</dc:title>
          <dc:creator>Agence Meurisse</dc:creator>
          <dc:date>1934</dc:date>
          <dc:type>Image de presse</dc:type>
          <dc:type>photographie de presse</dc:type>
          <dc:description>Faillite de l'usine automobile Citroën</dc:description>
          <dc:rights>Domaine public</dc:rights>
          <dc:identifier>https://gallica.bnf.fr/{ARK}</dc:identifier>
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
        id="gallica_presse_images_items",
        name="Gallica (BnF) — Images de presse item-level",
        protocol=Protocol.SRU,
        base_url=BASE,
        auth="none",
        license="varies",
        extra=extra,
    )


@pytest.mark.asyncio
async def test_search_parses_item_image_records():
    http = FakeHttp(SRU)
    connector = GallicaPresseImagesItemsConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=10)
    assert len(assets) == 1
    asset = assets[0]
    assert asset.source_id == "gallica_presse_images_items"
    assert asset.source_asset_id == ARK.split("/")[-1]
    assert asset.title == "Liquidation judiciaire Citroën, 21 décembre 1934"
    assert asset.creator == "Agence Meurisse"
    assert asset.year == 1934
    assert asset.description == "Faillite de l'usine automobile Citroën"
    assert asset.rights == "Domaine public"
    assert asset.page_url == f"https://gallica.bnf.fr/{ARK}"
    assert asset.image_url == f"https://gallica.bnf.fr/iiif/{ARK}/f1/full/full/0/native.jpg"
    assert asset.thumbnail_url == f"https://gallica.bnf.fr/iiif/{ARK}/f1/full/384,/0/native.jpg"
    assert asset.iiif_id == ARK
    # Types documentaires exposés et agence de presse détectée.
    assert asset.extra.get("types") == ["Image de presse", "photographie de presse"]
    assert asset.extra.get("agence") == "Agence Meurisse"
    assert "agence:Agence Meurisse" in asset.tags

    params = http.calls[0][1]["params"]
    assert params["operation"] == "searchRetrieve"
    assert 'gallica all "Citroën"' in params["query"]
    # Le filtre item-level « image » est forcé au niveau de la requête SRU.
    assert 'dc.type all "image"' in params["query"]
    assert params["maximumRecords"] == "10"


@pytest.mark.asyncio
async def test_search_ignores_records_without_ark():
    connector = GallicaPresseImagesItemsConnector(
        _descriptor(), FakeHttp(SRU.replace(ARK, "no-ark-here"))
    )
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_search_survives_malformed_xml():
    connector = GallicaPresseImagesItemsConnector(_descriptor(), FakeHttp("<not-xml"))
    assert await connector.search("Citroën") == []


@pytest.mark.asyncio
async def test_doc_type_is_overridable_via_extra():
    http = FakeHttp(SRU)
    connector = GallicaPresseImagesItemsConnector(_descriptor(doc_type="carte"), http)
    await connector.search("Citroën", limit=5)
    params = http.calls[0][1]["params"]
    assert 'dc.type all "carte"' in params["query"]


@pytest.mark.asyncio
async def test_limit_is_capped_for_sru():
    http = FakeHttp(SRU)
    connector = GallicaPresseImagesItemsConnector(_descriptor(), http)
    await connector.search("Citroën", limit=999)
    params = http.calls[0][1]["params"]
    assert params["maximumRecords"] == "50"


@pytest.mark.asyncio
async def test_creator_falls_back_to_detected_agency():
    # Aucun dc:creator : l'agence détectée ailleurs dans la fiche sert de repli.
    no_creator = SRU.replace(
        "<dc:creator>Agence Meurisse</dc:creator>", ""
    ).replace(
        "Faillite de l'usine automobile Citroën",
        "Agence Meurisse — faillite de l'usine automobile Citroën",
    )
    connector = GallicaPresseImagesItemsConnector(_descriptor(), FakeHttp(no_creator))
    assets = await connector.search("Citroën")
    assert assets[0].creator == "Agence Meurisse"
