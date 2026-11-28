"""Gallica (BnF) — presse au niveau fascicule/article (plein texte + IIIF par page).

Source sœur « presse » du connecteur `gallica` générique. Même API 100 %
officielle et programmatique (aucune lecture de pages HTML), mais spécialisée au
niveau du fascicule puis de la page :

1. **Découverte du périodique** — SRU (`https://gallica.bnf.fr/SRU`, Dublin Core)
   restreint au type documentaire « fascicule » (`dc.type all "fascicule"`, sur la
   période demandée via `dc.date`). Gallica aplatit ces notices en « publication en
   série imprimée » : on récupère l'ARK du périodique (`…/ark:/12148/cb…/date`).
2. **Énumération des numéros** — service officiel des numéros d'un périodique
   (`https://gallica.bnf.fr/services/Issues?ark=<ark>/date&date=<année>`) : il
   renvoie en XML l'ARK de chaque fascicule (`ark:/12148/bpt6k…`) avec sa date.
3. **Localisation de l'article** — pour chaque fascicule, on lit l'OCR page à page
   (`…/<ark>/fN.texteBrut`) afin de trouver la page qui parle du sujet, bornée par
   le manifeste IIIF (`…/<ark>/manifest.json`, nombre de vues).
4. **Image de la page** — on renvoie l'image IIIF de la page retenue
   (`…/iiif/<ark>/fN/full/full/0/native.jpg`) avec le titre du périodique et la date.

Tout est programmatique (SRU + services Gallica + IIIF) : **aucun scraping HTML**.

Accès : l'hôte `gallica.bnf.fr` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les sources `gallica`,
`gallica_agences_photos` et `gallica_estampes_affiches` (voir docs/SOURCES.md).
Le connecteur frappe bien l'API officielle ; aucun contournement d'anti-bot.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset

#: ARK d'un périodique (`cb` + chiffres/lettres), racine du calendrier des numéros.
_PERIODICAL_RE = re.compile(r"ark:/12148/(cb[0-9a-z]+)")
#: Année 1500-2099 (sert à séparer la période du sujet dans la requête libre).
_YEAR_RE = re.compile(r"\b(1[5-9]\d{2}|20\d{2})\b")

#: Base des services officiels (distincte de l'URL SRU du descripteur).
_ISSUES_URL = "https://gallica.bnf.fr/services/Issues"
_IIIF_ROOT = "https://gallica.bnf.fr/iiif"

#: Type documentaire Gallica isolant les fascicules de presse (surchargeable).
_DOC_TYPE = "fascicule"

#: Bornes de coût : on n'explore jamais l'arbre entier d'un périodique.
_MAX_PERIODICALS = 6
_MAX_ISSUES = 8
_MAX_PAGES = 24
_MAX_RECORDS = 30

#: Mots-outils ignorés lors de l'extraction des mots-clés de recherche.
_STOPWORDS = frozenset(
    {
        "les", "des", "une", "aux", "and", "the", "pour", "avec", "dans", "sur",
        "par", "que", "qui", "son", "sa", "ses", "est", "et", "de", "du", "la",
        "le", "un", "en", "au", "ce", "cette", "lui", "ont", "été", "plus",
    }
)


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def _iso_date(raw: str) -> str:
    """`19350310` → `1935-03-10` ; `1935` → `1935` ; sinon tel quel."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) >= 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    if len(digits) == 4:
        return digits
    return (raw or "").strip()


def _snippet(text: str, keywords: list[str], width: int = 160) -> str:
    """Extrait OCR court autour du premier mot-clé trouvé."""
    flat = re.sub(r"\s+", " ", text or "").strip()
    lowered = flat.lower()
    index = -1
    for keyword in keywords:
        pos = lowered.find(keyword)
        if pos != -1:
            index = pos
            break
    if index == -1:
        return flat[:width]
    start = max(0, index - 70)
    return flat[start : start + width].strip()


