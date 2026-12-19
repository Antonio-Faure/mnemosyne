"""Resolver agent (Stirrup): one session per historical sentence.

It reads the Mnemosyne meta API (catalog search), asks the operator to validate
candidates, and requests missing sources as ordinary agent tasks. It is
activated by its own permanent heartbeat job, in parallel with the agency.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import xml.etree.ElementTree as ET
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field
from stirrup import Agent
from stirrup.core.models import (
    EmptyParams,
    ImageContentBlock,
    Tool,
    ToolProvider,
    ToolResult,
    ToolUseCountMetadata,
)
from stirrup.tools.finish import SIMPLE_FINISH_TOOL

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.agents.outcome import AgentOutcome
from mnemosyne.agents.progress import ProgressWatch, watch_provider
from mnemosyne.agents.session_cache import cache_base_dir, persist_session
from mnemosyne.browser.stirrup_client import build_agent_client
from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.engine import Engine, SourceSearchStatus
from mnemosyne.http import HttpClient, domain_of
from mnemosyne.journal import Journal
from mnemosyne.logger import get_logger
from mnemosyne.operator.models import AskOperatorParams
from mnemosyne.operator.telegram import ask_operator
from mnemosyne.resolver.decision import (
    DecisionClient,
    DecisionError,
    resolve_openrouter_key,
)
from mnemosyne.resolver.documents import (
    DocumentType,
    filter_assets,
    infer_document_type,
)
from mnemosyne.resolver.hashing import dhash, hamming
from mnemosyne.resolver.imagecheck import inspect_image, normalise_image_url
from mnemosyne.resolver.judge import JudgeConfig, judge_candidates
from mnemosyne.resolver.ranking import rank as rank_assets
from mnemosyne.resolver.triage import TriageConfig, TriageKind, triage_leads
from mnemosyne.source_family import source_alias, source_family
from mnemosyne.util import ensure_dir, finish_text, load_prompt
from mnemosyne.websearch import (
    resolve_tinyfish_key,
    tiny_fetch,
    tiny_search,
)

log = get_logger("resolver.agent")

#: Context budget for one search answer. A 52-source query returns hundreds of
#: rows: the tool ranks them, keeps the best and *never* cuts JSON mid-record
#: (the model used to receive a truncated, unparsable blob).
_RESULT_BUDGET = 12000
_MAX_ROWS = 40

#: A hard sentence must not scan the whole catalog for an hour. After this many
#: searches the agent decides with what it has seen, or abstains.
MAX_CATALOG_SEARCHES = 6

#: Web searches are for finding a *source*, not for finding images. Four is
#: enough to identify an archive/API and must not become a browsing loop.
MAX_SOURCE_SEARCHES = 4

#: Context research is separate from source discovery: it reads text about the
#: period/person/place, never images. Four calls keep it bounded.
MAX_WEB_RESEARCH = 4

#: Probing a candidate source endpoint is cheap but must not become a crawl.
MAX_SOURCE_PROBES = 6
_BING_SEARCH_URL = "https://www.bing.com/search"
_BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_FALLBACK = (
    "You are {name}, the adversarial resolver. MISSION: {task}. "
    "Use catalog_search, ask the operator, request sources, then wait_for_sources. "
    "Always write in French, including intermediate messages, notes and finish reports."
)


def _ok(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(content=content, metadata=ToolUseCountMetadata())


def _fail(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(content=content, success=False, metadata=ToolUseCountMetadata())


_FAILED_SOURCE_STATUSES = frozenset({"error", "blocked", "timeout", "skipped"})


def _has_failed_sources(sources: list[SourceSearchStatus]) -> bool:
    return any(source.status in _FAILED_SOURCE_STATUSES for source in sources)


def _format_search_sources(sources: list[SourceSearchStatus]) -> str:
    """Render the per-source report block, with an explicit coverage warning."""
    lines = ["Sources :"]
    for source in sources:
        detail = source.error or (
            f"{source.asset_count} asset(s)" if source.status == "ok" else ""
        )
        line = f"- {source.source_id}: {source.status}"
        if detail:
            line += f" ({detail})"
        lines.append(line)
    failed = [s for s in sources if s.status in _FAILED_SOURCE_STATUSES]
    if failed:
        lines.append(
            "⚠️ "
            + ", ".join(f"{s.source_id}={s.status}" for s in failed)
            + " : ces sources n'ont pas permis de conclure à un trou de couverture ; "
            "vérifie leur état (catalog_inventory) ou réessaie."
        )
    return "\n".join(lines)


#: Connector words only: "Library of Congress" and "Library of Congress — Prints"
#: stay different sources, while "Gallica (BnF)" and "gallica_bnf" are the same.
_GLUE = frozenset(
    {
        "the", "of", "de", "la", "le", "les", "des", "du", "and", "et", "a", "à",
        "en", "for", "pour", "sur", "collections", "collection", "fonds",
    }
)


def _name_tokens(*values: str | None) -> set[str]:
    words: set[str] = set()
    for value in values:
        for raw in str(value or "").replace("_", " ").replace("-", " ").split():
            word = raw.strip("()[].,;:!?/\\'\"").lower()
            if len(word) >= 3 and word not in _GLUE:
                words.add(word)
    return words


def _same_source(a: set[str], b: set[str], threshold: float = 0.6) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= threshold


def _parse_bing_rss(xml_text: str, limit: int = 6) -> list[dict[str, str]]:
    """Extract title/url/snippet from Bing's RSS search output."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    rows: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if not title or not url.startswith(("http://", "https://")):
            continue
        snippet = " ".join((item.findtext("description") or "").split())
        rows.append(
            {"title": title[:200], "url": url, "snippet": snippet[:300]}
        )
        if len(rows) >= limit:
            break
    return rows


async def _bing_search(query: str, limit: int = 6) -> list[dict[str, str]]:
    """Web search used only to *find a source*, never to fetch an image."""
    headers = {"User-Agent": _BROWSER_UA, "Accept-Language": "fr,en;q=0.8"}
    params = {"format": "rss", "q": query, "setlang": "fr", "cc": "fr"}
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        response = await client.get(_BING_SEARCH_URL, params=params, headers=headers)
        response.raise_for_status()
    return _parse_bing_rss(response.text, limit=limit)


_SOURCE_KIND_SCORE = {
    "archives": 5,
    "musée": 5,
    "bibliothèque": 4,
    "université": 3,
    "agrégateur": 2,
    "source": 1,
}
_SOURCE_BLOCKED_DOMAINS = (
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "pinterest.",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "wikipedia.org",
)


def _source_kind(url: str, title: str) -> str:
    text = f"{url} {title}".lower()
    if any(word in text for word in ("archive", "archives", "archivo")):
        return "archives"
    if any(word in text for word in ("musée", "musee", "museum", "museo")):
        return "musée"
    if any(
        word in text
        for word in ("bibliothèque", "bibliotheque", "library", "biblioteca")
    ):
        return "bibliothèque"
    if any(word in text for word in ("université", "universite", "university", "college")):
        return "université"
    if any(word in text for word in ("europeana", "dpla", "commons", "aggregator")):
        return "agrégateur"
    return "source"


