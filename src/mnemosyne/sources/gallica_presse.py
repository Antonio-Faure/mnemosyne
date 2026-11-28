"""Gallica (BnF) — Presse au niveau fascicule/article (coupures de presse).

Source sœur **presse-only** du connecteur `gallica` générique. Même API
officielle (SRU Dublin Core + images exposées via IIIF, aucun scraping HTML),
mais la requête SRU est restreinte au type documentaire « fascicule » afin de
descendre au niveau du fascicule **daté** (et non de la seule notice de titre de
périodique), puis le connecteur résout la page de l'article par la recherche
plein-texte dans le fascicule (service OCR `ContentSearch`) avant d'exposer
l'image IIIF de cette page.

Pourquoi une source dédiée : le connecteur `gallica` générique interroge
`gallica all "<q>"` et renvoie d'abord des notices de **titre** de périodique
(datées d'une plage, p. ex. « 1891-1979 »), sur lesquelles on ne peut pas viser
la page d'un jour précis. Pour une coupure de presse datée (p. ex. l'assignation
puis la liquidation judiciaire de Citroën au Tribunal de commerce, fin 1934), il
faut : (1) restreindre au type « fascicule » ; (2) écarter les notices de titre
datées d'une plage pour ne garder que les fascicules à date unique ; (3) repérer
la page qui parle du sujet via l'OCR du fascicule ; (4) en donner l'image IIIF.
En cas d'échec de l'OCR (service indisponible / réponse inattendue), on retombe
sur le fascicule daté lui-même (page 1) plutôt que d'échouer : jamais de donnée
fausse, au pire une page moins précise.

Cible éditoriale : coupures de presse françaises des années 1930 (montée puis
chute de Citroën, quai de Javel, 1931-1934). Périmètre distinct de `gallica`
(générique, notice de titre) et de `gallica_agences_photos` (photographie).

Accès : l'hôte `gallica.bnf.fr` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les sources `gallica`,
`gallica_agences_photos` et `gallica_estampes_affiches` (voir leurs descripteurs
et docs/SOURCES.md). Le connecteur frappe bien l'API officielle ; il ne
contourne volontairement rien (règle 403 respectée).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")

#: Plage de deux années (« 1891-1979 ») : signature d'une notice de TITRE de
#: périodique, pas d'un fascicule daté d'un seul jour. Le format d'une date de
#: fascicule (« 1934-11-21 ») n'est pas capturé (pas deux années de 4 chiffres).
_DATE_RANGE_RE = re.compile(r"(1[6-9]\d{2}|20\d{2})\s*[-–—/]\s*(1[6-9]\d{2}|20\d{2})")
_INT_RE = re.compile(r"\d+")
_YEAR_RE = re.compile(r"\d{4}")

#: Valeur du facette `dc.type` de Gallica qui isole les fascicules de périodique.
#: Surchargeable via `descriptor.extra["doc_types"]` (liste ou chaîne).
_DEFAULT_DOC_TYPES = ("fascicule",)

#: Service officiel de recherche plein-texte dans un document (OCR de la page).
#: Surchargeable via `descriptor.extra["content_search_url"]`.
_DEFAULT_CONTENT_SEARCH_URL = "https://gallica.bnf.fr/services/ContentSearch"

#: Nombre maximal de pages retenues par fascicule (borne le coût réseau).
_MAX_PAGES_PER_ISSUE = 5


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def _first_int(values: list[str]) -> int | None:
    for value in values:
        match = _INT_RE.search(value)
        if match:
            return int(match.group(0))
    return None


def _coerce_year(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = _YEAR_RE.search(str(value))
    return int(match.group(0)) if match else None


class GallicaPresseConnector(Connector):
    """SRU fascicule search → OCR page resolution in the issue → IIIF image."""

    def _doc_types(self) -> list[str]:
        raw = self.descriptor.extra.get("doc_types")
        if isinstance(raw, str):
            raw = [raw]
        if not raw:
            raw = list(_DEFAULT_DOC_TYPES)
        types = [str(t).strip() for t in raw if str(t).strip()]
        return types or list(_DEFAULT_DOC_TYPES)

    def _content_search_url(self) -> str:
        url = self.descriptor.extra.get("content_search_url")
        return str(url).strip() if url else _DEFAULT_CONTENT_SEARCH_URL

    async def search(self, query: str, limit: int = 20, **filters: Any) -> list[Asset]:
        target_year = _coerce_year(
            filters.get("year") or self.descriptor.extra.get("year")
        )
        doc_types = self._doc_types()
        # Restriction *au niveau requête* : sinon les notices de titre de
        # périodique dominent et on ne peut pas viser le fascicule d'un jour.
        type_clause = " or ".join(f'(dc.type all "{t}")' for t in doc_types)
        cql = f'(gallica all "{query}") and ({type_clause})'
        if target_year is not None:
            cql += f' and (dc.date all "{target_year}")'
        params = {
            "operation": "searchRetrieve",
            "version": "1.2",
            "query": cql,
            "maximumRecords": str(min(limit, 50)),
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

        assets: list[Asset] = []
        for record in root.iter():
            if _localname(record.tag) != "record":
                continue
            issue = self._parse_issue(record, target_year)
            if issue is None:
                continue
            pages = await self._resolve_pages(issue["ark"], query)
            if not pages:
                pages = [{"page": 1, "snippet": ""}]
            for page in pages:
                assets.append(self._build_asset(issue, page["page"], page["snippet"]))
                if len(assets) >= limit:
                    break
            if len(assets) >= limit:
                break
        return assets[:limit]

    def _parse_issue(
        self, record: ET.Element, target_year: int | None
    ) -> dict[str, Any] | None:
        """A dated fascicule from one SRU record, or None for a title notice."""
        identifiers = [i for i in _texts(record, "identifier") if _ARK_RE.search(i)]
        if not identifiers:
            return None
        ark_match = _ARK_RE.search(identifiers[0])
        if not ark_match:
            return None
        ark = ark_match.group(1)
        # Les notices de titre de périodique portent un ark `cb…` (catalogue) ;
        # les fascicules numérisés portent `bpt6k…` / `btv1b…`. On ne garde que
        # ces derniers pour ne pas confondre le titre avec un fascicule.
        if ark.split("/")[-1].startswith("cb"):
            return None

        dates = _texts(record, "date")
        date_text = dates[0] if dates else None
        if date_text and _DATE_RANGE_RE.search(date_text):
            return None  # plage d'années = notice de titre, pas un fascicule daté
        year = parse_year(date_text)
        if year is None:
            return None  # fascicule non daté : impossible de viser le jour
        if target_year is not None and year != target_year:
            return None

        titles = _texts(record, "title")
        creators = _texts(record, "creator")
        rights = _texts(record, "rights")
        descriptions = _texts(record, "description")
        return {
            "ark": ark,
            "date_text": date_text,
            "year": year,
            "title": titles[0] if titles else "",
            "creator": creators[0] if creators else None,
            "rights": rights[0] if rights else None,
            "description": descriptions[0] if descriptions else "",
        }

    async def _resolve_pages(
        self, issue_ark: str, query: str
    ) -> list[dict[str, Any]]:
        """Pages of the issue whose OCR text matches `query` (best-effort)."""
        try:
            resp = await self.http.get(
                self._content_search_url(),
                params={"ark": issue_ark, "query": query},
                accept="application/xml, text/xml;q=0.9, */*;q=0.5",
            )
        except httpx.HTTPError:
            return []
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        pages: list[dict[str, Any]] = []
        for elem in root.iter():
            if _localname(elem.tag) != "page":
                continue
            number = _first_int(_texts(elem, "num") + _texts(elem, "f"))
            if number is None:
                continue
            snippet = " ".join(
                _texts(elem, "content") + _texts(elem, "highlight")
            ).strip()
            pages.append({"page": number, "snippet": snippet})
            if len(pages) >= _MAX_PAGES_PER_ISSUE:
                break
        return pages

    def _build_asset(
        self, issue: dict[str, Any], page: object, snippet: str
    ) -> Asset:
        ark = str(issue["ark"])
        issue_id = ark.split("/")[-1]
        base = f"https://gallica.bnf.fr/iiif/{ark}/f{page}"
        extra: dict[str, Any] = {
            "source": "gallica-sru",
            "issue_ark": ark,
            "issue_page": page,
            "fascicule": True,
        }
        if issue["date_text"]:
            extra["issue_date"] = issue["date_text"]
        return Asset.build(
            self.id,
            f"{issue_id}/f{page}",
            title=str(issue["title"] or ""),
            description=snippet or str(issue["description"] or ""),
            creator=issue["creator"],
            date_text=issue["date_text"],
            year=issue["year"],
            rights=issue["rights"] or self.descriptor.rights,
            license=self.descriptor.license,
            page_url=f"https://gallica.bnf.fr/{ark}/f{page}",
            image_url=f"{base}/full/full/0/native.jpg",
            thumbnail_url=f"{base}/full/384,/0/native.jpg",
            iiif_id=f"{ark}/f{page}",
            tags=["presse", f"fascicule:{issue_id}"],
            extra=extra,
        )
