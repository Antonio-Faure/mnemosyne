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

Aucun scraping HTML, aucun proxy, aucun miroir. BnF a migré ses API
publiques vers la passerelle ``openapi.bnf.fr`` ; les anciens hôtes
``gallica.bnf.fr`` sont bloqués par le challenge Cloudflare. Les points
d'accès officiels sont utilisés directement, avec le quota SRU respecté.
"""

from __future__ import annotations

import html
import re
import unicodedata
import xml.etree.ElementTree as ET

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.sources.gallica_common import (
    GALLICA_CONTENT_SEARCH_URL,
    GALLICA_IIIF_BASE,
    GALLICA_VIEWER_BASE,
    iiif_page_urls,
)
from mnemosyne.sources.gallica_common import (
    first_text as _first_text,
)
from mnemosyne.sources.gallica_common import (
    localname as _localname,
)
from mnemosyne.sources.gallica_common import (
    texts as _texts,
)
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")
_PAGE_ID_RE = re.compile(r"\bPAG_(\d+)\b", re.IGNORECASE)
_DIGITS_RE = re.compile(r"(\d+)")

_DEFAULT_DOC_TYPE = "fascicule"
_DEFAULT_COLLAPSING = "false"
_DEFAULT_CONTENT_SEARCH_URL = GALLICA_CONTENT_SEARCH_URL
_DEFAULT_IIIF_BASE = GALLICA_IIIF_BASE
_DEFAULT_VIEWER_BASE = GALLICA_VIEWER_BASE
_DEFAULT_MAX_ISSUES = 2
_DEFAULT_MAX_PAGES_PER_ISSUE = 3

#: National dailies to query by title. Gallica's full-text SRU ranking is
#: dominated by trade papers (L'Officiel de l'automobile, etc.) whose OCR
#: repeats brand names in every advertisement; a title-scoped pass surfaces the
#: actual news pages (Le Temps, Le Journal, L'Œuvre…) for the same query.
_DEFAULT_PRESS_TITLES = (
    "Le Temps",
    "Le Figaro",
    "Le Petit Parisien",
    "Le Journal",
    "L'Œuvre",
    "Le Matin",
    "L'Humanité",
    "Le Populaire",
    "Excelsior",
)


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


def _anchor_tokens(query: str, limit: int = 2) -> list[str]:
    """Specific OCR tokens (original spelling), in query order.

    With two proper nouns (``Citroën Michelin``), both are returned so the
    connector can intersect ContentSearch page lists.  With only one proper
    noun, only that anchor is kept: the other words are context, not synonyms
    that must appear on the same page.
    """
    tokens = _query_tokens(query)
    long_tokens = [item for item in tokens if len(item[0]) >= 3]
    if not long_tokens:
        return []
    proper = [item for item in long_tokens if item[1][:1].isupper()]
    if len(proper) < 2:
        chosen = proper or [
            max(long_tokens, key=lambda item: len(item[0]))
        ]
        return [chosen[0][1]]
    chosen = sorted(proper, key=lambda item: -len(item[0]))[:limit]
    chosen.sort(key=tokens.index)
    return [original for _folded, original in chosen]


def _contains_token(text: str, token: str) -> bool:
    folded = _fold(token)
    return re.search(
        r"(?<![0-9a-z])" + re.escape(folded) + r"(?![0-9a-z])", _fold(text)
    ) is not None


def _periodical_key(meta: dict) -> str:
    value = str(meta.get("periodical") or "").strip().lower()
    if value:
        return value
    return " ".join(str(meta.get("title") or "").lower().split())[:80]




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

    def _build_cql(
        self, query: str, filters: dict, title_clause: str = ""
    ) -> str:
        term = " ".join(str(query).replace('"', " ").split())
        parts = [f'(gallica all "{term}")']
        if title_clause:
            parts.insert(0, f"({title_clause})")
        cql = " and ".join(parts)
        cql += f' and (dc.type all "{self._doc_type()}")'
        cql += self._date_clause(filters)
        return cql

    def _press_titles(self) -> tuple[str, ...]:
        raw = self.descriptor.extra.get("press_titles")
        if not isinstance(raw, list):
            return _DEFAULT_PRESS_TITLES
        titles = tuple(str(item).strip() for item in raw if str(item).strip())
        return titles or _DEFAULT_PRESS_TITLES

    def _title_clause(self) -> str:
        return " or ".join(
            f'(dc.title all "{title}")' for title in self._press_titles()
        )

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        if not query or not query.strip() or limit <= 0:
            return []
        anchors = _anchor_tokens(query)
        if not anchors:
            # Queries made only of two-letter model names cannot be matched
            # reliably through Gallica OCR; returning arbitrary pages is worse.
            return []
        # Many issues won't contain the query in their OCR: fetch a little more
        # than requested, bounded by the source's cap.
        fetch_limit = min(max(limit * 2, 10), 50)
        records: list[tuple[str, dict]] = []
        seen_short: set[str] = set()
        seen_periodical: set[str] = set()

        def add(items: list[tuple[str, dict]]) -> None:
            for short, meta in items:
                if short in seen_short:
                    continue
                periodical = _periodical_key(meta)
                # One issue per newspaper: six pages from the same title are
                # less useful than six titles covering the same event.
                if periodical and periodical in seen_periodical:
                    continue
                seen_short.add(short)
                if periodical:
                    seen_periodical.add(periodical)
                records.append((short, meta))

        # Title-scoped pass first: national dailies carry the actual news
        # pages, while the generic full-text ranking is swamped by trade-paper
        # advertisements. Only with a date window, otherwise the title query
        # spans every digitised year and returns the earliest issues. When the
        # targeted pass has records, skip the generic SRU call: the openapi
        # gateway caps SRU at 10 requests/minute/IP.
        date_clause = self._date_clause(filters)
        generic_records: list[tuple[str, dict]] | None = None
        if date_clause:
            targeted_cql = self._build_cql(
                query, filters, title_clause=self._title_clause()
            )
            targeted = await self._sru_records(
                targeted_cql, limit=50
            )
            if len(_query_tokens(query)) >= 3:
                # A specific multi-term query is better served by Gallica's
                # relevance ranking (which surfaces economic/satirical press
                # such as Les Échos or Le Canard clermontois) than by the
                # curated national-dailies pass alone. Fetch both; prefer the
                # generic matches while keeping one targeted daily as fallback.
                generic_records = await self._sru_records(
                    self._build_cql(query, filters), limit=fetch_limit
                )
                add(generic_records)
                add(targeted)
            else:
                add(targeted)
        if not records and generic_records is None:
            add(
                await self._sru_records(
                    self._build_cql(query, filters), limit=fetch_limit
                )
            )
        if not records:
            return []

        assets: list[Asset] = []
        seen: set[tuple[str, int]] = set()
        for short, meta in records[: self._max_issues()]:
            if len(assets) >= limit:
                break
            pages = await self._locate_pages_matching(short, anchors)
            kept = 0
            for page, snippet in pages:
                if len(assets) >= limit:
                    break
                key = (short, page)
                if key in seen:
                    continue
                seen.add(key)
                assets.append(self._build_asset(short, meta, page, snippet))
                kept += 1
                if kept >= self._max_pages():
                    break
        return assets

    async def _locate_pages_matching(
        self, short: str, anchors: list[str]
    ) -> list[tuple[int, str]]:
        """Pages that match every anchor, with the first anchor's snippet."""
        if len(anchors) < 2:
            found = await self._locate_pages(short, anchors[0])
            return [item for item in found if _contains_token(item[1], anchors[0])]
        page_sets: list[set[int]] = []
        snippets: dict[int, str] = {}
        for token in anchors:
            found = await self._locate_pages(short, token)
            if not found:
                return []
            page_sets.append({page for page, _snippet in found})
            for page, snippet in found:
                # anchors are in query order: keep the first (most specific)
                # snippet, which is usually the article opening, not the
                # stock-market column that repeats both names.
                snippets.setdefault(page, snippet)
        common = set.intersection(*page_sets)
        return [(page, snippets.get(page, "")) for page in sorted(common)]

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
        # HTTP failures (429 after retries, timeout, challenge) must propagate:
        # swallowing them here turns a rate-limited search into a false empty
        # result, which the resolver would mistake for a coverage gap.
        resp = await self.http.get(
            self._content_search_url,
            params={"ark": short, "query": query},
            accept="application/xml, text/xml;q=0.9, */*;q=0.5",
        )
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
        ark = meta.get("ark") or f"ark:/12148/{short}"
        image_url, thumbnail_url = iiif_page_urls(ark, page, iiif_base=iiif)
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
            image_url=image_url,
            thumbnail_url=thumbnail_url,
            iiif_id=ark,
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