def _normalise_source_results(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Dedupe by domain, classify institutions, prefer specific/official sites."""
    by_domain: dict[str, dict[str, str]] = {}
    for row in rows:
        url = str(row.get("url") or "").strip()
        domain = domain_of(url).removeprefix("www.")
        if not domain or any(blocked in domain for blocked in _SOURCE_BLOCKED_DOMAINS):
            continue
        title = " ".join(str(row.get("title") or "").split())
        snippet = " ".join(str(row.get("snippet") or "").split())
        kind = _source_kind(url, title)
        score = _SOURCE_KIND_SCORE.get(kind, 1)
        if domain.endswith((".gouv.fr", ".gov", ".edu", ".museum", ".bnf.fr")):
            score += 2
        candidate = {
            "title": title or domain,
            "url": url,
            "domain": domain,
            "kind": kind,
            "snippet": snippet,
            "score": str(score),
        }
        existing = by_domain.get(domain)
        if existing is None or score > int(existing["score"]):
            by_domain[domain] = candidate
    return sorted(
        by_domain.values(),
        key=lambda item: (-int(item["score"]), item["domain"]),
    )


async def _fetch_page_text(url: str, max_chars: int = 1200) -> str:
    """Fetch the visible text of one public page (bounded, no images)."""
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "fr,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
            if response.status_code == 403:
                from mnemosyne.browser.cookies import host_allowed, session_for

                if host_allowed(url):
                    session = await session_for(url)
                    if session is not None:
                        response = await client.get(
                            url, headers={**headers, **session.headers()}
                        )
            response.raise_for_status()
    except Exception:  # noqa: BLE001 - context is best-effort
        return ""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", response.text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html_lib.unescape(text).split())[:max_chars]


class CatalogSearchParams(BaseModel):
    query: str = Field(
        description=(
            "Visual search query: what the image must SHOW (person, place, "
            "object, period, visual type such as portrait or press photograph). "
            "This searches images in the catalog, never sources; do not use an "
            "institution name alone."
        )
    )
    brief: str | None = Field(
        default=None,
        max_length=4000,
        description=(
            "Optional base request for the keyword judge: the sentence and its "
            "context (what the image must illustrate). Required when `keywords` "
            "is provided."
        ),
    )
    keywords: list[str] | None = Field(
        default=None,
        max_length=15,
        description=(
            "Optional concrete keywords (resolved entities, events, places) to "
            "judge in each candidate description. No date, no document type, no "
            "mandatory keyword. When provided, catalog_search scores all "
            "candidates and returns the top 30 ranked by x/X; without keywords, "
            "it returns raw relevance-ranked rows."
        ),
    )
    limit: int = Field(default=200, ge=1, le=200)
    date_from: int | None = Field(
        default=None,
        ge=1800,
        le=2100,
        description=(
            "First year of the exact-date window (inclusive). For 'same year', "
            "pass the same value to date_from and date_to."
        ),
    )
    date_to: int | None = Field(
        default=None,
        ge=1800,
        le=2100,
        description="Last year of the exact-date window (inclusive).",
    )
    document_type: DocumentType = Field(
        default="any",
        description=(
            "Search pre-filter only (not part of the keyword score): press, "
            "portrait, poster, print (estampe/gravure/caricature), document "
            "(acte/certificat/lettre), photo, or any."
        ),
    )


class CatalogToggleParams(BaseModel):
    """Flip the search state of the listed sources for this session."""

    source_ids: list[str] = Field(
        min_length=1,
        description=(
            "Source ids whose search state is flipped: an active source is "
            "deactivated, an inactive one is activated"
        ),
    )


class SourceSearchParams(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=200,
        description=(
            "Which archive/source to find (period, place, subject, API). "
            "Include words like archives, photothèque, fonds, collection or "
            "inventaire when you need a specific collection page; a club or "
            "brand site may hide one. This is a SOURCE search, never an image "
            "search."
        ),
    )
    limit: int = Field(default=6, ge=1, le=8)


class ProbeSourceParams(BaseModel):
    url: str = Field(
        min_length=8,
        max_length=2000,
        description=(
            "Candidate source endpoint to inspect before request_source: API, "
            "IIIF manifest, search URL or documentation page. Never an image."
        ),
    )
    max_chars: int = Field(default=1200, ge=200, le=4000)


class WaitForSourcesParams(BaseModel):
    reason: str = Field(
        default="Sources en attente",
        description="Short reason for pausing the session.",
    )


class WebResearchParams(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=200,
        description=(
            "Historical/contextual question (person, place, date, event, "
            "technology). This is TEXT research, never an image or source search."
        ),
    )
    limit: int = Field(default=4, ge=1, le=6)


class VideoContextParams(BaseModel):
    before: int = Field(default=30, ge=0, le=40, description="Segments before the phrase")
    after: int = Field(default=30, ge=0, le=40, description="Segments after the phrase")
    include_summary: bool = Field(
        default=True, description="Include the stored video summary/outline"
    )


class SearchTranscriptParams(BaseModel):
    query: str = Field(
        min_length=2,
        max_length=200,
        description="Term, person, place or event to find in the transcript",
    )
    limit: int = Field(default=8, ge=1, le=20)


class ReadTranscriptParams(BaseModel):
    start_s: float = Field(ge=0, description="Start timecode in seconds")
    end_s: float = Field(ge=0, description="End timecode in seconds")
    limit: int = Field(default=20, ge=1, le=40)


class RecordIllustrationParams(BaseModel):
    image_url: str = Field(
        min_length=8, description="Exact image URL chosen for this sentence"
    )
    sentence: str = Field(
        min_length=1, description="The sentence this image illustrates"
    )
    context: str = Field(
        min_length=1,
        description="The source context the image must illustrate (video/site/text)",
    )
    image_context: str = Field(
        min_length=1,
        description="What the image shows and why it fits the sentence",
    )
    status: Literal["match", "partial"] = Field(
        default="match",
        description="match = literal/defendable; partial = contextual illustration",
    )
    asset_id: str = Field(
        min_length=1,
        description=(
            "Catalog asset id from a catalog_search result. Required: an image "
            "found through source_search is never valid provenance."
        ),
    )
    thumbnail_url: str | None = Field(
        default=None,
        description=(
            "Official preview/thumbnail URL of the same catalog asset, used only "
            "if the native image URL is refused (403). Never a proxy or mirror."
        ),
    )
    page_url: str | None = Field(
        default=None, description="Institution notice/page URL"
    )
    source_id: str | None = Field(default=None, description="Catalog source id")
    evidence: str = Field(
        default="", description="Provenance, date, license and why it is defendable"
    )


class PreviewCandidateParams(BaseModel):
    asset_id: str = Field(
        min_length=1,
        description=(
            "Asset id returned by catalog_search. Previews the real image "
            "(dimensions, bytes, visual) without writing anything."
        ),
    )


class RequestSourceParams(BaseModel):
    source_id: str = Field(description="Stable proposed source id, e.g. 'kbr_be'")
    source_name: str = Field(description="Human-readable source name")
    reason: str = Field(description="Why this source is needed for the sentence")
    agent: Literal["coder", "browser"] = Field(
        default="coder", description="Agent to use (browser if auth/API research is needed)"
    )
    api_url: str = Field(
        default="",
        description=(
            "Required http(s) URL of the API, documentation or search portal; "
            "verify it with probe_source before requesting the source."
        ),
    )
    specialisation: bool = Field(
        default=False,
        description=(
            "true only for a deliberate sibling of an existing source (e.g. a "
            "photo-only connector when the existing one returns books). Explain "
            "the different scope in `reason`."
        ),
    )


class RecordResultParams(BaseModel):
    status: Literal["match", "partial", "no_match", "ambiguous"]
    asset_id: str | None = Field(default=None, description="Chosen asset id, if any")
    evidence: str = Field(
        default="", description="Evidence, source links, why this match is defendable"
    )


def _compact_row(asset) -> dict[str, Any]:
    row = {
        "asset_id": asset.id,
        "source_id": asset.source_id,
        "title": (asset.title or "")[:200],
        "creator": asset.creator,
        "year": asset.year,
        "date_text": asset.date_text,
        "document_type": infer_document_type(asset),
        "license": asset.license,
        "page_url": asset.page_url,
        "image_url": asset.image_url,
    }
    if asset.thumbnail_url and asset.thumbnail_url != asset.image_url:
        row["thumbnail_url"] = asset.thumbnail_url
    if asset.description:
        row["description"] = asset.description[:240]
    return {key: value for key, value in row.items() if value not in (None, "")}


def _judge_mark(label: str) -> str:
    return {
        "present": "✓",
        "absent": "✗",
        "incertain": "incertain",
        "none": "—",
    }.get(label, "incertain")


def _triage_mark(item: Any) -> str:
    probability = "?" if item.probability is None else f"{item.probability:.2f}"
    if item.fallback:
        return f"secours {probability}"
    return f"✓ {probability}" if item.label == "present" else f"? {probability}"


def _dropped_summary(dropped: list[Any], limit: int = 5) -> str:
    parts: list[str] = []
    for item in dropped[:limit]:
        url = str(item.lead.get("url") or "")
        label = domain_of(url) or item.lead.get("title") or "?"
        probability = "?" if item.probability is None else f"{item.probability:.2f}"
        parts.append(f"{label} ({probability})")
    return ", ".join(parts)


_SOURCE_TYPE_TAGS = {
    "photography": "photo",
    "photographs": "photo",
    "press-photography": "presse",
    "estampe": "estampe",
    "affiche": "affiche",
    "poster": "affiche",
    "books": "livres",
    "manuscripts": "manuscrits",
    "newspapers": "presse",
    "press": "presse",
    "presse": "presse",
    "periodicals": "périodiques",
    "maps": "cartes",
    "prints": "estampes",
    "drawings": "dessins",
    "business-archives": "archives d'entreprise",
    "national-archives": "archives",
    "archive": "archives",
    "industry": "industrie",
    "aggregator": "agrégateur",
}


def _source_document_types(tags: list[str]) -> list[str]:
    kinds = {
        label
        for tag in tags
        for key, label in _SOURCE_TYPE_TAGS.items()
        if tag == key
    }
    return sorted(kinds)


def _fit_rows(rows: list[dict[str, Any]], budget: int = _RESULT_BUDGET) -> list[dict[str, Any]]:
    """Longest prefix that still serialises inside `budget` (never mid-JSON)."""
    shown = rows
    while len(shown) > 1 and len(json.dumps(shown, ensure_ascii=False)) > budget:
        shown = shown[: max(1, len(shown) * 2 // 3)]
    return shown


class ResolverToolProvider(ToolProvider):
    def __init__(
        self,
        config: Config,
        mailbox: Mailbox,
        *,
        task_id: int | None = None,
        journal: Journal | None = None,
        vault_get=None,
    ):
        self.config = config
        self.mailbox = mailbox
        self.db = mailbox.db
        self.task_id = task_id
        self.journal = journal
        self.vault_get = vault_get
        # inspect_image -> record_illustration should not download twice.
        self._image_cache: dict[str, dict[str, Any]] = {}
        # Search perimeter for this session. Empty = no source selected: the
        # resolver must choose its sources explicitly (`catalog_toggle`).
        self._source_scope: set[str] = set()
        self._load_progress()

    def _load_progress(self) -> None:
        payload = self._payload()
        #: Hard caps, provenance and the narrowed perimeter survive a
        #: pause/restart: a resumed task must not get six fresh searches, forget
        #: the assets it saw or silently re-open every source.
        self._search_calls = int(payload.get("_search_calls") or 0)
        self._source_search_calls = int(payload.get("_source_search_calls") or 0)
        self._source_probe_calls = int(payload.get("_source_probe_calls") or 0)
        self._web_research_calls = int(payload.get("_web_research_calls") or 0)
        self._preview_calls = int(payload.get("_preview_calls") or 0)
        self._previewed_assets = {
            str(asset_id) for asset_id in (payload.get("_previewed_assets") or [])
        }
        self._catalog_assets = {
            str(asset_id): {
                "image_url": str(meta.get("image_url") or ""),
                "thumbnail_url": str(meta.get("thumbnail_url") or ""),
                "page_url": str(meta.get("page_url") or ""),
                "source_id": str(meta.get("source_id") or ""),
                "title": str(meta.get("title") or ""),
                "description": str(meta.get("description") or ""),
                "year": meta.get("year"),
                "date_text": str(meta.get("date_text") or ""),
                "license": str(meta.get("license") or ""),
                "rights": str(meta.get("rights") or ""),
            }
            for asset_id, meta in (payload.get("_catalog_assets") or {}).items()
            if isinstance(meta, dict)
        }
        scope = payload.get("_source_scope")
        self._source_scope = (
            {str(source_id) for source_id in scope} if isinstance(scope, list) else set()
        )

    def _save_progress(self) -> None:
        if self.task_id is None:
            return
        payload = self._payload()
        payload["_search_calls"] = self._search_calls
        payload["_source_search_calls"] = self._source_search_calls
        payload["_source_probe_calls"] = self._source_probe_calls
        payload["_web_research_calls"] = self._web_research_calls
        payload["_preview_calls"] = self._preview_calls
        payload["_previewed_assets"] = sorted(self._previewed_assets)
        payload["_catalog_assets"] = self._catalog_assets
        payload["_source_scope"] = sorted(self._source_scope)
        self.db.update_task_payload(self.task_id, payload)

    async def __aenter__(self):
        return self._tools()

    async def __aexit__(self, *exc):
        return None

    def _payload(self) -> dict[str, Any]:
        if self.task_id is None:
            return {}
        task = self.db.get_task(self.task_id)
        if task is None:
            return {}
        try:
            return json.loads(task.get("payload") or "{}")
        except (TypeError, ValueError):
            return {}

    def _segment_id(self) -> str | None:
        payload = self._payload()
        return payload.get("segment_id") or payload.get("id")

    def _video_id(self) -> str | None:
        payload = self._payload()
        for key in ("corpus", "label"):
            entry = payload.get(key)
            if not isinstance(entry, dict):
                continue
            video = entry.get("video")
            if isinstance(video, dict) and video.get("id"):
                return str(video["id"])
        return None

    def _source_info(self) -> tuple[str | None, str | None]:
        """(source_key, source_kind) for the duplicate-image guard."""
        payload = self._payload()
        entry = payload.get("corpus") or payload.get("label") or {}
        if not isinstance(entry, dict):
            entry = {}
        video = entry.get("video") if isinstance(entry.get("video"), dict) else {}
        key = (
            video.get("id")
            or entry.get("document_id")
            or entry.get("source_id")
            or payload.get("segment_id")
        )
        kind = "youtube" if video.get("id") else entry.get("kind") or "corpus"
        return (str(key) if key else None, str(kind) if kind else None)

    def _known_sources(self) -> dict[str, object]:
        """The catalogue as the resolver must see it before asking for a source.

        Reads the descriptor files (not the synced registry): a source added by
        the agent task is known immediately, even before the next `catalog.sync()`.
        """
        from mnemosyne.catalog import Catalog

        catalog = Catalog(self.config.sources_path, self.db)
        return {descriptor.id: descriptor for descriptor in catalog.load_descriptors()}

    def _enabled_source_ids(self) -> set[str]:
        return {
            descriptor.id
            for descriptor in self._known_sources().values()
            if descriptor.enabled
        }

    def _scope_ids(self) -> list[str]:
        """Explicit perimeter: empty until the resolver selects sources."""
        return sorted(self._source_scope)

    def _triage_config(self) -> TriageConfig:
        return TriageConfig(
            batch_size=max(1, int(self.config.resolver.triage_batch_size)),
            present_threshold=float(
                self.config.resolver.triage_present_threshold
            ),
            absent_threshold=float(
                self.config.resolver.triage_absent_threshold
            ),
            min_keep=max(0, int(self.config.resolver.triage_min_keep)),
        )

    async def _triage_web_leads(
        self,
        leads: list[dict[str, str]],
        *,
        query: str,
        kind: TriageKind,
    ):
        """Return (TriageResult|None, warning). Never raises."""
        if not self.config.resolver.triage_enabled or len(leads) < 2:
            return None, ""
        key = resolve_openrouter_key(self.vault_get) or ""
        if not key:
            return None, "triage indisponible : clé OpenRouter absente"
        client = DecisionClient(
            api_key=key,
            model=self.config.resolver.judge_model,
            timeout=float(self.config.resolver.judge_timeout_s),
        )
        try:
            result = await triage_leads(
                leads,
                query=query,
                kind=kind,
                client=client,
                config=self._triage_config(),
            )
        except (DecisionError, ValueError) as exc:
            return None, f"triage indisponible : {exc}"
        except Exception as exc:  # noqa: BLE001 - retrieval must still work
            return None, f"triage indisponible : {exc}"
        return result, ""

    async def _web_search(
        self,
        query: str,
        *,
        limit: int,
        purpose: str,
    ) -> tuple[list[dict[str, str]], str, str]:
        """TinySearch when configured, Bing RSS fallback. Never raises."""
        key = resolve_tinyfish_key(self.vault_get)
        warning = ""
        if key and self.config.resolver.tinyfish_enabled:
            try:
                rows = await tiny_search(
                    query,
                    key=key,
                    limit=10,
                    purpose=purpose,
                    timeout=float(self.config.resolver.tinyfish_timeout_s),
                )
            except Exception as exc:  # noqa: BLE001 - fallback is the point
                warning = f"TinySearch indisponible : {exc}"
            else:
                if rows:
                    return rows, "TinySearch", ""
                warning = "TinySearch : aucun résultat"
        elif not key:
            warning = "TinyFish non configuré (TINYFISH_API_KEY absent)"
        rows = await _bing_search(query, limit=limit)
        return rows, "Bing", warning

    async def wait_for_sources(self, p: WaitForSourcesParams):
        """Finish-tool executor: end the activation only while sources wait.

        As a Stirrup *finish tool*, a successful result terminates the session
        cleanly instead of trusting the model to stop after a text result. A
        failure (no pending source) keeps the session alive.
        """
        if self.task_id is None:
            return _fail("aucune session resolver ouverte")
        pending = self.db.pending_resolver_requests(self.task_id)
        if not pending:
            return _fail(
                "aucune source en attente : continue ton travail, ne termine pas "
                "la session avec wait_for_sources."
            )
        names = ", ".join(
            str(row.get("source_name") or row.get("source_id") or "?")
            for row in pending
        )
        count = len(pending)
        reason = " ".join(str(p.reason or "").split()) or "Sources en attente"
        return _ok(
            f"{reason} — {count} source{'s' if count > 1 else ''} en attente "
            f"({names}). Session mise en pause ; le superviseur te réveillera "
            "quand toutes les sources liées seront terminales."
        )

    def wait_for_sources_tool(self) -> Tool:
        """The finish tool paired with the normal `finish` tool.

        Both are finish tools, so calling `wait_for_sources` actually ends the
        activation; the supervisor keeps the task running because its source
        requests are still pending.
        """
        return Tool(
            name="wait_for_sources",
            description=(
                "End this resolver turn while the sources you requested are "
                "still being built. Call it only after request_source and when "
                "you cannot progress without the source. The supervisor wakes "
                "you when all linked sources are terminal. If no source is "
                "pending, this tool fails and you must continue."
            ),
            parameters=WaitForSourcesParams,
            executor=self.wait_for_sources,
        )

    async def _inspect_catalog_asset(
        self,
        asset_id: str,
        *,
        image_url: str | None = None,
        thumbnail_url: str | None = None,
        page_url: str | None = None,
    ) -> dict[str, Any]:
        """Fetch and preview one catalog asset, without writing anything.

        Returns ``{"ok": True, "asset", "checked", "image_url"}`` or
        ``{"ok": False, "error"}``.  Shared by the read-only preview and the
        final illustration recording so both use the same 403/thumbnail logic.
        """
        asset = self._catalog_assets.get(asset_id)
        if asset is None:
            return {
                "ok": False,
                "error": (
                    "provenance manquante : cet asset_id n'était pas dans les "
                    "résultats affichés par catalog_search. Utilise l'image_url "
                    "ou la thumbnail_url de la fiche ; source_search ne fournit "
                    "jamais une image."
                ),
            }
        requested = normalise_image_url(
            image_url or str(asset.get("image_url") or "")
        )
        allowed = {
            normalise_image_url(str(asset.get("image_url") or "")),
            normalise_image_url(str(asset.get("thumbnail_url") or "")),
        }
        allowed.discard("")
        if requested not in allowed:
            return {
                "ok": False,
                "error": (
                    "l'URL ne correspond pas à l'asset : utilise exactement "
                    "l'image_url (ou la thumbnail_url) de la fiche catalog_search."
                ),
            }
        expected_thumb = normalise_image_url(
            str(asset.get("thumbnail_url") or "")
        )
        if thumbnail_url and (
            not expected_thumb
            or normalise_image_url(thumbnail_url) != expected_thumb
        ):
            return {
                "ok": False,
                "error": (
                    "la thumbnail_url ne correspond pas à cet asset : reprends "
                    "celle de la fiche catalog_search."
                ),
            }
        referer = asset.get("page_url") or page_url
        checked = self._image_cache.get(requested)
        if checked is not None and not checked.get("ok"):
            # A transient 403 must stay retryable: never serve a cached failure.
            checked = None
        if checked is None:
            checked = await inspect_image(
                requested,
                preview_max=self.config.resolver.inspect_preview_max,
                min_side=self.config.resolver.min_image_side,
                min_bytes=self.config.resolver.min_image_bytes,
                max_fetch_bytes=self.config.resolver.inspect_max_bytes,
                preview=True,
                referer=referer,
            )
            if checked.get("ok"):
                self._image_cache[requested] = checked
        thumb = normalise_image_url(
            thumbnail_url or str(asset.get("thumbnail_url") or "")
        )
        if (
            (not checked.get("ok") or not checked.get("preview"))
            and thumb
            and thumb != requested
        ):
            thumb_checked = self._image_cache.get(thumb)
            if thumb_checked is not None and not thumb_checked.get("ok"):
                thumb_checked = None
            if thumb_checked is None:
                thumb_checked = await inspect_image(
                    thumb,
                    preview_max=self.config.resolver.inspect_preview_max,
                    min_side=self.config.resolver.min_image_side,
                    min_bytes=self.config.resolver.min_image_bytes,
                    max_fetch_bytes=self.config.resolver.inspect_max_bytes,
                    preview=True,
                    referer=referer,
                )
                if thumb_checked.get("ok"):
                    self._image_cache[thumb] = thumb_checked
            if thumb_checked.get("ok"):
                if checked.get("ok"):
                    # The native asset is valid but its preview is unreadable:
                    # borrow the official thumbnail's preview, never its URL.
                    if thumb_checked.get("preview"):
                        checked["preview"] = thumb_checked["preview"]
                        checked["preview_url"] = (
                            thumb_checked.get("final_url") or thumb
                        )
                        checked.setdefault("warnings", []).append(
                            "aperçu natif indisponible : miniature officielle "
                            "du même asset utilisée pour l'aperçu"
                        )
                else:
                    checked = thumb_checked
                    requested = normalise_image_url(
                        str(checked.get("final_url") or thumb)
                    )
                    checked.setdefault("warnings", []).append(
                        "URL native refusée : miniature officielle du même "
                        "asset utilisée"
                    )
        if not checked.get("ok"):
            reasons = checked.get("hard_failures") or ["inconnue"]
            if checked.get("warnings"):
                reasons = reasons + list(checked["warnings"])
            return {"ok": False, "error": "image refusée : " + " ; ".join(reasons)}
        final_url = normalise_image_url(
            str(checked.get("final_url") or requested)
        )
        return {
            "ok": True,
            "asset": asset,
            "checked": checked,
            "image_url": final_url,
        }

    def _tools(self):
        async def catalog_search_exec(p: CatalogSearchParams):
            scope = self._scope_ids()
            if not scope:
                return _fail(
                    "aucune source sélectionnée : active d'abord des sources "
                    "avec catalog_toggle(source_ids=[...])."
                )
            if (
                p.date_from is not None
                and p.date_to is not None
                and p.date_from > p.date_to
            ):
                return _fail("fenêtre de dates invalide : date_from > date_to")
            if self._search_calls >= MAX_CATALOG_SEARCHES:
                return _fail(
                    f"budget de {MAX_CATALOG_SEARCHES} recherches épuisé : "
                    "choisis le meilleur candidat déjà vu, ou termine par "
                    "record_result(no_match) / record_result(ambiguous)."
                )

            judge_mode = bool(p.keywords)
            judge_warning = ""
            keywords: list[str] = []
            brief = ""
            key = ""
            if judge_mode:
                if not self.config.resolver.judge_enabled:
                    return _fail(
                        "le juge de mots-clés est désactivé "
                        "(resolver.judge_enabled) : retire `keywords` ou "
                        "réactive-le."
                    )
                brief = (p.brief or "").strip()
                if len(brief) < 10:
                    return _fail(
                        "`brief` est requis avec `keywords` : donne la phrase et "
                        "son contexte (ce que l'image doit illustrer)."
                    )
                cleaned: list[str] = []
                seen: set[str] = set()
                for item in p.keywords or []:
                    text = " ".join(str(item).split())
                    folded = text.casefold()
                    if not text or folded in seen:
                        continue
                    seen.add(folded)
                    cleaned.append(text)
                keywords = cleaned
                if not keywords:
                    return _fail("aucun mot-clé fourni au juge")
                if any(re.fullmatch(r"(1[5-9]\d\d|20\d\d)", item) for item in keywords):
                    return _fail(
                        "la date est une question séparée : mets-la dans "
                        "date_from/date_to, pas dans keywords."
                    )
                key = resolve_openrouter_key(self.vault_get) or ""
                if not key:
                    judge_warning = (
                        "clé OpenRouter absente : configure OPENROUTER_API_KEY ou "
                        "`mnemosyne vault set openrouter_api_key <clé>` ; les "
                        "résultats ci-dessous sont bruts, non classés par le juge."
                    )

            attempt_number = self._search_calls + 1
            attempt = f"recherche {attempt_number}/{MAX_CATALOG_SEARCHES}"
            # With the judge, fetch a wide slice (up to 200 merged candidates).
            # Raw mode stays bounded: the agent only needs a quick look.
            if judge_mode:
                per_source_limit = max(10, min(100, int(p.limit)))
            else:
                per_source_limit = max(10, min(40, int(p.limit)))
            # The engine reads descriptors from the synced registry, while
            # catalog_inventory reads the YAML. Sync once per activation so a
            # descriptor fix (e.g. Gallica's dc.type) is visible immediately.
            from mnemosyne.catalog import Catalog

            if not getattr(self, "_catalog_synced", False):
                Catalog(self.config.sources_path, self.db).sync()
                self._catalog_synced = True
            engine = Engine(self.config)
            try:
                report = await engine.search_report(
                    p.query,
                    source_ids=scope,
                    limit=per_source_limit,
                    date_from=p.date_from,
                    date_to=p.date_to,
                )
            except Exception as exc:  # noqa: BLE001 - a search failure is recoverable
                return _fail(f"{attempt} — recherche catalogue impossible : {exc}")
            finally:
                await engine.aclose()
                engine.db.close()
            # Only a completed attempt consumes the budget: a network failure
            # must not burn one of the six searches.
            self._search_calls = attempt_number
            self._save_progress()
            assets = report.assets
            sources = report.sources
            sources_block = _format_search_sources(sources)
            failed_sources = _has_failed_sources(sources)
            where = f"le périmètre ({len(scope)} source(s))"
            filters = []
            if p.date_from is not None or p.date_to is not None:
                filters.append(
                    "date="
                    + (
                        str(p.date_from)
                        if p.date_from == p.date_to
                        else f"{p.date_from or '…'}-{p.date_to or '…'}"
                    )
                )
            if p.document_type != "any":
                filters.append(f"type={p.document_type}")
            filter_label = " · " + " · ".join(filters) if filters else ""
            if not assets:
                if failed_sources:
                    return _ok(
                        f"{attempt} — aucune source n'a renvoyé d'asset exploitable "
                        f"pour {p.query!r} dans {where}{filter_label} : ces sources "
                        "n'ont pas permis de conclure à un trou de couverture ; "
                        "vérifie leur état (catalog_inventory) ou réessaie.\n"
                        + sources_block
                    )
                return _ok(
                    f"{attempt} — aucun résultat pour {p.query!r} dans {where}"
                    f"{filter_label}.\n{sources_block}"
                )
            assets = filter_assets(
                assets,
                date_from=p.date_from,
                date_to=p.date_to,
                document_type=p.document_type,
            )
            if not assets:
                return _ok(
                    f"{attempt} — {p.query!r} a renvoyé des résultats, mais aucun "
                    f"ne passe les filtres{filter_label}. Élargis la date ou passe "
                    "document_type=any ; ne conclus pas à un trou de couverture "
                    f"sur ce seul essai.\n{sources_block}"
                )

            if judge_mode and key:
                candidates = assets[
                    : max(1, int(self.config.resolver.judge_max_candidates))
                ]
                judge_config = JudgeConfig(
                    batch_size=max(1, int(self.config.resolver.judge_batch_size)),
                    max_candidates=max(1, int(self.config.resolver.judge_max_candidates)),
                    top_k=max(1, int(self.config.resolver.judge_top_k)),
                    present_threshold=float(self.config.resolver.judge_present_threshold),
                    absent_threshold=float(self.config.resolver.judge_absent_threshold),
                    lexical_guard=bool(self.config.resolver.judge_lexical_guard),
                    keyword_weight=float(self.config.resolver.judge_keyword_weight),
                    date_weight=float(self.config.resolver.judge_date_weight),
                )
                client = DecisionClient(
                    api_key=key,
                    model=self.config.resolver.judge_model,
                    timeout=float(self.config.resolver.judge_timeout_s),
                )
                try:
                    judgements = await judge_candidates(
                        candidates,
                        brief=brief,
                        keywords=keywords,
                        date_from=p.date_from,
                        date_to=p.date_to,
                        client=client,
                        config=judge_config,
                    )
                except (DecisionError, ValueError) as exc:
                    judge_warning = f"juge indisponible : {exc}"
                else:
                    if judgements:
                        top = judgements[: judge_config.top_k]
                        for item in top:
                            asset = item.asset
                            self._catalog_assets[asset.id] = {
                                "image_url": str(asset.image_url or ""),
                                "thumbnail_url": str(asset.thumbnail_url or ""),
                                "page_url": str(asset.page_url or ""),
                                "source_id": str(asset.source_id or ""),
                                "title": str(asset.title or "")[:300],
                                "description": str(asset.description or "")[:600],
                                "year": asset.year,
                                "date_text": str(asset.date_text or ""),
                                "license": str(asset.license or "")[:200],
                                "rights": str(asset.rights or "")[:300],
                            }
                        self._save_progress()
                        try:
                            self.db.record_resolver_judgements(
                                self.task_id,
                                [
                                    item.as_dict(
                                        model=self.config.resolver.judge_model
                                    )
                                    for item in judgements
                                ],
                            )
                        except Exception:  # noqa: BLE001 - ranking still reaches the agent
                            log.warning(
                                "judgements not recorded for task #%s", self.task_id
                            )
                        date_label = ""
                        if p.date_from is not None or p.date_to is not None:
                            date_label = " · date=" + (
                                str(p.date_from)
                                if p.date_from == p.date_to
                                else f"{p.date_from or '…'}-{p.date_to or '…'}"
                            )
                        lines = [
                            f"{attempt} — mode juge — {len(candidates)} candidat(s) · "
                            f"{len(keywords)} mot(s)-clé(s){date_label} — "
                            f"top {len(top)}/{len(judgements)}, {where}.",
                            "Seuils : ≥70 % présent, <30 % absent, 30-70 % rejugé ; "
                            "un mot-clé encore incertain est marqué `incertain` et "
                            "compte absent.",
                        ]
                        for rank, item in enumerate(top, start=1):
                            flags = "  ".join(
                                f"{kw.text} {_judge_mark(kw.label)}"
                                for kw in item.keywords
                            )
                            date = (
                                f"date {_judge_mark(item.date_label)}"
                                if item.date_label != "none"
                                else "date —"
                            )
                            title = " ".join((item.asset.title or "").split())[:160]
                            year = item.asset.year or "?"
                            line = (
                                f"#{rank} {item.score_label}  {flags}  {date}  — "
                                f"{title} ({year}) [{item.asset.id}]"
                            )
                            description = " ".join(
                                (item.asset.description or "").split()
                            )[:140]
                            if description:
                                line += f"\n    {description}"
                            lines.append(line)
                        lines.append(
                            "Le juge n'a pas vu les images et n'a éliminé personne : "
                            "le top 30 est un cutoff de classement. Visionne les "
                            "3-5 premiers avec preview_candidate avant de choisir."
                        )
                        lines.append(sources_block)
                        if self._search_calls >= MAX_CATALOG_SEARCHES:
                            lines.append(
                                "Dernière recherche autorisée : décide avec ces "
                                "candidats ou enregistre une abstention."
                            )
                        return _ok("\n".join(lines))
                    judge_warning = "juge : aucun candidat classé"

            if judge_mode:
                assets = assets[
                    : max(1, int(self.config.resolver.judge_max_candidates))
                ]
            ranked = rank_assets(
                p.query,
                assets,
                date_from=p.date_from,
                date_to=p.date_to,
                document_type=p.document_type,
            )
            rows = [_compact_row(asset) for asset in ranked[:_MAX_ROWS]]
            shown = _fit_rows(rows)
            for row in shown:
                asset_id = str(row.get("asset_id") or "")
                if not asset_id:
                    continue
                self._catalog_assets[asset_id] = {
                    "image_url": str(row.get("image_url") or ""),
                    "thumbnail_url": str(row.get("thumbnail_url") or ""),
                    "page_url": str(row.get("page_url") or ""),
                    "source_id": str(row.get("source_id") or ""),
                    "title": str(row.get("title") or ""),
                    "description": str(row.get("description") or ""),
                    "year": row.get("year"),
                    "date_text": str(row.get("date_text") or ""),
                    "license": str(row.get("license") or ""),
                    "rights": str(row.get("rights") or ""),
                }
            self._save_progress()
            header = (
                f"{attempt} — {len(assets)} résultat(s) après filtres"
                f"{filter_label} — {len(shown)} meilleurs candidats, {where}."
            )
            if judge_warning:
                header += (
                    "\n⚠️ " + judge_warning + "\nRésultats bruts non classés par le juge."
                )
            payload = (
                header
                + "\n"
                + sources_block
                + "\n"
                + json.dumps(shown, ensure_ascii=False)
            )
            hidden = len(ranked) - len(shown)
            if hidden > 0:
                payload += f"\n… {hidden} autre(s) candidat(s) non affiché(s)."
            if self._search_calls >= MAX_CATALOG_SEARCHES:
                payload += (
                    "\nDernière recherche autorisée : décide avec ces candidats "
                    "ou enregistre une abstention."
                )
            return _ok(payload)

        async def catalog_toggle_exec(p: CatalogToggleParams):
            descriptors = self._known_sources()
            if not descriptors:
                return _fail("aucune source déclarée")
            wanted = sorted(
                {source_id.strip() for source_id in p.source_ids if source_id.strip()}
            )
            if not wanted:
                return _fail("aucun identifiant de source fourni")
            unknown = sorted(set(wanted) - set(descriptors))
            if unknown:
                return _fail("source(s) inconnue(s) : " + ", ".join(unknown))
            from mnemosyne.source_flags import active_flags

            flags = active_flags()
            temporary = sorted(set(wanted) & set(flags))
            if temporary:
                details = ", ".join(
                    f"{source_id} ({flags[source_id].get('reason') or 'temporaire'})"
                    for source_id in temporary
                )
                return _fail(
                    "source(s) temporairement désactivée(s) par l'opérateur : "
                    + details
                )
            enabled = self._enabled_source_ids()
            blocked = sorted(set(wanted) - enabled)
            if blocked:
                return _fail(
                    "bascule impossible : "
                    + ", ".join(f"{sid} (désactivée globalement)" for sid in blocked)
                    + ". Seul l'opérateur peut l'activer globalement "
                    "(config/sources/<id>.yaml)."
                )
            current = set(self._source_scope)
            turned_on: list[str] = []
            turned_off: list[str] = []
            for source_id in wanted:
                if source_id in current:
                    current.discard(source_id)
                    turned_off.append(source_id)
                else:
                    current.add(source_id)
                    turned_on.append(source_id)
            self._source_scope = current
            self._save_progress()
            changes: list[str] = []
            if turned_on:
                changes.append("activée(s) : " + ", ".join(turned_on))
            if turned_off:
                changes.append("désactivée(s) : " + ", ".join(turned_off))
            summary = " · ".join(changes) if changes else "aucun changement"
            suffix = (
                " Périmètre vide : aucune recherche ne renverra de résultat."
                if not current
                else ""
            )
            return _ok(
                f"{summary} — périmètre : {len(current)}/{len(enabled)} source(s)."
                + suffix
            )

        async def source_search_exec(p: SourceSearchParams):
            if self._source_search_calls >= MAX_SOURCE_SEARCHES:
                return _fail(
                    f"budget de {MAX_SOURCE_SEARCHES} recherches de sources épuisé : "
                    "utilise les pistes déjà trouvées pour demander une source "
                    "avec request_source, ou abstiens-toi."
                )
            attempt_number = self._source_search_calls + 1
            attempt = f"recherche de source {attempt_number}/{MAX_SOURCE_SEARCHES}"
            try:
                results, provider, search_warning = await self._web_search(
                    p.query,
                    limit=p.limit,
                    purpose=(
                        "Trouver une institution patrimoniale (archives, "
                        "bibliothèque, musée, université) ou un agrégateur/API "
                        f"d'images historiques sur : {p.query}"
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - a search failure is recoverable
                return _fail(f"{attempt} — recherche web impossible : {exc}")
            self._source_search_calls = attempt_number
            self._save_progress()
            results = _normalise_source_results(results)
            if not results:
                return _ok(
                    f"{attempt} — {provider} : aucun résultat exploitable pour "
                    f"{p.query!r} (domaines sociaux/génériques filtrés)."
                )
            triage, triage_warning = await self._triage_web_leads(
                results, query=p.query, kind="source"
            )
            lines = [
                f"{attempt} — {provider} : {len(results)} piste(s) de SOURCES "
                f"pour {p.query!r}.",
                "Pas une recherche d'image : ne récupère aucune image ici. "
                "Regarde le type, le domaine et ce que le site expose, puis "
                "demande son ajout avec request_source.",
            ]
            if search_warning:
                lines.append(f"⚠️ {search_warning}")
            if triage and triage.kept:
                lines[0] += (
                    f" Triage : {len(triage.kept)}/{len(results)} retenues "
                    f"({len(triage.dropped)} écartées)."
                )
                shown = triage.kept[: p.limit]
                for number, item in enumerate(shown, start=1):
                    row = item.lead
                    lines.append(
                        f"{number}. [{row['kind']} · {_triage_mark(item)}] "
                        f"{row['title']} — {row['url']}"
                    )
                    if row["snippet"]:
                        lines.append(f"   {row['snippet']}")
                if triage.dropped:
                    lines.append(
                        "Écartées par le triage (négatif franc) : "
                        + _dropped_summary(triage.dropped)
                    )
                    lines.append(
                        "Un site écarté peut cacher une page précise (club, "
                        "marque, passionné) : reformule avec « archives », "
                        "« photothèque », « fonds » ou « collection » avant de "
                        "l'abandonner."
                    )
                if any(item.label == "incertain" for item in shown):
                    lines.append(
                        "Les pistes « ? » sont incertaines : gardées par "
                        "précaution, à vérifier avec probe_source."
                    )
            else:
                if triage_warning:
                    lines.append(f"⚠️ {triage_warning}")
                for number, row in enumerate(results[: p.limit], start=1):
                    lines.append(
                        f"{number}. [{row['kind']}] {row['title']} — {row['url']}"
                    )
                    if row["snippet"]:
                        lines.append(f"   {row['snippet']}")
            lines.append(
                "Vérifie les 2-3 meilleures pistes avec probe_source avant "
                "request_source : une piste n'est pas une source."
            )
            return _ok("\n".join(lines))

        async def probe_source_exec(p: ProbeSourceParams):
            if self._source_probe_calls >= MAX_SOURCE_PROBES:
                return _fail(
                    f"budget de {MAX_SOURCE_PROBES} vérifications de source épuisé : "
                    "utilise les endpoints déjà inspectés pour request_source, ou "
                    "abstiens-toi."
                )
            url = p.url.strip()
            if not url.startswith(("http://", "https://")):
                return _fail("URL invalide : http(s) attendu")
            attempt_number = self._source_probe_calls + 1
            attempt = f"vérification de source {attempt_number}/{MAX_SOURCE_PROBES}"
            try:
                async with HttpClient(timeout=20.0) as client:
                    resp = await client.get(
                        url,
                        accept=(
                            "text/html,application/json,application/xml;q=0.9,"
                            "*/*;q=0.5"
                        ),
                    )
            except Exception as exc:  # noqa: BLE001 - a probe failure is recoverable
                return _fail(f"{attempt} — endpoint inaccessible : {exc}")
            self._source_probe_calls = attempt_number
            self._save_progress()
            content_type = resp.headers.get("content-type", "").lower()
            body = resp.text[: p.max_chars]
            lines = [
                f"{attempt} — {url}",
                f"HTTP {resp.status_code} · {content_type or 'content-type inconnu'} "
                f"· {len(resp.content)} octets",
            ]
            if "json" in content_type:
                try:
                    data = resp.json()
                    if isinstance(data, dict):
                        keys = ", ".join(str(key) for key in list(data)[:15])
                        lines.append("JSON — clés : " + keys)
                        if any(
                            marker in data
                            for marker in ("@context", "sequences", "manifests")
                        ) or str(data.get("type") or "").lower() == "manifest":
                            lines.append("IIIF manifest probable.")
                        sample = json.dumps(data, ensure_ascii=False)[: p.max_chars]
                        lines.append(sample)
                    elif isinstance(data, list):
                        lines.append(f"JSON — liste de {len(data)} élément(s)")
                        lines.append(
                            json.dumps(data[:3], ensure_ascii=False)[: p.max_chars]
                        )
                except ValueError:
                    lines.append("JSON invalide ; extrait brut :")
                    lines.append(body)
            elif "xml" in content_type:
                lowered = body.lower()
                if "manifest" in lowered or "iiif" in lowered:
                    lines.append("XML / IIIF manifest probable ; début du document :")
                else:
                    lines.append("XML ; début du document :")
                lines.append(body)
            elif content_type.startswith("image/"):
                lines.append(
                    "Réponse image directe : ne l'utilise pas comme source ni comme "
                    "preuve ; les images viennent de catalog_search."
                )
            else:
                lowered = body.lower()
                if "<form" in lowered or 'type="search"' in lowered:
                    lines.append("HTML avec formulaire de recherche probable.")
                lines.append(body or "(corps vide)")
            return _ok("\n".join(lines))

        async def web_research_exec(p: WebResearchParams):
            if self._web_research_calls >= MAX_WEB_RESEARCH:
                return _fail(
                    f"budget de {MAX_WEB_RESEARCH} recherches de contexte épuisé : "
                    "utilise ce que tu as déjà lu ou demande à l'opérateur."
                )
            attempt_number = self._web_research_calls + 1
            attempt = f"recherche de contexte {attempt_number}/{MAX_WEB_RESEARCH}"
            try:
                results, provider, search_warning = await self._web_search(
                    p.query,
                    limit=p.limit,
                    purpose=(
                        "Trouver un contexte historique fiable (personne, lieu, "
                        f"événement, technique, entreprise) sur : {p.query}"
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - best effort
                return _fail(f"{attempt} — recherche impossible : {exc}")
            self._web_research_calls = attempt_number
            self._save_progress()
            cleaned: list[dict[str, str]] = []
            seen: set[str] = set()
            for row in results:
                url = str(row.get("url") or "").strip()
                if not url.startswith(("http://", "https://")) or url in seen:
                    continue
                seen.add(url)
                cleaned.append(row)
            results = cleaned
            if not results:
                return _ok(
                    f"{attempt} — {provider} : aucun résultat pour {p.query!r}."
                )
            triage, triage_warning = await self._triage_web_leads(
                results, query=p.query, kind="context"
            )
            if triage and triage.kept:
                shown = triage.kept[: p.limit]
                leads = [item.lead for item in shown]
            else:
                shown = []
                leads = results[: p.limit]

            pages: dict[str, Any] = {}
            fetch_urls = [str(row.get("url") or "") for row in leads[:2]]
            tiny_key = resolve_tinyfish_key(self.vault_get)
            if tiny_key and self.config.resolver.tinyfish_enabled and fetch_urls:
                try:
                    pages = await tiny_fetch(
                        fetch_urls,
                        key=tiny_key,
                        purpose=(
                            "Lire un contexte historique fiable sur : " + p.query
                        ),
                        timeout=float(self.config.resolver.tinyfish_timeout_s),
                        max_chars=1200,
                    )
                except Exception as exc:  # noqa: BLE001 - plain fetch fallback
                    log.debug("TinyFetch failed: %s", exc)

            lines = [
                f"{attempt} — {provider} : contexte externe pour {p.query!r}.",
                "Texte seulement : ne cherche aucune image ici, ne demande aucune "
                "source ici. Utilise ce contexte pour comprendre la phrase ; "
                "les images viennent uniquement de catalog_search.",
            ]
            if search_warning:
                lines.append(f"⚠️ {search_warning}")
            if triage and triage.kept:
                lines[0] += (
                    f" Triage : {len(triage.kept)}/{len(results)} retenues "
                    f"({len(triage.dropped)} écartées)."
                )
            elif triage_warning:
                lines.append(f"⚠️ {triage_warning}")

            for number, row in enumerate(leads, start=1):
                mark = (
                    f"[{_triage_mark(shown[number - 1])}] "
                    if shown
                    else ""
                )
                lines.append(f"{number}. {mark}{row['title']} — {row['url']}")
                snippet = row["snippet"]
                if number <= 2:
                    page = pages.get(str(row.get("url") or ""))
                    if page is not None:
                        snippet = page.text
                    else:
                        fetched = await _fetch_page_text(str(row.get("url") or ""))
                        if fetched:
                            snippet = fetched
                if snippet:
                    lines.append(f"   {snippet}")
            if triage and triage.kept and triage.dropped:
                lines.append(
                    "Écartées par le triage (négatif franc) : "
                    + _dropped_summary(triage.dropped)
                )
            return _ok("\n".join(lines))

        async def catalog_inventory_exec(_p: EmptyParams):
            from mnemosyne.source_flags import active_flags, flag_summary

            descriptors = sorted(
                self._known_sources().values(), key=lambda descriptor: descriptor.id
            )
            if not descriptors:
                return _ok("aucune source déclarée")
            flags = active_flags()
            enabled = {
                descriptor.id
                for descriptor in descriptors
                if descriptor.enabled and descriptor.id not in flags
            }
            scope = self._source_scope
            active_scope = {source_id for source_id in scope if source_id not in flags}
            health = {row["id"]: row for row in self.db.list_sources()}
            lines: list[str] = []
            for descriptor in descriptors:
                in_scope = descriptor.id in active_scope
                state = health.get(descriptor.id) or {}
                bits = [
                    f"{descriptor.id} — {descriptor.name}",
                    f"global={'activée' if descriptor.enabled else 'désactivée'}",
                    f"recherche={'oui' if in_scope else 'non'}",
                    f"état={state.get('state') or '?'}",
                ]
                if state.get("updated_at"):
                    bits.append(f"maj={state['updated_at']}")
                if state.get("failure_count"):
                    bits.append(f"échecs consécutifs={state['failure_count']}")
                if state.get("last_ok_at"):
                    bits.append(f"dernier OK={str(state['last_ok_at'])[:16]}")
                last_error = " ".join(str(state.get("last_error") or "").split())
                if last_error:
                    if len(last_error) > 140:
                        last_error = last_error[:137].rstrip() + "…"
                    bits.append("dernière erreur=" + last_error)
                if descriptor.id in flags:
                    summary = flag_summary(descriptor.id, flags[descriptor.id])
                    until = summary.get("until")
                    bits.append(
                        "temporaire: "
                        + str(summary.get("reason"))
                        + (f" (jusqu'au {until})" if until else "")
                    )
                place = " · ".join(
                    value
                    for value in (
                        descriptor.institution,
                        descriptor.country,
                        descriptor.license,
                    )
                    if value
                )
                if place:
                    bits.append(place)
                bits.append(
                    "accès: "
                    + " · ".join(
                        value
                        for value in (
                            str(descriptor.protocol.value),
                            descriptor.base_url,
                            "auth=" + str(descriptor.auth.value),
                        )
                        if value
                    )
                )
                if descriptor.tags:
                    bits.append("tags: " + ", ".join(descriptor.tags[:5]))
                    types = _source_document_types(descriptor.tags)
                    if types:
                        bits.append("types: " + ", ".join(types))
                context = " ".join((descriptor.notes or "").split())
                if context:
                    if len(context) > 240:
                        context = context[:237].rstrip() + "…"
                    bits.append("contexte: " + context)
                lines.append("- " + " — ".join(bits))
            header = (
                f"{len(descriptors)} source(s) — {len(enabled)} activée(s) "
                f"globalement · périmètre de recherche : {len(active_scope)}."
            )
            coverage: dict[str, int] = {}
            active_coverage: dict[str, set[str]] = {}
            state_counts: dict[str, int] = {}
            for descriptor in descriptors:
                labels = _source_document_types(descriptor.tags)
                for label in labels:
                    coverage[label] = coverage.get(label, 0) + 1
                    if descriptor.id in active_scope:
                        active_coverage.setdefault(label, set()).add(descriptor.id)
                state = str((health.get(descriptor.id) or {}).get("state") or "?")
                state_counts[state] = state_counts.get(state, 0) + 1
            summary: list[str] = []
            if coverage:
                summary.append(
                    "types de documents: "
                    + ", ".join(
                        f"{label} ({count})"
                        for label, count in sorted(
                            coverage.items(), key=lambda item: (-item[1], item[0])
                        )
                    )
                )
            if active_coverage:
                summary.append(
                    "périmètre actif par type: "
                    + ", ".join(
                        f"{label} ({len(ids)}): {', '.join(sorted(ids)[:3])}"
                        for label, ids in sorted(active_coverage.items())
                    )
                )
            if state_counts:
                summary.append(
                    "états: "
                    + ", ".join(
                        f"{state} ({count})"
                        for state, count in sorted(state_counts.items())
                    )
                )
            request_groups: dict[str, list[dict]] = {}
            for request in self.db.all_resolver_requests():
                source_id = str(request.get("source_id") or "").strip().lower()
                if not source_id:
                    continue
                if source_id.endswith(("_browser", "_fetch", "_proxy", "_mirror")):
                    continue
                family = source_family(source_id)
                if family:
                    request_groups.setdefault(family, []).append(request)
            request_lines: list[str] = []
            if request_groups:
                request_lines.append(
                    "Demandes de source (Atelier) — une source = une mission, "
                    "les variantes sont regroupées par famille :"
                )
                ordered_groups = sorted(
                    request_groups.items(),
                    key=lambda item: int(item[1][-1]["id"]),
                    reverse=True,
                )
                for family, requests in ordered_groups[:8]:
                    latest = requests[-1]
                    mission_id = int(latest.get("agent_task_id") or 0)
                    mission = self.db.get_task(mission_id) if mission_id else None
                    mission_status = str((mission or {}).get("status") or "introuvable")
                    request_status = str(latest.get("status") or "?")
                    catalog = (
                        "au catalogue"
                        if family in self._known_sources()
                        else "hors catalogue"
                    )
                    flags = [f"{len(requests)} demande(s)"]
                    flags.append(f"demande={request_status}")
                    flags.append(f"mission={mission_status}")
                    if request_status == "covered":
                        flags.append("déjà couverte — utilise la source canonique")
                    request_lines.append(
                        f"- {family} — mission #{mission_id or '?'} "
                        f"· {catalog} · " + " · ".join(flags)
                    )
                if len(request_groups) > 8:
                    request_lines.append(
                        f"- … {len(request_groups) - 8} autre(s) source(s) demandée(s)"
                    )
                request_lines.append(
                    "Règle : une source = une mission ; une mission ouverte se lie, "
                    "une mission terminale ne se recrée pas. Si une famille est au "
                    "catalogue, utilise la source canonique (ex. `gallica_presse`) "
                    "et ne demande pas de variante `_articles`, `_fascicules`, "
                    "`_images_items`."
                )
            return _ok(
                header
                + ("\n" + " · ".join(summary) if summary else "")
                + "\n"
                + ("\n".join(request_lines) + "\n" if request_lines else "")
                + "\n".join(lines)
            )

        async def video_context_exec(p: VideoContextParams):
            segment_id = self._segment_id()
            if not segment_id:
                return _fail("aucune phrase associée à cette session")
            from mnemosyne.resolver.context import video_context_card

            card = video_context_card(
                self.db,
                segment_id,
                before=p.before,
                after=p.after,
                include_summary=p.include_summary,
                max_chars=12000,
            )
            if not card:
                return _fail("contexte vidéo indisponible pour cette phrase")
            return _ok(card)

        async def search_transcript_exec(p: SearchTranscriptParams):
            video_id = self._video_id()
            if not video_id:
                return _fail("aucune vidéo associée à cette session")
            matches = self.db.search_resolver_corpus(
                video_id, p.query, limit=p.limit
            )
            if not matches:
                return _ok(
                    f"aucun passage pour {p.query!r} dans la transcription de "
                    f"{video_id} — essaie un synonyme ou un mot plus court."
                )
            from mnemosyne.resolver.context import format_time, segment_label

            lines = [
                f"{len(matches)} passage(s) pour {p.query!r} dans la vidéo :"
            ]
            for segment in matches:
                lines.append(
                    f"- [{segment_label(segment)}] "
                    f"{format_time(segment.get('start_s'))} — "
                    f"{str(segment.get('text') or '').strip()}"
                )
            return _ok("\n".join(lines))

        async def read_transcript_exec(p: ReadTranscriptParams):
            video_id = self._video_id()
            if not video_id:
                return _fail("aucune vidéo associée à cette session")
            if p.end_s <= p.start_s:
                return _fail("plage invalide : end_s doit être après start_s")
            from mnemosyne.resolver.context import format_time, segment_label

            segments = self.db.resolver_corpus_window(
                video_id, start_s=p.start_s, end_s=p.end_s, limit=p.limit
            )
            if not segments:
                return _ok(
                    f"aucun segment entre {format_time(p.start_s)} et "
                    f"{format_time(p.end_s)}."
                )
            lines = [
                f"{len(segments)} segment(s) entre {format_time(p.start_s)} et "
                f"{format_time(p.end_s)} :"
            ]
            for segment in segments:
                lines.append(
                    f"- [{segment_label(segment)}] "
                    f"{format_time(segment.get('start_s'))} — "
                    f"{str(segment.get('text') or '').strip()}"
                )
            return _ok("\n".join(lines))

        async def request_source_exec(p: RequestSourceParams):
            if self.task_id is None:
                return _fail("aucune session resolver ouverte")
            if self.config.dev.sources_freeze:
                return _fail(
                    "l'onboarding des sources est gelé (dev.sources_freeze) : "
                    "n'en demande pas, enregistre ton résultat avec les sources "
                    "actuelles."
                )
            api_url = p.api_url.strip()
            if not api_url.startswith(("http://", "https://")):
                return _fail(
                    "une demande de source doit inclure une URL d'API, de "
                    "documentation ou de portail en http(s) : vérifie-la avec "
                    "probe_source avant d'appeler request_source."
                )
            lowered_url = api_url.lower()
            if re.search(
                r"\.(?:jpe?g|png|gif|webp|tiff?|bmp|svg|avif)(?:[?#]|$)", lowered_url
            ) or ("/iiif/" in lowered_url and "/full/" in lowered_url):
                return _fail(
                    "l'URL fournie est une image : ce n'est pas un endpoint de "
                    "source. Donne l'API, la documentation ou le portail de "
                    "recherche de l'institution."
                )
            if any(
                blocked in domain_of(api_url)
                for blocked in (
                    "facebook.com",
                    "instagram.com",
                    "pinterest.",
                    "wikipedia.org",
                )
            ):
                return _fail(
                    "l'URL fournie pointe vers un réseau social ou une "
                    "encyclopédie, pas vers une source archivistique."
                )
            lowered_id = p.source_id.strip().lower()
            if not lowered_id:
                return _fail(
                    "source_id manquant : donne un identifiant stable en snake_case."
                )
            if lowered_id.endswith(("_browser", "_fetch", "_proxy", "_mirror")):
                return _fail(
                    "identifiant de source refusé : une source n'est pas un "
                    "navigateur, un proxy ou un miroir de récupération d'images. "
                    "Demande une vraie archive/API, ou abstiens-toi."
                )
            if p.specialisation:
                lowered = f"{p.source_id} {p.source_name} {p.reason}".lower()
                bypass_words = (
                    "contourn",
                    "bypass",
                    "proxy",
                    "miroir",
                    "cloudflare",
                    "waf",
                    "récupération d'images",
                    "recuperation d'images",
                    "fix resolver 403",
                )
                if any(word in lowered for word in bypass_words):
                    return _fail(
                        "spécialisation refusée : une source n'est pas un "
                        "contournement de 403/Cloudflare ni un proxy d'images. "
                        "Corrige le fetcher, utilise une variante officielle, "
                        "change d'image ou abstiens-toi."
                    )
            known = self._known_sources()
            wanted = _name_tokens(p.source_id, p.source_name)
            if p.source_id in known:
                descriptor = known[p.source_id]
                if not descriptor.enabled:
                    return _fail(
                        f"la source {p.source_id} est déjà au catalogue mais "
                        "désactivée globalement : seul l'opérateur peut l'activer "
                        "(licence ou qualité). Ne la redemande pas."
                    )
                return _fail(
                    f"la source {p.source_id} est déjà au catalogue (activée). "
                    f"Bascule-la dans ton périmètre avec "
                    f"catalog_toggle(source_ids=['{p.source_id}']) si elle n'y est "
                    "pas, puis interroge-la avec catalog_search ; "
                    "si elle ne renvoie rien, c'est un trou de couverture interne, "
                    "pas une source manquante."
                )
            requested_id = p.source_id.strip().lower()
            for descriptor in known.values():
                existing_id = descriptor.id.lower()
                # `gallica_bnf` is `gallica` + a qualifier: same provider, new name.
                same_family = requested_id.startswith(f"{existing_id}_") or existing_id.startswith(
                    f"{requested_id}_"
                )
                same_alias = (
                    source_alias(requested_id) == existing_id
                    or requested_id == source_alias(existing_id)
                )
                if ((same_family or same_alias) and not p.specialisation) or (
                    not p.specialisation
                    and _same_source(
                        wanted, _name_tokens(descriptor.id, descriptor.name)
                    )
                ):
                    if not descriptor.enabled:
                        return _fail(
                            f"la source demandée ({p.source_name}) est déjà couverte "
                            f"par `{descriptor.id}`, désactivée globalement : seul "
                            "l'opérateur peut l'activer. Ne la redemande pas."
                        )
                    return _fail(
                        f"la source demandée ({p.source_name}) est déjà couverte par "
                        f"`{descriptor.id}` (activée). Bascule-la dans ton périmètre "
                        f"avec catalog_toggle(source_ids=['{descriptor.id}']) si elle "
                        "n'y est pas, puis interroge-la avec catalog_search ; un "
                        "résultat vide n'autorise pas à recréer la même source. Si "
                        "c'est une vraie spécialisation (périmètre différent), "
                        "rappelle request_source avec specialisation=true et explique "
                        "la différence dans `reason`."
                    )
            segment_id = self._segment_id()
            # A source id has exactly one mission. Any earlier request for the
            # same id -- open, done, failed or in review -- is terminal history;
            # `specialisation` may propose a sibling id, never replay this one.
            requested_alias = source_alias(p.source_id)
            exact_history = [
                request
                for request in self.db.all_resolver_requests()
                if source_alias(request.get("source_id")) == requested_alias
            ]
            if exact_history:
                latest = exact_history[-1]
                mission_id = int(latest.get("agent_task_id") or 0)
                mission = self.db.get_task(mission_id) if mission_id else None
                status = str((mission or {}).get("status") or "")
                if mission is not None and status in ("pending", "running"):
                    if int(latest.get("resolver_task_id") or 0) == self.task_id:
                        return _fail(
                            f"cette source est déjà demandée par toi (request "
                            f"#{latest['id']}) : appelle wait_for_sources et arrête "
                            "ton tour."
                        )
                    try:
                        request_id = self.db.create_resolver_request(
                            self.task_id,
                            sentence_id=segment_id,
                            source_id=p.source_id,
                            source_name=p.source_name,
                            agent_task_id=mission_id,
                        )
                    except Exception as exc:  # noqa: BLE001
                        return _fail(
                            f"lien vers la mission existante non enregistré : {exc}"
                        )
                    return _ok(
                        f"source déjà demandée par une autre résolution : liée à la "
                        f"mission #{mission_id} (request #{request_id}). Arrête ton "
                        "tour ; tu seras réveillé quand toutes les missions liées "
                        "seront terminales."
                    )
                note = " ".join(str((mission or {}).get("note") or "").split())
                if len(note) > 220:
                    note = note[:217].rstrip() + "…"
                if str(latest.get("status") or "") == "covered":
                    family = source_family(p.source_id)
                    return _fail(
                        f"cette demande est déjà couverte par la source canonique "
                        f"`{family or source_alias(p.source_id)}` : utilise-la "
                        "avec catalog_toggle puis catalog_search, ne recrée pas "
                        "de mission."
                    )
                if source_alias(p.source_id) in known:
                    return _fail(
                        f"la source `{p.source_id}` est déjà au catalogue : bascule-la "
                        "dans ton périmètre avec catalog_toggle et interroge-la avec "
                        "catalog_search. Ne recrée pas de mission."
                    )
                if status == "done":
                    return _fail(
                        f"la source `{p.source_id}` a déjà une mission #{mission_id} "
                        "terminée, mais elle n'est pas encore au catalogue (PR en "
                        "revue/merge en attente). Ne recrée pas de mission : attends "
                        "le merge ou demande à l'opérateur."
                    )
                if mission is None:
                    return _fail(
                        f"la source `{p.source_id}` a déjà une demande (request "
                        f"#{latest['id']}) mais sa mission est introuvable. Ne recrée "
                        "pas de mission : demande à l'opérateur."
                    )
                suffix = f" — {note}" if note else ""
                return _fail(
                    f"la source `{p.source_id}` a déjà été demandée (mission "
                    f"#{mission_id}, statut {status}){suffix}. Ne recrée pas de "
                    "mission : cherche une autre source ou demande à l'opérateur."
                )

            family = source_family(p.source_id)
            family_history = [
                request
                for request in self.db.all_resolver_requests()
                if request.get("source_id")
                and source_family(request.get("source_id")) == family
                and str(request.get("source_id") or "").strip().lower()
                != requested_id
            ]
            if family_history and not p.specialisation:
                latest_family = family_history[-1]
                return _fail(
                    f"une mission de la même famille (`{family}`) existe déjà "
                    f"(mission #{latest_family.get('agent_task_id')}, source "
                    f"`{latest_family.get('source_id')}`). Si c'est un profil "
                    "différent, rappelle request_source avec specialisation=true "
                    "et explique la différence ; sinon ne recrée pas."
                )

            # A failed/abandoned request is history: do not loop on a source the
            # Atelier already refused or could not add. A deliberate
            # specialisation (new profile) may still be proposed.
            for request in self.db.all_resolver_requests():
                same = request.get("source_id") == p.source_id or _same_source(
                    wanted,
                    _name_tokens(request.get("source_id"), request.get("source_name")),
                )
                if same and request.get("status") == "failed" and not p.specialisation:
                    return _fail(
                        f"cette source a déjà été demandée puis refusée/abandonnée "
                        f"(request #{request['id']}, tâche #{request.get('agent_task_id')}). "
                        "Ne la redemande pas : cherche une autre source ou abstiens-toi."
                    )
            for request in self.db.open_resolver_requests():
                if p.specialisation and request.get("source_id") != p.source_id:
                    # A deliberate sibling profile is not the same mission.
                    continue
                same = request.get("source_id") == p.source_id or _same_source(
                    wanted,
                    _name_tokens(request.get("source_id"), request.get("source_name")),
                )
                if not same:
                    continue
                if int(request.get("resolver_task_id") or 0) == self.task_id:
                    return _fail(
                        f"cette source est déjà demandée par toi (request "
                        f"#{request['id']}) : appelle wait_for_sources et arrête "
                        "ton tour."
                    )
                agent_task_id = int(request.get("agent_task_id") or 0)
                mission = self.db.get_task(agent_task_id) if agent_task_id else None
                if mission is None or mission.get("status") not in ("pending", "running"):
                    return _fail(
                        "cette source a déjà été demandée mais sa mission n'est plus "
                        "ouverte : ne crée pas de doublon ; attends son réveil ou "
                        "cherche une autre source."
                    )
                try:
                    request_id = self.db.create_resolver_request(
                        self.task_id,
                        sentence_id=segment_id,
                        source_id=p.source_id,
                        source_name=p.source_name,
                        agent_task_id=agent_task_id,
                    )
                except Exception as exc:  # noqa: BLE001 - never break the session
                    return _fail(f"lien vers la mission existante non enregistré : {exc}")
                return _ok(
                    f"source déjà demandée par une autre résolution : liée à la "
                    f"mission #{agent_task_id} (request #{request_id}). Arrête ton "
                    "tour ; tu seras réveillé quand toutes les missions liées seront "
                    "terminales."
                )
            # Same host is allowed: a photo-only sibling of a text connector is
            # a legitimate specialisation (see wikimedia_commons_photos). The
            # duplicate *id* is the only hard error.
            host = domain_of(p.api_url) if p.api_url else ""
            same_host = [
                descriptor
                for descriptor in known.values()
                if host and domain_of(descriptor.base_url) == host
            ]
            objective = (
                f"Intégrer la source {p.source_name} ({p.source_id}) au catalogue.\n"
                f"Couverture attendue : {p.reason}\n"
                + (f"API/docs : {p.api_url}\n" if p.api_url else "")
                + "Ajoute le descripteur, le connecteur, les tests et la doc, puis "
                "ouvre la PR. Une fois la source terminale, les résolutions liées "
                "seront réveillées et retesteront avec la meta API à jour."
            )
            try:
                agent_task_id = self.db.enqueue_task(
                    p.agent,
                    objective,
                    payload={
                        "kind": "resolver_source",
                        "resolver_task_id": self.task_id,
                        "segment_id": segment_id,
                        "source_id": p.source_id,
                        "source_name": p.source_name,
                        "reason": p.reason,
                        "api_url": p.api_url,
                    },
                )
                request_id = self.db.create_resolver_request(
                    self.task_id,
                    sentence_id=segment_id,
                    source_id=p.source_id,
                    source_name=p.source_name,
                    agent_task_id=agent_task_id,
                )
            except Exception as exc:  # noqa: BLE001 - never break the session
                return _fail(f"demande de source non enregistrée : {exc}")
            note = ""
            if same_host:
                note = (
                    f" Note : l'hôte {host} est déjà couvert par {same_host[0].id} — "
                    "précise dans la raison en quoi ce profil de recherche diffère."
                )
            if family_history:
                latest_family = family_history[-1]
                note += (
                    f" Famille `{family}` déjà demandée (mission "
                    f"#{latest_family.get('agent_task_id')}, source "
                    f"`{latest_family.get('source_id')}`) : spécialisation acceptée."
                )
            return _ok(
                f"tâche agent #{agent_task_id} créée (request #{request_id}) pour "
                f"{p.source_name} ; la session resolver sera parquée tant que la source "
                f"n'est pas terminale.{note}"
            )

        async def record_illustration_exec(p: RecordIllustrationParams):
            if self.task_id is None:
                return _fail("aucune session resolver ouverte")
            pending = self.db.pending_asks_for(self.task_id)
            if pending:
                return _fail(
                    "une question est en attente auprès de l'opérateur "
                    f"(#{pending[0]['id']}) : attends sa réponse avant "
                    "d'enregistrer une illustration."
                )
            inspected = await self._inspect_catalog_asset(
                p.asset_id,
                image_url=p.image_url,
                thumbnail_url=p.thumbnail_url,
                page_url=p.page_url,
            )
            if not inspected.get("ok"):
                return _fail(str(inspected.get("error") or "image refusée"))
            asset = inspected["asset"]
            checked = inspected["checked"]
            image_url = str(inspected["image_url"])
            image_hash = dhash(checked.get("preview"))
            if image_hash:
                for existing in self.db.resolver_illustration_hashes(
                    exclude_task_id=self.task_id
                ):
                    distance = hamming(image_hash, existing.get("image_hash"))
                    if distance <= int(self.config.resolver.duplicate_hash_distance):
                        return _fail(
                            "doublon perceptuel : cette image ressemble à une image "
                            f"déjà utilisée pour la phrase « {existing.get('sentence')} » "
                            f"(tâche #{existing.get('resolver_task_id')}, "
                            f"segment {existing.get('segment_id') or '?'}, source "
                            f"{existing.get('source_key') or '?'}, distance {distance}). "
                            "Choisis une autre image."
                        )

            existing_url = self.db.get_resolver_illustration_by_url(image_url)
            if (
                existing_url is not None
                and int(existing_url["resolver_task_id"]) != self.task_id
            ):
                return _fail(
                    "cette image est déjà utilisée pour la phrase "
                    f"« {existing_url['sentence']} » (tâche #{existing_url['resolver_task_id']}, "
                    f"segment {existing_url.get('segment_id') or '?'}, source "
                    f"{existing_url.get('source_key') or '?'}). Choisis une autre image."
                )
            if p.asset_id:
                existing_asset = self.db.get_resolver_illustration_by_asset(p.asset_id)
                if (
                    existing_asset is not None
                    and int(existing_asset["resolver_task_id"]) != self.task_id
                ):
                    return _fail(
                        "cet asset est déjà utilisé pour la phrase "
                        f"« {existing_asset['sentence']} » (tâche "
                        f"#{existing_asset['resolver_task_id']}). Choisis un autre asset."
                    )

            source_key, source_kind = self._source_info()
            warnings = [
                {"level": "warning", "message": message}
                for message in checked.get("warnings") or []
            ]
            evidence = p.evidence or f"{p.image_context} — {image_url}"
            try:
                self.db.upsert_resolver_illustration(
                    self.task_id,
                    segment_id=self._segment_id(),
                    sentence=p.sentence,
                    context=p.context,
                    image_url=image_url,
                    image_context=p.image_context,
                    source_key=source_key,
                    source_kind=source_kind,
                    asset_id=p.asset_id,
                    page_url=asset.get("page_url") or p.page_url,
                    source_id=asset.get("source_id") or p.source_id,
                    content_type=checked.get("content_type"),
                    image_format=checked.get("image_format"),
                    width=checked.get("width"),
                    height=checked.get("height"),
                    image_bytes=checked.get("image_bytes"),
                    image_hash=image_hash,
                    quality=warnings,
                    evidence=evidence[:4000],
                )
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001
                return _fail(f"illustration non enregistrée : {exc}")
            details = (
                f"illustration provisoire enregistrée ({p.status}) : {image_url} — "
                f"{checked.get('width')}×{checked.get('height')}, "
                f"{checked.get('image_bytes')} octets. "
                "Fais valider par l'opérateur (ask_operator). S'il valide, appelle "
                "record_result(match/partial) pour figer le verdict ; s'il refuse, "
                "rappelle record_illustration avec une autre image (la dernière "
                "remplace la précédente), ou record_result(no_match) si aucune ne convient."
            )
            if warnings:
                details += " Avertissements : " + " ; ".join(
                    item["message"] for item in warnings
                )
            content: list[Any] = [details]
            preview = checked.get("preview")
            if preview:
                content.append(ImageContentBlock(data=preview))
            return ToolResult(
                content=content,
                success=True,
                metadata=ToolUseCountMetadata(),
            )

        async def preview_candidate_exec(p: PreviewCandidateParams):
            if self.task_id is None:
                return _fail("aucune session resolver ouverte")
            max_previews = max(1, int(self.config.resolver.max_previews))
            if (
                p.asset_id not in self._previewed_assets
                and self._preview_calls >= max_previews
            ):
                return _fail(
                    f"budget de {max_previews} aperçus épuisé : choisis parmi "
                    "les candidats déjà vus, ou enregistre une abstention."
                )
            inspected = await self._inspect_catalog_asset(p.asset_id)
            if not inspected.get("ok"):
                return _fail(str(inspected.get("error") or "aperçu impossible"))
            if p.asset_id not in self._previewed_assets:
                self._previewed_assets.add(p.asset_id)
                self._preview_calls += 1
                self._save_progress()
            checked = inspected["checked"]
            warnings = list(checked.get("warnings") or [])
            meta = self._catalog_assets.get(p.asset_id) or {}
            facts = " · ".join(
                value
                for value in (
                    str(meta.get("title") or "").strip(),
                    f"année={meta.get('year') or meta.get('date_text') or '?'}",
                    f"source={meta.get('source_id') or '?'}",
                    f"licence={meta.get('license') or 'inconnue'}",
                    f"droits={str(meta.get('rights') or 'inconnus')[:140]}",
                )
                if value
            )
            details = (
                f"aperçu read-only de {p.asset_id} — "
                f"{checked.get('width')}×{checked.get('height')}, "
                f"{checked.get('image_bytes')} octets — {inspected['image_url']}. "
                f"{facts}. Aucune écriture en base. Si l'image correspond, appelle "
                "record_illustration pour la retenir."
            )
            if warnings:
                details += " Avertissements : " + " ; ".join(warnings)
            content: list[Any] = [details]
            preview = checked.get("preview")
            if preview:
                content.append(ImageContentBlock(data=preview))
            return ToolResult(
                content=content,
                success=True,
                metadata=ToolUseCountMetadata(),
            )

        async def record_result_exec(p: RecordResultParams):
            if self.task_id is None:
                return _fail("aucune session resolver ouverte")
            illustration = None
            asset_id = None
            if p.status in ("match", "partial"):
                pending = self.db.pending_asks_for(self.task_id)
                if pending:
                    # `ask_operator` ends the turn; a verdict that needs the
                    # human cannot be self-validated while the ask is open.
                    return _fail(
                        "une question est en attente auprès de l'opérateur "
                        f"(#{pending[0]['id']}) : attends sa réponse avant "
                        "d'enregistrer un match/partial."
                    )
                illustration = self.db.get_resolver_illustration_for_task(self.task_id)
                if illustration is None:
                    return _fail(
                        "aucune illustration enregistrée : utilise "
                        "`record_illustration` avec l'URL exacte de l'image, la "
                        "phrase, le contexte, le contexte de l'image, puis "
                        "`record_result` pour le verdict."
                    )
                asset_id = str(illustration.get("asset_id") or "")
                if not asset_id:
                    return _fail(
                        "l'illustration n'a pas d'asset_id : réenregistre-la avec "
                        "`record_illustration` avant le verdict."
                    )
                if p.asset_id and str(p.asset_id) != asset_id:
                    return _fail(
                        f"asset_id incohérent : l'illustration est l'asset "
                        f"`{asset_id}`, pas `{p.asset_id}`. Utilise le même asset."
                    )
                review = self.db.latest_resolver_review(self.task_id)
                if review is None or review.get("decision") != "valide":
                    return _fail(
                        "l'image n'a pas été validée par l'opérateur : appelle "
                        "ask_operator (Valide/Refuse/Ambigu) sur cette illustration "
                        "avant record_result(match|partial)."
                    )
                review_asset = str(review.get("asset_id") or "")
                review_url = normalise_image_url(str(review.get("image_url") or ""))
                illustration_url = normalise_image_url(
                    str(illustration.get("image_url") or "")
                )
                if review_asset and review_asset != asset_id:
                    return _fail(
                        "la validation opérateur porte sur un autre asset "
                        f"(`{review_asset}`) : refais valider l'image actuelle."
                    )
                if review_url and review_url != illustration_url:
                    return _fail(
                        "la validation opérateur porte sur une autre image : refais "
                        "valider l'image actuelle."
                    )
                if not review_asset and not review_url:
                    return _fail(
                        "validation opérateur incomplète (asset/URL absents) : refais "
                        "valider l'image actuelle."
                    )
            try:
                if p.status in ("no_match", "ambiguous"):
                    self.db.delete_resolver_illustration_for_task(self.task_id)
                self.db.record_resolver_result(
                    self.task_id,
                    segment_id=self._segment_id(),
                    status=p.status,
                    asset_id=asset_id,
                    evidence=p.evidence[:4000],
                )
            except Exception as exc:  # noqa: BLE001
                return _fail(f"résultat non enregistré : {exc}")
            return _ok(f"résultat enregistré : {p.status}")

        async def ask_exec(p: AskOperatorParams):
            if self.task_id is None:
                return _fail("aucune session resolver ouverte")
            try:
                response = await ask_operator(
                    self.config,
                    self.db,
                    self.vault_get,
                    agent="resolver",
                    task_id=self.task_id,
                    question=p.question,
                    options=[o.model_dump() for o in p.options],
                    image_url=p.image_url,
                )
            except Exception as exc:  # noqa: BLE001 - never break the session
                return _fail(f"question non enregistrée : {exc}")
            if response.get("status") != "answered":
                return _fail(
                    f"pas de réponse de l'opérateur ({response.get('status')}) : "
                    + str(response.get("error") or "réessaie ou abstiens-toi.")
                )
            answer = str(response.get("answer") or "")
            lowered = answer.strip().lower()
            decision = (
                "valide"
                if lowered.startswith("valide")
                else "refuse"
                if lowered.startswith("refuse")
                else "ambigu"
                if lowered.startswith("ambigu")
                else None
            )
            illustration = (
                self.db.get_resolver_illustration_for_task(self.task_id)
                if decision
                else None
            )
            if decision and illustration:
                try:
                    ask = self.db.get_ask(str(response.get("ask_id") or "")) or {}
                    shown_url = str(ask.get("image_url") or "") or None
                    current_url = str(illustration.get("image_url") or "") or None
                    same_image = (
                        shown_url is None
                        or normalise_image_url(shown_url)
                        == normalise_image_url(current_url or "")
                    )
                    asset_id = (
                        str(illustration.get("asset_id") or "") or None
                        if same_image
                        else None
                    )
                    self.db.record_resolver_review(
                        self.task_id,
                        ask_id=str(response.get("ask_id") or ""),
                        decision=decision,
                        asset_id=asset_id,
                        image_url=shown_url or current_url,
                        notes=answer[:1000],
                    )
                except Exception:  # noqa: BLE001 - the answer must still reach the agent
                    log.warning("review not recorded for task #%s", self.task_id)
            return _ok(
                f"réponse de l'opérateur à #{response['ask_id']} : "
                f"{response.get('answer')} — continue avec cette réponse."
            )

        return [
            Tool(
                name="catalog_search",
                description=(
                    "Search the Mnemosyne meta API (catalog connectors) inside the "
                    "current search perimeter. Use catalog_toggle first to choose "
                    "which sources are queried. With `keywords` + `brief`, it also "
                    "scores EVERY candidate's description with the decision model "
                    "(Perplexity Decider via OpenRouter): no image is sent to the "
                    "judge, each keyword gets a presence probability, >=70% is "
                    "present, <30% absent, 30-70% is re-judged with a stricter "
                    "criterion, and a remaining ambiguity is marked `incertain` and "
                    "counts absent. The date is a separate binary question with "
                    "double weight. It returns the top 30 ranked by x/X, not an "
                    "elimination: the others are only below the cutoff. Without "
                    "`keywords`, it returns raw relevance-ranked rows. Use "
                    "preview_candidate on the best 3-5, then reason and ask the "
                    "operator."
                ),
                parameters=CatalogSearchParams,
                executor=catalog_search_exec,
            ),
            Tool(
                name="catalog_inventory",
                description=(
                    "List every source with its global state (enabled/disabled), "
                    "whether it is in the current search perimeter, and a short "
                    "context (institution, country, licence, tags, notes). Check "
                    "it before requesting a source: an absent source can be "
                    "requested, an existing one must not be requested again."
                ),
                parameters=EmptyParams,
                executor=catalog_inventory_exec,
            ),
            Tool(
                name="catalog_toggle",
                description=(
                    "Flip the search state of the listed sources for this session "
                    "only. An active source becomes inactive for catalog_search, "
                    "an inactive one becomes active again; several ids are flipped "
                    "in one call. A globally disabled source cannot be activated "
                    "here. Read catalog_inventory to see the current state."
                ),
                parameters=CatalogToggleParams,
                executor=catalog_toggle_exec,
            ),
            Tool(
                name="source_search",
                description=(
                    "Search the public web ONLY for a source to add: an "
                    "archive, museum, API or IIIF catalogue that could fill a "
                    "coverage gap. NEVER use it to find an image, and never use "
                    "a page it returns as image provenance. Images come from "
                    "catalog_search only. Retrieval uses TinySearch when configured "
                    "(Bing fallback); results are deduped by domain, classified "
                    "(archives/museum/library/aggregator), then triaged by the "
                    "decision model: only a confident negative is dropped, "
                    "uncertain leads stay marked. Verify the best ones with "
                    "probe_source, then request_source. Max 4 source searches."
                ),
                parameters=SourceSearchParams,
                executor=source_search_exec,
            ),
            Tool(
                name="probe_source",
                description=(
                    "Inspect a candidate source endpoint before request_source: "
                    "HTTP status, content type, JSON keys, IIIF manifest signal, "
                    "search form or first text. Uses the local Chrome cookies on "
                    "403. Never downloads or records an image. Use it to prove "
                    "that the source exposes a real API/IIIF/search endpoint."
                ),
                parameters=ProbeSourceParams,
                executor=probe_source_exec,
            ),
            Tool(
                name="web_research",
                description=(
                    "Research the historical CONTEXT of the sentence on the public "
                    "web: person, place, date, event, technology, factory history. "
                    "Returns text snippets/page extracts only. NEVER use it to find "
                    "an image or to request a source: use catalog_search for images "
                    "and source_search for sources. Retrieval uses TinySearch and "
                    "TinyFetch when configured (Bing/plain fetch fallback); the "
                    "decision model drops only confidently irrelevant pages and "
                    "keeps uncertain ones marked. Its pages are not image provenance."
                ),
                parameters=WebResearchParams,
                executor=web_research_exec,
            ),
            Tool(
                name="video_context",
                description=(
                    "Return the global video context (summary, outline, period, "
                    "places, entities) and a wider window of surrounding transcript "
                    "segments. Use it when the context already in the task is not "
                    "enough to understand the sentence."
                ),
                parameters=VideoContextParams,
                executor=video_context_exec,
            ),
            Tool(
                name="search_transcript",
                description=(
                    "Search the full transcript of the current video for a term, "
                    "person, place or event. Returns timecoded matches; use it to "
                    "find where a reference was introduced."
                ),
                parameters=SearchTranscriptParams,
                executor=search_transcript_exec,
            ),
            Tool(
                name="read_transcript",
                description=(
                    "Read the transcript of the current video between two timecodes "
                    "(seconds). Use it to read a precise passage around the sentence."
                ),
                parameters=ReadTranscriptParams,
                executor=read_transcript_exec,
            ),
            Tool(
                name="request_source",
                description=(
                    "Ask the agents to add one missing source; creates one mission "
                    "and one resolver dependency. One mission per source_id: check "
                    "catalog_inventory for existing/terminal requests first. A "
                    "terminal mission is not a retry, and specialisation is only "
                    "for a genuinely different profile."
                ),
                parameters=RequestSourceParams,
                executor=request_source_exec,
            ),
            Tool(
                name="preview_candidate",
                description=(
                    "Show the real image of a catalog_search candidate (dimensions, "
                    "bytes, visual preview) WITHOUT writing anything. Use it to rank "
                    "and visually inspect the best candidates before choosing. "
                    "Then call record_illustration only for the chosen image."
                ),
                parameters=PreviewCandidateParams,
                executor=preview_candidate_exec,
            ),
            Tool(
                name="record_illustration",
                description=(
                    "Record the exact image chosen for this sentence, with the "
                    "sentence, the source context and what the image shows. The "
                    "image MUST come from a catalog_search result (pass its "
                    "asset_id); never use an image found through source_search. "
                    "Refuses dead/non-image links, images that are too small, "
                    "images already used by another resolution, or a record while "
                    "an operator question is open. Stores a PROVISIONAL illustration; "
                    "the final match/partial verdict is set by record_result after "
                    "the operator validates."
                ),
                parameters=RecordIllustrationParams,
                executor=record_illustration_exec,
            ),
            Tool(
                name="record_result",
                description=(
                    "Store the final structured verdict. Use no_match/ambiguous to "
                    "abstain; use match/partial only after record_illustration and "
                    "a positive operator validation. Deletes the provisional "
                    "illustration when the verdict is no_match/ambiguous."
                ),
                parameters=RecordResultParams,
                executor=record_result_exec,
            ),
            Tool(
                name="ask_operator",
                description=(
                    "Ask the human operator a multiple-choice question (candidate "
                    "validation, ambiguity). The operator is not a routine validator: "
                    "asking for a human judgement on a candidate is fine, asking to "
                    "approve an execution step is not. Ends your turn until the answer."
                ),
                parameters=AskOperatorParams,
                executor=ask_exec,
            ),
        ]


def build_system_prompt(config: Config, task: str) -> str:
    """Assemble the resolver prompt with its method and source-discovery skills."""
    method = ""
    method_path = config.root / "harness" / "skills" / "resolution-method.md"
    if method_path.is_file():
        method = method_path.read_text(encoding="utf-8").strip()
    source_discovery = ""
    skill_path = config.root / "harness" / "skills" / "source-discovery.md"
    if skill_path.is_file():
        source_discovery = skill_path.read_text(encoding="utf-8").strip()
    system_prompt = load_prompt(
        config.root / "agents" / "resolver.md",
        fallback=_FALLBACK,
        name=config.identity.agent_name,
        task=task,
    )
    system_prompt = system_prompt.replace(
        "%%RESOLUTION_METHOD%%",
        method
        or "Comprends la phrase, choisis des documents d'époque, sélectionne "
        "tes sources, cherche par date et type de document, visionne avant "
        "de choisir, fais valider, puis diagnostique.",
    )
    system_prompt = system_prompt.replace(
        "%%SOURCE_DISCOVERY%%",
        source_discovery
        or "Cherche la source la plus spécifique (entreprise, ville, national) "
        "avant de demander un musée générique.",
    )
    return system_prompt


async def run_resolver_agent(
    config: Config,
    task: str,
    *,
    mailbox: Mailbox,
    journal: Journal | None = None,
    vault_get=None,
    task_id: int | None = None,
    max_turns: int | None = None,
) -> AgentOutcome:
    cache_base_dir(config)
    client = build_agent_client(
        config, session="resolver", vault_get=vault_get, model=config.resolver.model
    )
    watch_db = Database(config.db_file())
    try:
        progress = ProgressWatch(
            agent="resolver",
            db=watch_db,
            stall_after_s=config.agents.stall_after_s,
            stall_repeat=config.agents.stall_repeat,
        )
        provider = ResolverToolProvider(
            config,
            mailbox,
            task_id=task_id,
            journal=journal,
            vault_get=vault_get,
        )
        watched = watch_provider(provider, progress, "résolveur")
        system_prompt = build_system_prompt(config, task)
        agent = Agent(
            client=client,
            name="mnemosyne_resolver",
            system_prompt=system_prompt,
            tools=[watched],
            finish_tool=[SIMPLE_FINISH_TOOL, provider.wait_for_sources_tool()],
            max_turns=max_turns or config.resolver.max_turns,
        )
        out_dir = config.root / config.agents.output_dir
        ensure_dir(out_dir)
        async with agent.session(
            output_dir=str(out_dir),
            cache_on_interrupt=True,
            resume=True,
            clear_cache_on_success=False,
        ) as session:
            finish, history, _metadata = await session.run(task)
        persist_session(config, agent, "resolver")
    finally:
        watch_db.close()
        await client.close()
    usage = client.usage.summary()
    turns = int(usage.get("calls") or 0) or len(history)
    log.info("resolver usage (cache-aware): %s (tours=%d)", usage, turns)
    if journal:
        journal.append(f"resolver usage: {usage}", source="resolver")
    return AgentOutcome(finish=finish_text(finish), turns=turns)