class GallicaPresseArticlesConnector(Connector):
    """SRU → numéros (services Gallica) → OCR page (texteBrut) → image IIIF."""

    async def search(self, query: str, limit: int = 20, **filters: Any) -> list[Asset]:
        limit = max(1, min(int(limit), 50))
        year = self._requested_year(query, filters)
        topic = self._topic(query)
        keywords = self._keywords(topic)

        periodicals = await self._candidate_periodicals(topic, year, filters)
        assets: list[Asset] = []
        for periodical_ark, title in periodicals[:_MAX_PERIODICALS]:
            issues = await self._list_issues(periodical_ark, year)
            for issue in issues[:_MAX_ISSUES]:
                asset = await self._locate_article(issue, title, keywords)
                if asset is not None:
                    assets.append(asset)
                    if len(assets) >= limit:
                        return assets
        return assets

    # -- interprétation de la requête -------------------------------------

    def _requested_year(self, query: str, filters: dict[str, Any]) -> int | None:
        for candidate in (filters.get("year"), self.descriptor.extra.get("year")):
            if candidate:
                try:
                    return int(candidate)
                except (TypeError, ValueError):
                    continue
        match = _YEAR_RE.search(query)
        return int(match.group(1)) if match else None

    @staticmethod
    def _topic(query: str) -> str:
        topic = _YEAR_RE.sub(" ", query).strip().strip('"').strip()
        return topic or query.strip()

    @staticmethod
    def _keywords(topic: str) -> list[str]:
        words: list[str] = []
        for token in re.split(r"[^0-9A-Za-zÀ-ÿ]+", topic.lower()):
            if len(token) >= 3 and token not in _STOPWORDS:
                words.append(token)
        return words

    # -- 1. découverte du périodique (SRU) --------------------------------

    async def _candidate_periodicals(
        self, topic: str, year: int | None, filters: dict[str, Any]
    ) -> list[tuple[str, str]]:
        explicit = filters.get("arks") or filters.get("ark")
        if not explicit:
            explicit = self.descriptor.extra.get("periodicals")
        if explicit:
            if isinstance(explicit, str):
                explicit = [explicit]
            title = str(filters.get("periodical_title") or "")
            return [(str(ark), title) for ark in explicit]

        doc_type = str(self.descriptor.extra.get("doc_type") or _DOC_TYPE)
        cql = f'(gallica all "{topic}") and (dc.type all "{doc_type}")'
        if year is not None:
            cql += f' and (dc.date all "{year}")'
        params = {
            "operation": "searchRetrieve",
            "version": "1.2",
            "query": cql,
            "maximumRecords": str(_MAX_RECORDS),
            "startRecord": "1",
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

        periodicals: list[tuple[str, str]] = []
        seen: set[str] = set()
        for record in root.iter():
            if _localname(record.tag) != "record":
                continue
            ark = self._periodical_ark(record)
            if not ark or ark in seen:
                continue
            seen.add(ark)
            titles = _texts(record, "title")
            periodicals.append((ark, titles[0] if titles else ""))
        return periodicals

    @staticmethod
    def _periodical_ark(record: ET.Element) -> str | None:
        for ident in _texts(record, "identifier"):
            match = _PERIODICAL_RE.search(ident)
            if match:
                return f"ark:/12148/{match.group(1)}"
        return None

    # -- 2. énumération des numéros (service officiel) --------------------

    async def _list_issues(
        self, periodical_ark: str, year: int | None
    ) -> list[dict[str, str]]:
        params = {"ark": f"{periodical_ark}/date"}
        if year is not None:
            params["date"] = str(year)
        try:
            resp = await self.http.get(
                _ISSUES_URL,
                params=params,
                accept="application/xml, text/xml;q=0.9, */*;q=0.5",
            )
            root = ET.fromstring(resp.text)
        except Exception:  # XML invalide ou service indisponible pour ce périodique
            return []

        issues: list[dict[str, str]] = []
        for issue in root.iter():
            if _localname(issue.tag) != "issue":
                continue
            arks = _texts(issue, "ark")
            if not arks:
                continue
            dates = _texts(issue, "date")
            issues.append({"ark": arks[0], "date": dates[0] if dates else ""})
        return issues

    # -- 3. localisation de l'article (OCR page à page) -------------------

    async def _locate_article(
        self, issue: dict[str, str], periodical_title: str, keywords: list[str]
    ) -> Asset | None:
        issue_ark = issue.get("ark", "")
        if not issue_ark:
            return None
        pages = await self._page_count(issue_ark)
        for page in range(1, min(pages, _MAX_PAGES) + 1):
            text = await self._page_text(issue_ark, page)
            if text and self._matches(text, keywords):
                return self._build_asset(issue, page, text, periodical_title, keywords)
        return None

    async def _page_count(self, issue_ark: str) -> int:
        url = f"{_IIIF_ROOT}/{issue_ark}/manifest.json"
        try:
            manifest = await self.http.get_json(url)
        except Exception:
            return 0
        if not isinstance(manifest, dict):
            return 0
        total = 0
        for sequence in manifest.get("sequences", []) or []:
            total += len(sequence.get("canvases", []) or [])
        return total

    async def _page_text(self, issue_ark: str, page: int) -> str:
        url = f"https://gallica.bnf.fr/{issue_ark}/f{page}.texteBrut"
        try:
            resp = await self.http.get(url, accept="text/plain, */*;q=0.5")
        except Exception:  # vue hors document ou service indisponible
            return ""
        return resp.text or ""

    @staticmethod
    def _matches(text: str, keywords: list[str]) -> bool:
        if not keywords:
            return bool(text.strip())
        haystack = text.lower()
        return any(keyword in haystack for keyword in keywords)

    # -- 4. normalisation vers `Asset` ------------------------------------

    def _build_asset(
        self,
        issue: dict[str, str],
        page: int,
        text: str,
        periodical_title: str,
        keywords: list[str],
    ) -> Asset:
        issue_ark = issue["ark"]
        bare = issue_ark.split("/")[-1]
        date_iso = _iso_date(issue.get("date", ""))
        year = int(date_iso[:4]) if date_iso[:4].isdigit() else None
        snippet = _snippet(text, keywords)
        base = f"{_IIIF_ROOT}/{issue_ark}/f{page}"
        return Asset.build(
            self.id,
            f"{bare}/f{page}",
            title=periodical_title or "Presse Gallica",
            description=snippet,
            date_text=date_iso or None,
            year=year,
            rights=self.descriptor.rights,
            license=self.descriptor.license,
            page_url=f"https://gallica.bnf.fr/{issue_ark}/f{page}.item",
            image_url=f"{base}/full/full/0/native.jpg",
            thumbnail_url=f"{base}/full/384,/0/native.jpg",
            iiif_id=issue_ark,
            tags=["presse"] + ([f"annee:{year}"] if year else []),
            extra={
                "source": "gallica-presse-sru",
                "periodical": periodical_title,
                "issue_ark": issue_ark,
                "page": page,
                "snippet": snippet,
            },
        )
