"""Gallica (BnF) — presse au niveau page/article.

Source presse canonique du catalogue. Elle ne remplace pas `gallica` (notices
générales), `gallica_agences_photos` (photos d'agences) ni
`gallica_estampes_affiches` : elle descend au **numéro daté puis à la page OCR**
d'une coupure de presse.

Chaîne 100 % officielle et programmatique :

1. **SRU** restreint au type documentaire ``fascicule`` et **décollapsé**
   (``collapsing=false``) : un enregistrement par numéro (ark ``bpt6k…``) au
   lieu de la notice de périodique repliée.
2. **ContentSearch** officiel (``/services/ContentSearch``) pour localiser les
   pages OCR qui contiennent la requête ; le schéma réel est
   ``<item><p_id>PAG_4</p_id><content>…</content></item>``.
3. **IIIF** pour exposer l'image de la page trouvée (``/f4/full/full/…``).

Aucun scraping HTML, aucun proxy, aucun miroir. Le 403 Cloudflare est traité par
la session Chrome locale (``HttpClient``), jamais contourné.
"""

from __future__ import annotations

import html
import re
import unicodedata
import xml.etree.ElementTree as ET

import httpx

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")
_PAGE_ID_RE = re.compile(r"\bPAG_(\d+)\b", re.IGNORECASE)
_DIGITS_RE = re.compile(r"(\d+)")

_DEFAULT_DOC_TYPE = "fascicule"
_DEFAULT_COLLAPSING = "false"
_DEFAULT_CONTENT_SEARCH_URL = "https://gallica.bnf.fr/services/ContentSearch"
_DEFAULT_IIIF_BASE = "https://gallica.bnf.fr/iiif"
_DEFAULT_VIEWER_BASE = "https://gallica.bnf.fr"
_DEFAULT_MAX_ISSUES = 6
_DEFAULT_MAX_PAGES_PER_ISSUE = 3

_PERIODICAL_FIELDS = ("source", "relation", "isPartOf")

#: Very common French/English words that must not become the OCR anchor.
_STOPWORDS = frozenset(
    {
        "les", "des", "une", "aux", "and", "the", "of", "for", "with",
        "pour", "avec", "dans", "sur", "par", "que", "qui", "son", "sa",
        "ses", "est", "et", "de", "du", "la", "le", "un", "en", "au",
        "ce", "ces", "cet", "cette", "il", "elle", "ils", "elles",
        "a", "à", "d", "l", "s", "y",
    }
)


def _fold(value: str) -> str:
    """Lowercase and strip accents for OCR token comparisons."""
    text = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


def _query_tokens(query: str) -> list[tuple[str, str]]:
    """(folded, original) significant tokens, longest first."""
    raw = re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]{2,}", query or "")
    tokens: list[tuple[str, str]] = []
    for value in raw:
        folded = _fold(value)
        if folded in _STOPWORDS:
            continue
        if re.fullmatch(r"(?:1[5-9]\d{2}|20\d{2})", folded):
            # Years are handled by the SRU dc.date filter, not the OCR snippet.
            continue
        tokens.append((folded, value))
    return tokens


def _anchor_token(query: str) -> str | None:
    """Most specific OCR anchor, or None when the query has only short tokens."""
    tokens = _query_tokens(query)
    if not tokens:
        return None
    long_tokens = [item for item in tokens if len(item[0]) >= 3]
    if not long_tokens:
        return None
    # Proper nouns (Citroën, Javel, Michelin) are better anchors than "plan".
    for folded, original in long_tokens:
        if original[:1].isupper():
            return folded
    return max(long_tokens, key=lambda item: len(item[0]))[0]


def _contains_token(text: str, token: str) -> bool:
    return re.search(
        r"(?<![0-9a-z])" + re.escape(token) + r"(?![0-9a-z])", _fold(text)
    ) is not None


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out: list[str] = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def _first_text(elem: ET.Element, name: str) -> str:
    values = _texts(elem, name)
    return values[0] if values else ""


def _is_document_ark(ark: str) -> bool:
    """True for an issue ark (``bpt6k…``), False for a catalogue notice (``cb…``)."""
    ident = ark.rsplit("/", 1)[-1].lower()
    return not ident.startswith("cb")


