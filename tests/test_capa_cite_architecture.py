"""CAPA (Cité de l'architecture et du patrimoine) IIIF connector — mocked, offline.

The manifest JSON shapes below mirror what the browser agent verified live
against `https://archiwebture.citedelarchitecture.fr` (one IIIF Presentation v2
manifest per ARK, canvases carrying a IIIF Image API v3 service, per-canvas
`ligeoRestrictedAccess`, `ligeoPermalink`, reuse terms in
`ligeoReUseProfil.content`, metadata keys varying with the fonds). A
non-digitised ARK answers the notice page on the manifest URL instead of JSON.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources import build_connector
from mnemosyne.sources.capa_cite_architecture import CapaCiteArchitectureConnector

SOURCES_DIR = Path(__file__).resolve().parents[1] / "config" / "sources"

NAAN = "43435"
BASE = "https://archiwebture.citedelarchitecture.fr"
SVC = f"{BASE}/iiif/DAO/BAH_6-C-042"


def _manifest_url(ark: str) -> str:
    return f"{BASE}/ark:/{NAAN}/{ark}/manifest"


def _canvas(index: int, *, restricted: bool = False, permalink: bool = True) -> dict:
    service = f"{SVC}_{index}.jpg"
    canvas = {
        "@id": f"{service}/canvas",
        "@type": "sc:Canvas",
        "label": f"Vue {index}",
        "width": 4000,
        "height": 3000,
        "images": [
            {
                "@type": "oa:Annotation",
                "resource": {
                    "@id": f"{service}/full/max/0/default.jpg",
                    "@type": "dctypes:Image",
                    "service": {
                        "@id": service,
                        "profile": "http://iiif.io/api/image/3/level2.json",
                    },
                },
            }
        ],
    }
    if permalink:
        canvas["ligeoPermalink"] = f"{BASE}/ark:/{NAAN}/725077/daogrp/{index}"
    if restricted:
        canvas["ligeoRestrictedAccess"] = True
    return canvas


def _manifest(
    ark: str,
    n_canvases: int,
    *,
    restricted: tuple[int, ...] = (),
    label: str = "6-C-042",
    metadata: list[dict] | None = None,
    related: bool = True,
) -> dict:
    canvases = [_canvas(i, restricted=(i in restricted)) for i in range(1, n_canvases + 1)]
    manifest = {
        "@context": "http://iiif.io/api/presentation/2/context.json",
        "@id": _manifest_url(ark),
        "@type": "sc:Manifest",
        "label": label,
        "metadata": metadata
        if metadata is not None
        else [
            {"label": "Fonds", "value": "Bétons armés Hennebique (BAH)"},
            {"label": "Légende", "value": "Vue de l'ensemble"},
            {"label": "Type de document", "value": "Photographie"},
            {"label": "Date", "value": "1930"},
        ],
        "attribution": "Centre d'archives d'architecture contemporaine",
        "ligeoReUseProfil": {
            "content": (
                "<p>Réutilisation soumise à l'autorisation de l'ayant droit. "
                "Citation obligatoire : cote, intitulé exact du fonds.</p>"
            )
        },
        "sequences": [{"@type": "sc:Sequence", "canvases": canvases}],
    }
    if related:
        manifest["related"] = f"{BASE}/ark:/{NAAN}/{ark}"
    return manifest


class FakeHttp:
    """Routes manifest URLs to canned JSON; nothing else may be requested."""

    def __init__(self, manifests: dict | None = None):
        self.manifests = manifests or {}
        self.get_json_calls: list[str] = []

    async def get_json(self, url: str, **kwargs):
        self.get_json_calls.append(url)
        if url not in self.manifests:
            raise RuntimeError(f"no manifest route for {url}")
        return self.manifests[url]


def _descriptor(**overrides) -> SourceDescriptor:
    base = {
        "id": "capa_cite_architecture",
        "name": "Cité de l'architecture et du patrimoine — CAPA",
        "institution": (
            "Cité de l'architecture et du patrimoine — Centre d'archives "
            "d'architecture contemporaine (CAPA)"
        ),
        "country": "FR",
        "protocol": Protocol.IIIF,
        "base_url": BASE,
        "auth": "none",
        "license": "Droits réservés — réutilisation soumise à l'autorisation de l'ayant droit",
        "rights": "CAPA — affichage en lien direct avec le service IIIF ; citation obligatoire",
        "seeds": [],
        "extra": {
            "ark_naan": NAAN,
            "manifest_pattern": f"{BASE}/ark:/{NAAN}/{{ark}}/manifest",
            "notice_pattern": f"{BASE}/ark:/{NAAN}/{{ark}}",
            "thumbnail_pattern": "{service}/square/200,/0/default.jpg",
            "attribution": "Centre d'archives d'architecture contemporaine",
            "image_size": "max",
        },
    }
    base.update(overrides)
    return SourceDescriptor(**base)


# -- registry / descriptor ------------------------------------------------


def test_build_connector_returns_capa() -> None:
    connector = build_connector(_descriptor(), FakeHttp())
    assert isinstance(connector, CapaCiteArchitectureConnector)


def test_real_descriptor_builds_capa_connector() -> None:
    raw = yaml.safe_load(
        (SOURCES_DIR / "capa_cite_architecture.yaml").read_text(encoding="utf-8")
    )
    assert raw["id"] == "capa_cite_architecture"
    assert raw["protocol"] == "iiif"
    # restrictive rights (private fonds): disabled until the project policy allows it
    assert raw.get("enabled", True) is False
    assert raw["license"]
    assert raw["rights"]
    assert raw["extra"]["ark_naan"] == NAAN
    assert raw["extra"]["manifest_pattern"].endswith("/manifest")
    # no HTML search: Anubis + robots.txt Disallow query strings (seeds + IIIF only)
    assert "search_url" not in raw["extra"]
    assert raw["seeds"]
    assert "SOVAC" in raw["notes"]
    assert raw["extra"]["sovac_gap"]["digitized"] is False
    assert len(raw["extra"]["sovac_gap"]["notices"]) == 2
    descriptor = SourceDescriptor(**raw)
    assert isinstance(build_connector(descriptor, FakeHttp()), CapaCiteArchitectureConnector)


# -- manifest parsing -----------------------------------------------------


@pytest.mark.asyncio
async def test_single_open_canvas_builds_one_record() -> None:
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 1)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    assets = await connector.search("", limit=10)
    assert len(assets) == 1
    asset = assets[0]
    assert asset.source_id == "capa_cite_architecture"
    assert asset.title == "6-C-042 — Vue de l'ensemble"
    assert asset.source_asset_id == f"{ark}#0"
    assert asset.image_url == f"{SVC}_1.jpg/full/max/0/default.jpg"
    assert asset.thumbnail_url == f"{SVC}_1.jpg/square/200,/0/default.jpg"
    assert asset.iiif_id == f"{SVC}_1.jpg"
    assert asset.page_url == f"{BASE}/ark:/{NAAN}/{ark}/daogrp/1"
    assert asset.license == connector.descriptor.license
    assert asset.rights == connector.descriptor.rights
    assert asset.year == 1930
    assert asset.width == 4000
    assert asset.height == 3000
    assert asset.extra["ark"] == ark
    assert asset.extra["cote"] == "6-C-042"
    assert asset.extra["fonds"] == "Bétons armés Hennebique (BAH)"
    assert asset.extra["notice"] == f"{BASE}/ark:/{NAAN}/{ark}"
    assert asset.extra["manifest"] == _manifest_url(ark)
    assert asset.extra["attribution"] == "Centre d'archives d'architecture contemporaine"
    assert asset.extra["metadata"]["Type de document"] == "Photographie"
    assert "ayant droit" in asset.extra["reuse_profile"]
    assert "<p>" not in asset.extra["reuse_profile"]


@pytest.mark.asyncio
async def test_metadata_keys_of_76_ifa_fonds() -> None:
    ark = "1026780.1026781"
    metadata = [
        {"label": "Contexte", "value": "Fonds 76 IFA"},
        {"label": "Contenu", "value": "Terrasse"},
        {"label": "Conditionnement", "value": "Boîte 42"},
    ]
    manifest = _manifest(ark, 1, label="76 IFA 2907/42", metadata=metadata)
    http = FakeHttp({_manifest_url(ark): manifest})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    (asset,) = await connector.search("")
    assert asset.title == "76 IFA 2907/42 — Terrasse"
    assert asset.description == "Fonds 76 IFA"
    assert asset.year is None


@pytest.mark.asyncio
async def test_canvases_are_flattened() -> None:
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 12)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    assets = await connector.search("", limit=100)
    assert len(assets) == 12
    assert len({a.source_asset_id for a in assets}) == 12
    assert all(a.image_url.endswith("/full/max/0/default.jpg") for a in assets)


@pytest.mark.asyncio
async def test_restricted_canvases_are_dropped() -> None:
    ark = "725081"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 4, restricted=(2, 4))})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    assets = await connector.search("")
    assert len(assets) == 2
    assert {a.source_asset_id for a in assets} == {f"{ark}#0", f"{ark}#2"}


@pytest.mark.asyncio
async def test_all_restricted_manifest_yields_no_record() -> None:
    ark = "725082"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 3, restricted=(1, 2, 3))})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)
    assert await connector.search("") == []


@pytest.mark.asyncio
async def test_missing_permalink_falls_back_to_notice_url() -> None:
    ark = "725091"
    manifest = _manifest(ark, 1, related=False)
    manifest["sequences"][0]["canvases"][0] = _canvas(1, permalink=False)
    connector = CapaCiteArchitectureConnector(
        _descriptor(seeds=[ark]), FakeHttp({_manifest_url(ark): manifest})
    )

    (asset,) = await connector.search("")
    assert asset.page_url == f"{BASE}/ark:/{NAAN}/{ark}"
    assert asset.extra["notice"] == f"{BASE}/ark:/{NAAN}/{ark}"


# -- non-digitised ARK / failures -----------------------------------------


@pytest.mark.asyncio
async def test_undigitised_ark_yields_no_record() -> None:
    """A non-digitised ARK answers the notice page: get_json fails, no crash."""
    ark = "789942"  # BAH-12-1930-41398, SOVAC: notice only, not digitised
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), FakeHttp({}))
    assert await connector.search("") == []


@pytest.mark.asyncio
async def test_non_manifest_payload_yields_no_record() -> None:
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): {"error": "not a manifest"}})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)
    assert await connector.search("") == []


@pytest.mark.asyncio
async def test_manifest_without_canvases_yields_no_record() -> None:
    ark = "725077"
    payload = {"@type": "sc:Manifest", "label": "6-C-042", "sequences": []}
    http = FakeHttp({_manifest_url(ark): payload})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)
    assert await connector.search("") == []


@pytest.mark.asyncio
async def test_manifest_failure_is_skipped_between_seeds() -> None:
    ok, broken = "725077", "789942"
    http = FakeHttp({_manifest_url(ok): _manifest(ok, 1)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[broken, ok]), http)

    assets = await connector.search("")
    assert [a.source_asset_id for a in assets] == [f"{ok}#0"]
    assert http.get_json_calls == [_manifest_url(broken), _manifest_url(ok)]


# -- seeds / politeness ---------------------------------------------------


@pytest.mark.asyncio
async def test_search_uses_only_seed_manifests() -> None:
    """No HTML search (Anubis + robots.txt Disallow): only curated ARK manifests."""
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 2)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    await connector.search("SOVAC")
    assert http.get_json_calls == [_manifest_url(ark)]


@pytest.mark.asyncio
async def test_no_seeds_yields_nothing() -> None:
    http = FakeHttp({})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[]), http)
    assert await connector.search("SOVAC") == []
    assert http.get_json_calls == []


@pytest.mark.asyncio
async def test_seeds_are_deduplicated_and_stripped() -> None:
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 1)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[f" {ark} ", ark]), http)

    assets = await connector.search("")
    assert len(assets) == 1
    assert http.get_json_calls == [_manifest_url(ark)]


@pytest.mark.asyncio
async def test_limit_is_respected() -> None:
    ark = "725077"
    http = FakeHttp({_manifest_url(ark): _manifest(ark, 12)})
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[ark]), http)

    assert len(await connector.search("", limit=3)) == 3


@pytest.mark.asyncio
async def test_search_stops_fetching_once_limit_is_reached() -> None:
    first, second = "725077", "725081"
    http = FakeHttp(
        {
            _manifest_url(first): _manifest(first, 5),
            _manifest_url(second): _manifest(second, 5),
        }
    )
    connector = CapaCiteArchitectureConnector(_descriptor(seeds=[first, second]), http)

    assets = await connector.search("", limit=2)
    assert len(assets) == 2
    assert http.get_json_calls == [_manifest_url(first)]
