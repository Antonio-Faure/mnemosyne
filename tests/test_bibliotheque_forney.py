"""Bibliothèque Forney connector: JSONP search, viewer pages, mapping (no network).

Les comptages du service de recherche sont figés ici pour la documentation :
mesurés en direct le 2026-12-17 (voir `extra.counts_2026_12_17` du descripteur,
`config/sources/bibliotheque_forney.yaml`) —

* Forney numérisé (`LocalisationLimit_s:FOR AND isDigitized_b:true`) : 44 791
  notices, dont 6 917 affiches (`ZMAT:Poster`) et 24 529 images numérisées ;
* `SOVAC` : 5 notices numérisées, **0 affiche** (aucune affiche SOVAC à Forney) ;
* `"vente à crédit"` : 224 ; `crédit automobile` : 740 ; `SOVAC automobile` : 5 ;
* `Citroën` : 452 notices numérisées dont **12 affiches**, et 2 sur 1920-1939.

Les tests ci-dessous rejouent ces réponses hors ligne : ils vérifient que le
connecteur envoie la requête documentée et qu'il lit le `numHits` renvoyé.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from mnemosyne.models import Protocol, SourceDescriptor
from mnemosyne.sources.bibliotheque_forney import (
    BibliothequeForneyConnector,
    build_fq,
    parse_jsonp,
    parse_picture_list,
)

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://bibliotheques-specialisees.paris.fr"
FORNEY = "LocalisationLimit_s:FOR AND isDigitized_b:true"
POSTERS = FORNEY + " AND ZMAT:Poster"
POSTERS_1920_1939 = POSTERS + " AND DateOfPublication:[1920 TO 1939]"

#: comptages mesurés en direct le 2026-12-17 : (requête CCL, fq) -> numHits
MEASURED_COUNTS = {
    ("SOVAC", FORNEY): 5,
    ("SOVAC", POSTERS): 0,
    ("SOVAC automobile", FORNEY): 5,
    ('"vente à crédit"', FORNEY): 224,
    ("crédit automobile", FORNEY): 740,
    ("Citroën", FORNEY): 452,
    ("Citroën", POSTERS): 12,
    ("Citroën", POSTERS_1920_1939): 2,
}


def _jsonp(payload: dict[str, Any], prefix: str = "cb") -> str:
    return f"{prefix}({json.dumps(payload)});"


class FakeResponse:
    def __init__(self, body: str):
        self.text = body


class FakeHttp:
    """Canned bodies for the three documented URLs; records every call.

    ``search`` is one payload (served for every page) or a list indexed by
    ``pageNo``; ``reader`` is the viewer body or a callable taking the URL.
    """

    def __init__(
        self,
        *,
        search: dict[str, Any] | list[dict[str, Any]] | None = None,
        reader: str | Any = "",
        toc: dict[str, Any] | None = None,
    ):
        if search is None:
            self.search_payloads: list[dict[str, Any]] = [{"numHits": 0, "results": []}]
        elif isinstance(search, list):
            self.search_payloads = search
        else:
            self.search_payloads = [search]
        self.reader = reader
        self.toc_payload = toc or {"section": []}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, *, params: Any = None, headers: Any = None, accept: str = ""):
        self.calls.append((url, dict(params or {})))
        if "imageReader.xhtml" in url:
            body = self.reader(url) if callable(self.reader) else self.reader
            return FakeResponse(body)
        page_no = int((params or {}).get("pageNo", 1))
        index = min(max(page_no, 1), len(self.search_payloads)) - 1
        return FakeResponse(_jsonp(self.search_payloads[index]))

    async def get_json(self, url: str, **kwargs: Any):
        self.calls.append((url, dict(kwargs.get("params") or {})))
        return self.toc_payload


def _descriptor(**extra: Any) -> SourceDescriptor:
    return SourceDescriptor(
        id="bibliotheque_forney",
        name="Bibliothèque Forney (Ville de Paris) — affiches publicitaires",
        protocol=Protocol.REST,
        base_url=BASE_URL,
        auth="none",
        license="Ville de Paris — domaine public ou sous droits",
        rights="Ville de Paris / Bibl. Forney — affichage direct, aucune copie",
        extra={"default_fq": FORNEY, "order": "score_DESC", "image_lookups": 2, **extra},
    )


def _record(**overrides: Any) -> dict[str, Any]:
    """One InMedia result: every value wrapped in `{"value": ...}` (as served)."""
    record: dict[str, Any] = {
        "id": {"value": "p::usmarcdef_0000830484"},
        "ark_s": {"value": "73873/pf0000830484"},
        "identifier_s": {"value": "73873/pf0000830484"},
        "title_display": {"value": "Citroën : [affiche]"},
        "creator_display": {"value": "Louÿs, Pierre"},
        "DateOfPublication": {"value": "1928"},
        "documentType_s": {"value": "Poster"},
        "ZMAT": {"value": "Poster"},
        "rightsHolder_t": {"value": "Ville de Paris / Bibl. Forney"},
        "rightsStatement_t": {"value": "RSVdP"},
        "rightsAccessConstraint_s": {"value": "1"},
        "digitizedCopyCallnumber_t": {"value": "AF 220683"},
        "subject_t": {"value": ["Automobiles Citroën", "Affiches publicitaires"]},
        "subjectGenre_display": {"value": "Affiches"},
        "note_t": {"value": "Affiche pour la marque Citroën."},
    }
    record.update(overrides)
    return record


def _periodical(**overrides: Any) -> dict[str, Any]:
    """A digitized issue of « Vendre » whose OCR mentions the S.O.V.A.C."""
    record: dict[str, Any] = {
        "id": {"value": "h::ark:/73873/pf0000553763/1930/n78"},
        "ark_s": {"value": "73873/pf0000553763/1930/n78"},
        "title_display": {"value": "Vendre : tout ce qui concerne la vente et la publicité"},
        "DateOfPublication": {"value": "1930"},
        "documentType_s": {"value": "PeriodicalIssue"},
        "rightsHolder_t": {"value": "Ville de Paris / Bibl. Forney"},
        "rightsStatement_t": {"value": "DP"},
        "rightsAccessConstraint_s": {"value": "0"},
        "digitizedCopyCallnumber_t": {"value": "PER E142"},
        "highlight_cd_pageText": {"value": "… la S.O.V.A.C. et le crédit automobile …"},
    }
    record.update(overrides)
    return record


def _reader_body(pages: int = 1, *, ocr: bool = False) -> str:
    items = [
        {
            "hiResimage": f"/in/dz/thumb/512/e70/65d/913/56854-{index}.jpg",
            "thumb": f"/in/dz/thumb/128/e70/65d/913/56854-{index}.jpg",
            "deepZoomManifest": f"/in/dz/563/56854-{index}.dz",
            "attachmentId": f"att-{index}",
            "ocrAvailable": ocr,
            "pagination": f"p.{index}",
            "pageTitle": f"Page {index}",
            "identifier": f"56854-{index}",
            "copyright": "Ville de Paris / Bibl. Forney",
        }
        for index in range(1, pages + 1)
    ]
    return (
        "<script>var pictureList = "
        + json.dumps(items, ensure_ascii=False)
        + "; var other = 1;</script>"
    )


# ── JSONP ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("prefix", ["cb", "fn", "callback_1", "$"])
def test_parse_jsonp_accepts_any_callback(prefix: str) -> None:
    payload = {"numHits": 5, "results": []}
    assert parse_jsonp(_jsonp(payload, prefix)) == payload


def test_parse_jsonp_reads_a_bare_body_and_rejects_garbage() -> None:
    assert parse_jsonp('{"numHits": 1}') == {"numHits": 1}
    assert parse_jsonp("") == {}
    with pytest.raises(ValueError):
        parse_jsonp("cb(not json);")


# ── filtres Solr ─────────────────────────────────────────────────────────
def test_build_fq_defaults_to_forney_digitized() -> None:
    assert build_fq(FORNEY, {}) == FORNEY


def test_build_fq_adds_posters_iconography_and_a_date_window() -> None:
    fq = build_fq(FORNEY, {"posters_only": True, "date_from": 1920, "date_to": 1939})
    assert fq == POSTERS_1920_1939
    assert build_fq(FORNEY, {"posters_only": True}) == POSTERS
    assert build_fq(FORNEY, {"iconography_only": True}).endswith(
        "AND documentTypeCluster_s:ClusterIconography"
    )


def test_build_fq_explicit_fq_overrides_the_default() -> None:
    assert build_fq(FORNEY, {"fq": POSTERS}) == POSTERS


# ── URLs ─────────────────────────────────────────────────────────────────
def test_urls_follow_the_portal_contract() -> None:
    connector = BibliothequeForneyConnector(_descriptor(), http=object())

    assert connector.record_url("73873/pf0000830484") == f"{BASE_URL}/ark:/73873/pf0000830484"
    assert connector.record_url("ark:/73873/pf0000830484") == (
        f"{BASE_URL}/ark:/73873/pf0000830484"
    )
    assert connector.record_url(None) is None
    assert connector.thumb_url("p::usmarcdef_0000830484") == (
        f"{BASE_URL}/in/rest/Thumb/image?id=p%3A%3Ausmarcdef_0000830484"
    )
    assert connector.image_reader_url("p::usmarcdef_0000830484", "73873/pf0000830484") == (
        f"{BASE_URL}/in/imageReader.xhtml?id=p%3A%3Ausmarcdef_0000830484"
        "&ark=%2Fark%3A%2F73873%2Fpf0000830484"
    )


# ── recherche ────────────────────────────────────────────────────────────
async def test_search_sends_the_documented_jsonp_query() -> None:
    http = FakeHttp(search={"numHits": 1, "results": [_record()]}, reader=_reader_body())
    connector = BibliothequeForneyConnector(_descriptor(), http)

    await connector.search("Citroën affiche", limit=5)

    url, params = http.calls[0]
    assert url == f"{BASE_URL}/in/rest/searchSVC/jsonp/geoquery"
    assert params["query"] == "Citroën affiche"
    assert params["qtype"] == "ccl"
    assert params["fq"] == FORNEY
    assert params["pageSize"] == "5"
    assert params["pageNo"] == "1"
    assert params["order"] == "score_DESC"
    assert params["gen"] == "2"
    assert params["fl"] == "*,score"
    assert params["facets"] == "true"
    assert params["addSearchRestrictions"] == "true"
    assert params["updateHistory"] == "false"
    assert params["callback"] == "cb"


async def test_search_normalizes_a_forney_poster_into_an_asset() -> None:
    http = FakeHttp(search={"numHits": 1, "results": [_record()]}, reader=_reader_body())
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=1)

    assert len(assets) == 1
    asset = assets[0]
    assert asset.source_id == "bibliotheque_forney"
    assert asset.source_asset_id == "p::usmarcdef_0000830484"
    assert asset.title == "Citroën : [affiche]"
    assert asset.creator == "Louÿs, Pierre"
    assert asset.date_text == "1928"
    assert asset.year == 1928
    # RSVdP → « sous droits », et la mention de l'institution
    assert asset.license == "sous droits"
    assert asset.rights == "Ville de Paris / Bibl. Forney — sous droits"
    # pas de IIIF : la fiche publique + l'affichage direct de la visionneuse
    assert asset.iiif_id is None
    assert asset.page_url == f"{BASE_URL}/ark:/73873/pf0000830484"
    assert asset.thumbnail_url == (
        f"{BASE_URL}/in/rest/Thumb/image?id=p%3A%3Ausmarcdef_0000830484"
    )
    assert asset.image_url == f"{BASE_URL}/in/dz/thumb/512/e70/65d/913/56854-1.jpg"
    assert asset.extra["ark"] == "73873/pf0000830484"
    assert asset.extra["reference_code"] == "AF 220683"
    assert asset.extra["document_type"] == "Poster"
    assert asset.extra["rights_code"] == "RSVdP"
    assert asset.extra["rights_holder"] == "Ville de Paris / Bibl. Forney"
    assert asset.extra["access_constraint"] == "1"
    assert asset.extra["subjects"] == ["Automobiles Citroën", "Affiches publicitaires"]
    assert asset.extra["pages"] == 1
    assert asset.extra["is_hotlink"] is True
    assert asset.extra["iiif"] is False
    assert asset.extra["attribution"] == "Ville de Paris / Bibl. Forney"
    assert "genre:affiches" in asset.tags
    assert "type:poster" in asset.tags


async def test_search_reads_a_periodical_issue_and_its_ocr() -> None:
    http = FakeHttp(
        search={"numHits": 1, "results": [_periodical()]},
        reader=_reader_body(122, ocr=True),
    )
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assets = await connector.search("SOVAC", limit=1)

    asset = assets[0]
    assert asset.extra["ark"] == "73873/pf0000553763/1930/n78"
    assert asset.extra["pages"] == 122
    assert asset.extra["ocr_available"] is True
    assert "S.O.V.A.C." in asset.extra["ocr_highlight"]
    assert asset.license == "domaine public"
    assert asset.page_url == f"{BASE_URL}/ark:/73873/pf0000553763/1930/n78"

    reader_url = next(url for url, _ in http.calls if "imageReader.xhtml" in url)
    query = parse_qs(urlparse(reader_url).query)
    assert query["id"] == ["h::ark:/73873/pf0000553763/1930/n78"]
    assert query["ark"] == ["/ark:/73873/pf0000553763/1930/n78"]


async def test_search_resolves_the_full_image_for_the_first_lookups_only() -> None:
    records = [
        _record(
            id={"value": f"p::usmarcdef_00008304{index:02d}"},
            ark_s={"value": f"73873/pf00008304{index:02d}"},
            identifier_s={"value": f"73873/pf00008304{index:02d}"},
        )
        for index in range(4)
    ]
    http = FakeHttp(search={"numHits": 4, "results": records}, reader=_reader_body())
    connector = BibliothequeForneyConnector(_descriptor(), http)  # image_lookups: 2

    assets = await connector.search("Citroën", limit=4)

    assert len(assets) == 4
    assert all(asset.image_url for asset in assets[:2])
    assert all(asset.image_url is None for asset in assets[2:])
    assert all(asset.thumbnail_url for asset in assets)
    reader_calls = [url for url, _ in http.calls if "imageReader.xhtml" in url]
    assert len(reader_calls) == 2


async def test_search_can_skip_the_viewer_lookups() -> None:
    http = FakeHttp(search={"numHits": 1, "results": [_record()]})
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=1, resolve_images=False)

    assert assets[0].image_url is None
    assert all("imageReader.xhtml" not in url for url, _ in http.calls)


async def test_search_pages_through_the_service_and_skips_idless_records() -> None:
    first = [_record(), {"title_display": {"value": "notice sans id"}}]
    second = [
        _record(
            id={"value": "p::usmarcdef_0000822974"},
            ark_s={"value": "73873/pf0000822974"},
            identifier_s={"value": "73873/pf0000822974"},
            title_display={"value": "Exposition des voitures Citroën : [affiche]"},
            DateOfPublication={"value": "1925"},
        )
    ]
    http = FakeHttp(
        search=[{"numHits": 3, "results": first}, {"numHits": 3, "results": second}],
        reader=_reader_body(),
    )
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assets = await connector.search("Citroën", limit=2, resolve_images=False)

    assert [asset.source_asset_id for asset in assets] == [
        "p::usmarcdef_0000830484",
        "p::usmarcdef_0000822974",
    ]
    assert [params.get("pageNo") for _, params in http.calls] == ["1", "2"]


# ── comptages mesurés ────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("query", "fq", "num_hits"),
    [(query, fq, hits) for (query, fq), hits in MEASURED_COUNTS.items()],
)
async def test_count_reads_the_num_hits_of_a_measured_query(
    query: str, fq: str, num_hits: int
) -> None:
    http = FakeHttp(search={"numHits": num_hits, "results": []})
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assert await connector.count(query, fq=fq) == num_hits

    _, params = http.calls[0]
    assert params["query"] == query
    assert params["fq"] == fq
    assert params["pageSize"] == "1"


async def test_count_uses_the_poster_and_date_filters() -> None:
    http = FakeHttp(search={"numHits": 2, "results": []})
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assert await connector.count(
        "Citroën", posters_only=True, date_from=1920, date_to=1939
    ) == 2

    _, params = http.calls[0]
    assert params["fq"] == POSTERS_1920_1939


# ── notice et visionneuse ────────────────────────────────────────────────
async def test_get_item_queries_the_id_without_the_catalogue_filter() -> None:
    http = FakeHttp(search={"numHits": 1, "results": [_record()]})
    connector = BibliothequeForneyConnector(_descriptor(), http)

    asset = await connector.get_item("p::usmarcdef_0000830484")

    assert asset is not None
    assert asset.title == "Citroën : [affiche]"
    assert asset.year == 1928
    assert asset.extra["reference_code"] == "AF 220683"
    _, params = http.calls[0]
    assert params["query"] == 'id:"p::usmarcdef_0000830484"'
    assert "fq" not in params


async def test_get_item_returns_none_when_the_id_is_unknown() -> None:
    http = FakeHttp(search={"numHits": 0, "results": []})
    connector = BibliothequeForneyConnector(_descriptor(), http)

    assert await connector.get_item("p::usmarcdef_0000000000") is None


async def test_get_pages_returns_the_single_page_of_a_poster() -> None:
    http = FakeHttp(reader=_reader_body())
    connector = BibliothequeForneyConnector(_descriptor(), http)

    pages = await connector.get_pages("p::usmarcdef_0000830484", "73873/pf0000830484")

    assert len(pages) == 1
    assert pages[0]["page"] == 1
    assert pages[0]["hi_res_image"] == f"{BASE_URL}/in/dz/thumb/512/e70/65d/913/56854-1.jpg"
    assert pages[0]["pagination"] == "p.1"
    assert pages[0]["ocr_available"] is False


async def test_get_pages_returns_every_page_of_a_periodical_issue() -> None:
    http = FakeHttp(reader=_reader_body(122, ocr=True))
    connector = BibliothequeForneyConnector(_descriptor(), http)

    pages = await connector.get_pages("h::ark:/73873/pf0000553763/1930/n78")

    assert len(pages) == 122
    assert pages[-1]["page"] == 122
    assert all(page["ocr_available"] for page in pages)


def test_parse_picture_list_survives_a_non_strict_js_literal() -> None:
    body = "var pictureList = [ {hiResimage: '/in/dz/thumb/512/a-1.jpg', } ];"
    pages = parse_picture_list(body, BASE_URL)

    assert len(pages) == 1
    assert pages[0]["hi_res_image"] == f"{BASE_URL}/in/dz/thumb/512/a-1.jpg"


def test_parse_picture_list_ignores_a_body_without_a_viewer() -> None:
    assert parse_picture_list("<p>Rien à voir</p>", BASE_URL) == []


async def test_toc_reads_the_sections_of_a_periodical_issue() -> None:
    http = FakeHttp(
        toc={
            "section": [
                {
                    "imageLink": "/in/dz/thumb/512/a-1.jpg",
                    "thumb": "/in/dz/thumb/128/a-1.jpg",
                    "pagination": "p. 1",
                    "page": "1",
                    "position": 1,
                }
            ]
        }
    )
    connector = BibliothequeForneyConnector(_descriptor(), http)

    entries = await connector.toc("h::ark:/73873/pf0000553763/1930/n78")

    assert entries[0]["image_url"] == f"{BASE_URL}/in/dz/thumb/512/a-1.jpg"
    assert entries[0]["pagination"] == "p. 1"
    _, params = http.calls[0]
    assert params == {"id": "h::ark:/73873/pf0000553763/1930/n78", "includeGalleryImages": "false"}


# ── descripteur ──────────────────────────────────────────────────────────
def test_descriptor_declares_a_keyless_rest_jsonp_source() -> None:
    raw = yaml.safe_load(
        (ROOT / "config" / "sources" / "bibliotheque_forney.yaml").read_text(encoding="utf-8")
    )

    assert raw["id"] == "bibliotheque_forney"
    assert raw["protocol"] == "rest"
    assert raw["auth"] == "none"
    assert raw["base_url"] == BASE_URL
    assert raw["extra"]["default_fq"] == FORNEY
    assert raw["extra"]["poster_fq"] == "ZMAT:Poster"
    assert raw["extra"]["iiif"] is False
    assert raw["extra"]["attribution"] == "Ville de Paris / Bibl. Forney"
    assert raw["extra"]["counts_2026_12_17"]["sovac_forney_posters"] == 0
    assert raw["extra"]["counts_2026_12_17"]["citroen_forney_posters"] == 12