def _clean_snippet(value: str) -> str:
    """Decode the double-escaped OCR fragment and drop its HTML highlight tags."""
    text = html.unescape(html.unescape(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    # Keep enough text for the anchor check; _build_asset truncates the display.
    return " ".join(text.split())[:4000]


class GallicaPresseConnector(Connector):
    """Press issues from SRU, then OCR page location via ContentSearch + IIIF."""

    def _doc_type(self) -> str:
        raw = self.descriptor.extra.get("doc_type") or _DEFAULT_DOC_TYPE
        return str(raw).strip() or _DEFAULT_DOC_TYPE

    def _collapsing(self) -> str:
        raw = self.descriptor.extra.get("collapsing", _DEFAULT_COLLAPSING)
        if raw is True:
            return "true"
        if raw is False:
            return "false"
        return str(raw).strip() or _DEFAULT_COLLAPSING

    @property
    def _content_search_url(self) -> str:
        return str(
            self.descriptor.extra.get("content_search_url")
            or _DEFAULT_CONTENT_SEARCH_URL
        )

    @property
    def _iiif_base(self) -> str:
        return str(
            self.descriptor.extra.get("iiif_base") or _DEFAULT_IIIF_BASE
        ).rstrip("/")

    @property
    def _viewer_base(self) -> str:
        return str(
            self.descriptor.extra.get("viewer_base") or _DEFAULT_VIEWER_BASE
        ).rstrip("/")

    def _max_issues(self) -> int:
        try:
            return max(1, int(self.descriptor.extra.get("max_issues", _DEFAULT_MAX_ISSUES)))
        except (TypeError, ValueError):
            return _DEFAULT_MAX_ISSUES

    def _max_pages(self) -> int:
        try:
            return max(
                1,
                int(
                    self.descriptor.extra.get(
                        "max_pages_per_issue", _DEFAULT_MAX_PAGES_PER_ISSUE
                    )
                ),
            )
        except (TypeError, ValueError):
            return _DEFAULT_MAX_PAGES_PER_ISSUE

    @staticmethod
    def _date_clause(filters: dict) -> str:
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from is not None or date_to is not None:
            if date_from is not None and date_to is not None:
                if str(date_from) == str(date_to):
                    return f' and (dc.date all "{date_from}")'
                return (
                    f' and (dc.date >= "{date_from}" and dc.date <= "{date_to}")'
                )
            if date_from is not None:
                return f' and (dc.date >= "{date_from}")'
            return f' and (dc.date <= "{date_to}")'
        value = filters.get("year") or filters.get("date")
        if value is None:
            return ""
        term = str(value).strip().replace('"', "")
        return f' and (dc.date all "{term}")' if term else ""

    def _build_cql(self, query: str, filters: dict) -> str:
        term = " ".join(str(query).replace('"', " ").split())
        cql = f'(gallica all "{term}") and (dc.type all "{self._doc_type()}")'
        cql += self._date_clause(filters)
        return cql

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        if not query or not query.strip() or limit <= 0:
            return []
        cql = self._build_cql(query, filters)
        # Many issues won't contain the query in their OCR: fetch a little more
        # than requested, bounded by the source's cap.
        fetch_limit = min(max(limit * 2, 10), 50)
        records = await self._sru_records(cql, limit=fetch_limit)
        if not records:
            return []

        anchor = _anchor_token(query)
        if anchor is None:
            # Queries made only of two-letter model names cannot be matched
            # reliably through Gallica OCR; returning arbitrary pages is worse.
            return []
        assets: list[Asset] = []
        seen: set[tuple[str, int]] = set()
        for short, meta in records[: self._max_issues()]:
            if len(assets) >= limit:
                break
            pages = await self._locate_pages(short, query)
            kept = 0
            for page, snippet in pages:
                if len(assets) >= limit:
                    break
                if not _contains_token(snippet, anchor):
                    continue
                key = (short, page)
                if key in seen:
                    continue
                seen.add(key)
                assets.append(self._build_asset(short, meta, page, snippet))
                kept += 1
                if kept >= self._max_pages():
                    break
        return assets

    async def _sru_records(self, cql: str, *, limit: int) -> list[tuple[str, dict]]:
        params = {
            "operation": "searchRetrieve",
            "version": "1.2",
            "query": cql,
            "maximumRecords": str(min(max(limit, 1), 50)),
            "startRecord": "1",
            "collapsing": self._collapsing(),
        }
        resp = await self.http.get(
            self.descriptor.base_url,
            params=params,
            accept="application/xml, text/xml;q=0.9, */*;q=0.5",
        )
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        records: list[tuple[str, dict]] = []
        for record in root.iter():
            if _localname(record.tag) != "record":
                continue
            parsed = self._parse_record(record)
            if parsed:
                records.append(parsed)
        return records

    def _parse_record(self, record: ET.Element) -> tuple[str, dict] | None:
        identifiers = [i for i in _texts(record, "identifier") if _ARK_RE.search(i)]
        ark: str | None = None
        page_url: str | None = None
        for ident in identifiers:
            match = _ARK_RE.search(ident)
            if match and _is_document_ark(match.group(1)):
                ark = match.group(1)
                page_url = ident
                break
        if not ark or not page_url:
            return None
        short = ark.rsplit("/", 1)[-1]
        dates = _texts(record, "date")
        meta = {
            "ark": ark,
            "short": short,
            "page_url": page_url,
            "title": _first_text(record, "title"),
            "date": dates[0] if dates else "",
            "creator": _first_text(record, "creator") or None,
            "description": _first_text(record, "description"),
            "rights": _first_text(record, "rights") or None,
            "periodical": self._detect_periodical(record),
        }
        return short, meta

    async def _locate_pages(self, short: str, query: str) -> list[tuple[int, str]]:
        try:
            resp = await self.http.get(
                self._content_search_url,
                params={"ark": short, "query": query},
                accept="application/xml, text/xml;q=0.9, */*;q=0.5",
            )
        except httpx.HTTPError:
            # A secondary ContentSearch failure must not discard the other issues.
            return []
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        pages: dict[int, str] = {}
        for item in root.iter():
            if _localname(item.tag) != "item":
                continue
            page = self._page_number(item)
            if page is None:
                continue
            pages.setdefault(page, self._snippet(item))
        return sorted(pages.items())

    @staticmethod
    def _page_number(item: ET.Element) -> int | None:
        for name in ("p_id", "page", "number", "n"):
            for value in _texts(item, name):
                match = _PAGE_ID_RE.search(value) or _DIGITS_RE.search(value)
                if match:
                    return int(match.group(1))
        return None

    @staticmethod
    def _snippet(item: ET.Element) -> str:
        for name in ("content", "highlight", "text", "extrait"):
            value = _first_text(item, name)
            if value:
                return _clean_snippet(value)
        return ""

    def _build_asset(
        self, short: str, meta: dict, page: int, snippet: str
    ) -> Asset:
        title = meta.get("title") or ""
        date_text = meta.get("date") or ""
        display_title = (
            f"{title} — {date_text} (p. {page})"
            if date_text
            else f"{title} (p. {page})"
        )
        iiif = self._iiif_base
        viewer = self._viewer_base
        extra: dict[str, object] = {
            "source": "gallica-sru-contentsearch",
            "doc_type": self._doc_type(),
            "document_type": "press",
            "fascicule": short,
            "fascicule_url": f"{viewer}/ark:/12148/{short}/date",
            "page": page,
            "fascicule_date": date_text or None,
        }
        if meta.get("periodical"):
            extra["periodique"] = meta["periodical"]
        if snippet:
            extra["snippet"] = snippet[:280]

        return Asset.build(
            self.id,
            f"{short}_f{page}",
            title=display_title,
            description=snippet[:280] or meta.get("description") or "",
            creator=meta.get("creator"),
            date_text=date_text or None,
            year=parse_year(date_text or None),
            rights=meta.get("rights") or self.descriptor.rights,
            license=self.descriptor.license,
            page_url=f"{viewer}/ark:/12148/{short}/f{page}.item",
            image_url=f"{iiif}/ark:/12148/{short}/f{page}/full/full/0/native.jpg",
            thumbnail_url=f"{iiif}/ark:/12148/{short}/f{page}/full/384,/0/native.jpg",
            iiif_id=meta.get("ark") or f"ark:/12148/{short}",
            tags=["presse:page"],
            extra=extra,
        )

    @staticmethod
    def _detect_periodical(record: ET.Element) -> str | None:
        for name in _PERIODICAL_FIELDS:
            for text in _texts(record, name):
                match = _ARK_RE.search(text)
                if match and not _is_document_ark(match.group(1)):
                    return match.group(1)
        return None
