"""Bibliothèque Forney (Ville de Paris) — affiches publicitaires (JSONP InMedia).

La Bibliothèque Forney (1 rue du Figuier, 75004 Paris) est, avec la BnF, l'un
des trois grands conservatoires français de l'affiche. Son catalogue est publié
par le portail des bibliothèques spécialisées et patrimoniales de la Ville de
Paris (``https://bibliotheques-specialisees.paris.fr``, ARK ``ark:/73873/...``).

Accès retenus (chemins vérifiés en direct, sans clé ni compte) :

* **recherche** — ``GET /in/rest/searchSVC/jsonp/geoquery`` (JSONP public) :
  ``query=`` en CCL, ``fq=`` Solr, ``pageNo``/``pageSize``, ``order``,
  ``callback``. C'est la seule voie de recherche : l'API du SPA
  (``POST /in/rest/api/search``) exige une signature serveur et répond
  ``InvalidSession`` — elle n'est jamais appelée.
* **vignette** — ``GET /in/rest/Thumb/image?id=<id>`` (image/jpg public).
* **visionneuse** — ``GET /in/imageReader.xhtml?id=<id>&ark=/ark:/<ark>`` : la
  page publique contient ``var pictureList = [...]`` dont ``hiResimage`` donne
  l'URL de l'image en pleine résolution (une affiche = 1 page, un périodique =
  autant de pages que de numérisations).
* **sommaire** — ``GET /in/rest/KUModelSVC/TOC?id=<id>`` (périodiques).

Pas de IIIF (les chemins IIIF renvoient la coquille du SPA) : ``iiif_id`` reste
``None`` et l'image est **affichée directement** depuis le site de
l'institution, sans copie ni ré-hébergement, avec la mention « Ville de Paris /
Bibl. Forney ». Seule la visionneuse publique est lue, jamais une page de
résultats du site.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlencode

from mnemosyne.connectors.base import Connector
from mnemosyne.logger import get_logger
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

log = get_logger("sources.bibliotheque_forney")

#: chemins du portail (le site est la `base_url` du descripteur)
SEARCH_PATH = "/in/rest/searchSVC/jsonp/geoquery"
THUMB_PATH = "/in/rest/Thumb/image"
IMAGE_READER_PATH = "/in/imageReader.xhtml"
TOC_PATH = "/in/rest/KUModelSVC/TOC"

#: filtre par défaut : catalogue Forney (`LocalisationLimit_s:FOR`), numérisés
DEFAULT_FQ = "LocalisationLimit_s:FOR AND isDigitized_b:true"
#: filtre « affiches » (6 917 affiches numérisées au 2026-12-17)
POSTER_FQ = "ZMAT:Poster"
#: filtre « images numérisées » (24 529 au 2026-12-17)
ICONOGRAPHY_FQ = "documentTypeCluster_s:ClusterIconography"
#: `order` par défaut (les `date_sort` renvoient 0 hit)
ORDER_SCORE = "score_DESC"

MAX_PAGE_SIZE = 500
MAX_PAGES = 10
#: visionneuses ouvertes par recherche pour résoudre l'image pleine résolution
DEFAULT_IMAGE_LOOKUPS = 8

#: en-tête Accept neutre : la visionneuse renvoie une page du SPA (pas de JSON)
ACCEPT_ANY = "*/*"

#: `rightsStatement_t` → libellé affiché (clés en majuscules)
RIGHTS_LABELS = {"DP": "domaine public", "RSVDP": "sous droits"}
ATTRIBUTION = "Ville de Paris / Bibl. Forney"
RIGHTS_PAGE = (
    "https://bibliotheques-specialisees.paris.fr/infos-et-services/diffusion-des-images"
)

_PICTURE_LIST = re.compile(r"pictureList\s*=\s*\[")
_HIRES_FALLBACK = re.compile(r"""hiResimage\s*:\s*['"]([^'"]+)['"]""")


# ── JSONP / champs InMedia ────────────────────────────────────────────────
def parse_jsonp(text: str) -> Any:
    """Decode the JSONP body of the search service (`cb({...})` or `fn({...})`)."""
    body = (text or "").strip().lstrip("\ufeff")
    if not body:
        return {}
    if body[0] not in "{[":
        start, end = body.find("("), body.rfind(")")
        if start != -1 and end > start:
            body = body[start + 1 : end].strip()
    return json.loads(body)


def _flatten(raw: Any) -> list[str]:
    """InMedia wraps every value in `{"value": ...}`; return the text values."""
    if raw is None:
        return []
    if isinstance(raw, dict):
        return _flatten(raw.get("value")) if "value" in raw else []
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for item in raw:
            out.extend(_flatten(item))
        return out
    if isinstance(raw, bool):
        return ["true" if raw else "false"]
    text = str(raw).strip()
    return [text] if text and text.lower() not in {"none", "null"} else []


def field_values(record: dict[str, Any], *names: str) -> list[str]:
    """Values of the first non-empty field among ``names`` (multi-valued safe)."""
    for name in names:
        values = _flatten(record.get(name))
        if values:
            return values
    return []


def field_text(record: dict[str, Any], *names: str) -> str | None:
    """First text value of the first non-empty field among ``names``."""
    values = field_values(record, *names)
    return values[0] if values else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def absolute_url(url: str | None, base_url: str) -> str | None:
    """Root-relative viewer URLs of the portal made absolute."""
    if not url:
        return None
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return f"{base_url.rstrip('/')}/{url.lstrip('/')}"


def ark_from_id(source_asset_id: str) -> str | None:
    """`h::ark:/73873/pf0000553763/1930/n78` → `73873/pf0000553763/1930/n78`."""
    marker = "ark:/"
    index = source_asset_id.find(marker)
    if index == -1:
        return None
    suffix = source_asset_id[index + len(marker) :].strip("/")
    return suffix or None


# ── filtres Solr ──────────────────────────────────────────────────────────
def build_fq(default_fq: str, filters: dict[str, Any]) -> str:
    """Solr `fq` from the descriptor default plus the caller's filters.

    An explicit ``fq`` replaces the default (full override, as in the measured
    probe queries); ``posters_only``/``iconography_only``/``date_from``/
    ``date_to`` are AND-ed onto the default; ``extra_fq`` appends a raw clause.
    """
    explicit = filters.get("fq")
    if explicit:
        return str(explicit)
    clauses = [default_fq] if default_fq else []
    if filters.get("posters_only") or filters.get("posters"):
        clauses.append(POSTER_FQ)
    if filters.get("iconography_only"):
        clauses.append(ICONOGRAPHY_FQ)
    date_from = filters.get("date_from")
    date_to = filters.get("date_to")
    if date_from or date_to:
        clauses.append(f"DateOfPublication:[{date_from or '*'} TO {date_to or '*'}]")
    extra = filters.get("extra_fq")
    if extra:
        clauses.append(str(extra))
    return " AND ".join(clause for clause in clauses if clause)


# ── visionneuse : `var pictureList = [...]` ───────────────────────────────
def _array_blob(text: str, start: int) -> str | None:
    """Balanced `[...]` literal starting at ``start`` (quote aware)."""
    depth = 0
    quote: str | None = None
    index = start
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
        index += 1
    return None


def _load_picture_list(body: str) -> list[Any]:
    match = _PICTURE_LIST.search(body)
    if not match:
        return []
    blob = _array_blob(body, match.end() - 1)
    if blob is None:
        return []
    try:
        data = json.loads(blob)
    except ValueError:
        # JS object literals are not always strict JSON: keep the image URLs
        return [{"hiResimage": url} for url in _HIRES_FALLBACK.findall(blob)]
    return data if isinstance(data, list) else []


def parse_picture_list(body: str, base_url: str = "") -> list[dict[str, Any]]:
    """Normalize the viewer pages: image, vignette, OCR flag, pagination."""
    pages: list[dict[str, Any]] = []
    for index, page in enumerate(_load_picture_list(body or ""), start=1):
        if not isinstance(page, dict):
            continue
        pages.append(
            {
                "page": index,
                "hi_res_image": absolute_url(_text(page.get("hiResimage")), base_url),
                "thumbnail_url": absolute_url(_text(page.get("thumb")), base_url),
                "deep_zoom_manifest": absolute_url(
                    _text(page.get("deepZoomManifest")), base_url
                ),
                "ocr_available": bool(page.get("ocrAvailable")),
                "pagination": _text(page.get("pagination")),
                "page_title": _text(page.get("pageTitle")),
                "identifier": _text(page.get("identifier")),
                "copyright": _text(page.get("copyright")),
            }
        )
    return pages


class BibliothequeForneyConnector(Connector):
    """Connector for the Ville de Paris specialised libraries portal (Forney)."""

    # ── URLs ──────────────────────────────────────────────────────────────
    @property
    def site(self) -> str:
        return self.descriptor.base_url.rstrip("/")

    def _extra(self, key: str, default: Any = None) -> Any:
        return self.descriptor.extra.get(key, default)

    @staticmethod
    def _ark_suffix(ark: str | None) -> str | None:
        if not ark:
            return None
        suffix = ark.strip().removeprefix("/").removeprefix("ark:/").strip("/")
        return suffix or None

    def record_url(self, ark: str | None) -> str | None:
        """Public record page (`/ark:/73873/pf0000830484`) for an ARK suffix."""
        suffix = self._ark_suffix(ark)
        return f"{self.site}/ark:/{suffix}" if suffix else None

    def thumb_url(self, source_asset_id: str) -> str:
        """Public vignette (`/in/rest/Thumb/image?id=<id>`, image/jpg)."""
        return f"{self.site}{THUMB_PATH}?{urlencode({'id': source_asset_id})}"

    def image_reader_url(self, source_asset_id: str, ark: str | None = None) -> str:
        """Public viewer page that carries `pictureList` (image + OCR)."""
        params: dict[str, str] = {"id": source_asset_id}
        suffix = self._ark_suffix(ark)
        if suffix:
            params["ark"] = f"/ark:/{suffix}"
        return f"{self.site}{IMAGE_READER_PATH}?{urlencode(params)}"

    # ── bas niveau ────────────────────────────────────────────────────────
    def _fq(self, filters: dict[str, Any]) -> str:
        default = str(self._extra("default_fq", DEFAULT_FQ))
        return build_fq(default, filters)

    def _order(self, filters: dict[str, Any]) -> str:
        return str(filters.get("order") or self._extra("order", ORDER_SCORE))

    async def _query(
        self,
        query: str,
        *,
        fq: str,
        page_no: int = 1,
        page_size: int = 20,
        order: str = ORDER_SCORE,
    ) -> dict[str, Any]:
        """One JSONP call to the public search service."""
        params: dict[str, str] = {
            "query": query,
            "qtype": str(self._extra("qtype", "ccl")),
            "pageSize": str(page_size),
            "pageNo": str(page_no),
            "gen": str(self._extra("gen", 2)),
            "addSearchRestrictions": "true",
            "updateHistory": "false",
            "facets": str(self._extra("facets", "true")),
            "fl": str(self._extra("fl", "*,score")),
            "order": order,
            "callback": str(self._extra("callback", "cb")),
        }
        if fq:
            params["fq"] = fq
        response = await self.http.get(
            f"{self.site}{SEARCH_PATH}", params=params, accept=ACCEPT_ANY
        )
        payload = parse_jsonp(getattr(response, "text", "") or "")
        return payload if isinstance(payload, dict) else {}

    async def count(self, query: str, **filters: Any) -> int:
        """`numHits` of a CCL query under the documented `fq` filters."""
        payload = await self._query(
            query,
            fq=self._fq(filters),
            page_no=1,
            page_size=1,
            order=self._order(filters),
        )
        try:
            return int(payload.get("numHits") or 0)
        except (TypeError, ValueError):
            return 0

    async def get_item(self, source_asset_id: str) -> Asset | None:
        """One notice by its search id (`p::usmarcdef_...`, `h::ark:/73873/...`)."""
        payload = await self._query(f'id:"{source_asset_id}"', fq="", page_no=1, page_size=1)
        for record in payload.get("results") or []:
            asset = self.to_asset(record)
            if asset is not None:
                return asset
        return None

    async def get_pages(
        self, source_asset_id: str, ark: str | None = None
    ) -> list[dict[str, Any]]:
        """Pages of the public viewer (`hi_res_image`, vignette, OCR, pagination)."""
        response = await self.http.get(
            self.image_reader_url(source_asset_id, ark), accept=ACCEPT_ANY
        )
        return parse_picture_list(getattr(response, "text", "") or "", self.site)

    async def toc(self, source_asset_id: str) -> list[dict[str, Any]]:
        """Table of contents of a digitized periodical issue (`section[]`)."""
        params = {"id": source_asset_id, "includeGalleryImages": "false"}
        payload = await self.http.get_json(f"{self.site}{TOC_PATH}", params=params)
        entries: list[dict[str, Any]] = []
        for index, section in enumerate((payload or {}).get("section") or [], start=1):
            if not isinstance(section, dict):
                continue
            entries.append(
                {
                    "position": index,
                    "page": _text(section.get("page")),
                    "pagination": _text(section.get("pagination")),
                    "image_url": absolute_url(_text(section.get("imageLink")), self.site),
                    "thumbnail_url": absolute_url(_text(section.get("thumb")), self.site),
                }
            )
        return entries

    # ── recherche ─────────────────────────────────────────────────────────
    async def search(self, query: str, limit: int = 20, **filters: Any) -> list[Asset]:
        if limit <= 0:
            return []
        fq = self._fq(filters)
        order = self._order(filters)
        page_size = min(max(limit, 1), MAX_PAGE_SIZE)
        assets: list[Asset] = []
        page_no = 1
        while len(assets) < limit and page_no <= MAX_PAGES:
            payload = await self._query(
                query, fq=fq, page_no=page_no, page_size=page_size, order=order
            )
            results = payload.get("results") or []
            if not results:
                break
            for record in results:
                asset = self.to_asset(record)
                if asset is not None:
                    assets.append(asset)
                if len(assets) >= limit:
                    break
            if len(results) < page_size:
                break
            page_no += 1
        assets = assets[:limit]
        if filters.get("resolve_images", True):
            default_cap = self._extra("image_lookups", DEFAULT_IMAGE_LOOKUPS)
            cap = int(filters.get("image_lookups", default_cap))
            await self._resolve_images(assets, cap)
        return assets

    async def _resolve_images(self, assets: list[Asset], cap: int) -> None:
        """Fill `image_url` from the public viewer for the first `cap` results.

        The search service exposes no image URL; the viewer's `hiResimage` is
        the only public source of the full-size image. Each lookup is one
        request, hence the cap (politeness + the engine's 60 s per-source cap).
        """
        for asset in assets[: max(cap, 0)]:
            if asset.image_url:
                continue
            try:
                pages = await self.get_pages(asset.source_asset_id, asset.extra.get("ark"))
            except Exception as exc:  # noqa: BLE001 - one viewer must not break a search
                log.debug(
                    "forney: visionneuse illisible pour %s: %s", asset.source_asset_id, exc
                )
                continue
            if not pages:
                continue
            first = pages[0]
            if first.get("hi_res_image"):
                asset.image_url = first["hi_res_image"]
            if first.get("thumbnail_url") and not asset.thumbnail_url:
                asset.thumbnail_url = first["thumbnail_url"]
            asset.extra["pages"] = len(pages)
            asset.extra["ocr_available"] = bool(first.get("ocr_available"))

    # ── normalisation ─────────────────────────────────────────────────────
    def to_asset(self, record: dict[str, Any]) -> Asset | None:
        """Normalize one InMedia result into the canonical `Asset`."""
        if not isinstance(record, dict):
            return None
        source_asset_id = field_text(record, "id")
        if not source_asset_id:
            return None
        ark = field_text(record, "ark_s", "identifier_s") or ark_from_id(source_asset_id)
        date_text = field_text(record, "DateOfPublication")
        rights_code = field_text(record, "rightsStatement_t") or ""
        label = RIGHTS_LABELS.get(rights_code.upper())
        holder = field_text(record, "rightsHolder_t")
        document_type = field_text(record, "documentType_s", "ZMAT")
        genres = field_values(record, "subjectGenre_display")
        subjects = field_values(record, "subject_t")
        reference_code = field_text(record, "digitizedCopyCallnumber_t")
        ocr_highlight = field_text(record, "highlight_cd_pageText")
        rights = " — ".join(part for part in (holder, label) if part) or self.descriptor.rights
        tags = [f"genre:{genre.lower()}" for genre in genres]
        if document_type:
            tags.append(f"type:{document_type.lower()}")
        return Asset.build(
            self.id,
            source_asset_id,
            title=field_text(record, "title_display", "titleFull_display") or source_asset_id,
            description=field_text(record, "note_t", "highlight_cd_pageText") or "",
            creator=field_text(record, "creator_display"),
            date_text=date_text,
            year=parse_year(date_text),
            license=label or self.descriptor.license,
            rights=rights,
            page_url=self.record_url(ark),
            image_url=None,
            thumbnail_url=self.thumb_url(source_asset_id),
            iiif_id=None,
            tags=tags,
            extra={
                "ark": ark,
                "document_type": document_type,
                "reference_code": reference_code,
                "rights_code": rights_code or None,
                "rights_holder": holder,
                "access_constraint": field_text(record, "rightsAccessConstraint_s"),
                "subjects": subjects,
                "genre": genres,
                "parent": field_text(record, "parent_t"),
                "ocr_highlight": ocr_highlight,
                "attribution": str(self._extra("attribution", ATTRIBUTION)),
                "rights_page": str(self._extra("rights_page", RIGHTS_PAGE)),
                "is_hotlink": True,
                "iiif": False,
            },
        )
