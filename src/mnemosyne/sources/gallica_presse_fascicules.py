"""Gallica (BnF) — presse au niveau **fascicule/page** (plein texte).

Source sœur PLEIN TEXTE du connecteur `gallica` générique. Le connecteur
`gallica` (SRU Dublin Core) ne renvoie que le TITRE du périodique : il ne
descend ni au fascicule daté ni à l'article. Pour produire une vraie coupure de
presse d'époque au niveau page (ex. présentation de la DS 19 au 42e Salon de
l'automobile, Grand Palais, 6 oct. 1955 ; présentation de la 2 CV au Salon
d'oct. 1948) il faut une pièce datée + la PAGE qui porte les termes.

Cette source spécialise la MÊME API officielle Gallica/BnF, gratuite et 100 %
programmatique (aucun scraping, aucun contournement de 403) en quatre étapes :

1. requête SRU PLEIN TEXTE, ex. `(gallica all "DS 19") and (dc.date all "1955")`
   (prouvée via probe_source : HTTP 200, 2 460 résultats) ;
2. navigation vers le fascicule daté (`/ark:/12148/<ark>/date`) ;
3. localisation de la PAGE contenant les termes via le service officiel
   ContentSearch de Gallica (`/services/ContentSearch?ark=<ark>&query=<mots>`,
   qui expose l'OCR/ALTO et un extrait) ;
4. exposition de l'image de page via IIIF
   (`.../f<n>/full/full/0/native.jpg`).

Le connecteur normalise chaque page trouvée vers un `Asset` : une ligne = une
PAGE. `page_url` pointe la visionneuse Gallica de la page, `image_url` /
`thumbnail_url` sont les dérivés IIIF de la page, `iiif_id` est l'ark du
fascicule, et `extra` porte le fascicule, sa date, l'URL de navigation datée et
l'extrait de texte. On passe donc du niveau périodique au niveau page/article.

Source distincte du connecteur `gallica` générique (qui renvoie le périodique)
et de `gallica_agences_photos` (fonds Rol/Meurisse s'arrêtant vers 1940, donc
sans la 2 CV 1948 ni la DS 1955).

Accès : l'hôte `gallica.bnf.fr` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les sources `gallica`
et `gallica_agences_photos` (voir leurs descripteurs et docs/SOURCES.md). Le
connecteur frappe bien l'API officielle ; l'échec de la requête SRU primaire
n'est pas masqué afin que le heartbeat dégrade la source en conséquence.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")

#: En-tête Accept orienté XML (le service SRU et ContentSearch répondent en XML).
_ACCEPT_XML = "application/xml, text/xml;q=0.9, */*;q=0.5"

#: Service officiel de localisation de page (ContentSearch) — surchargeable via
#: `descriptor.extra["content_search_url"]`.
_CONTENT_SEARCH_URL = "https://gallica.bnf.fr/services/ContentSearch"

#: Base IIIF des images de page — surchargeable via `descriptor.extra["iiif_base"]`.
_IIIF_BASE = "https://gallica.bnf.fr/iiif"

#: Base de la visionneuse Gallica — surchargeable via `descriptor.extra["viewer_base"]`.
_VIEWER_BASE = "https://gallica.bnf.fr/ark:/12148"


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


class GallicaPresseFasciculesConnector(Connector):
    """SRU full-text search → ContentSearch page location → IIIF page image."""

    @property
    def content_search_url(self) -> str:
        return str(
            self.descriptor.extra.get("content_search_url") or _CONTENT_SEARCH_URL
        )

    @property
    def iiif_base(self) -> str:
        return str(self.descriptor.extra.get("iiif_base") or _IIIF_BASE).rstrip("/")

    @property
    def viewer_base(self) -> str:
        return str(self.descriptor.extra.get("viewer_base") or _VIEWER_BASE).rstrip("/")

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        if not query or not query.strip():
            return []
        year = filters.get("year") or filters.get("date")
        cql = self._build_cql(query, year)

        # Étape 1+2 : SRU plein texte → fascicules datés. On laisse remonter les
        # erreurs HTTP (ex. 403 WAF) pour que le heartbeat dégrade la source.
        records = await self._sru_records(cql, limit=max(limit, 1))

        # Étape 3+4 : pour chaque fascicule, localiser les pages puis exposer
        # l'image de page via IIIF. Un échec secondaire n'annule pas le reste.
        assets: list[Asset] = []
        for short, meta in records:
            if len(assets) >= limit:
                break
            for page, snippet in await self._locate_pages(short, query):
                if len(assets) >= limit:
                    break
                assets.append(self._build_asset(short, meta, page, snippet))
        return assets

    def _build_cql(self, query: str, year: object) -> str:
        term = " ".join(str(query).replace('"', " ").split())
        cql = f'(gallica all "{term}")'
        if year is not None:
            digits = "".join(ch for ch in str(year) if ch.isdigit())
            if len(digits) >= 4:
                cql += f' and (dc.date all "{digits[:4]}")'
        return cql

    async def _sru_records(self, cql: str, limit: int) -> list[tuple[str, dict]]:
        params = {
            "operation": "searchRetrieve",
            "version": "1.2",
            "query": cql,
            "maximumRecords": str(min(max(limit, 1), 50)),
            "startRecord": "1",
        }
        resp = await self.http.get(
            self.descriptor.base_url,
            params=params,
            accept=_ACCEPT_XML,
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
        if not identifiers:
            return None
        ark_match = _ARK_RE.search(identifiers[0])
        if not ark_match:
            return None
        ark = ark_match.group(1)
        short = ark.rsplit("/", 1)[-1]

        titles = _texts(record, "title")
        dates = _texts(record, "date")
        creators = _texts(record, "creator")
        descriptions = _texts(record, "description")
        rights = _texts(record, "rights")

        meta = {
            "ark": ark,
            "short": short,
            "title": titles[0] if titles else "",
            "date": dates[0] if dates else "",
            "creator": creators[0] if creators else None,
            "description": descriptions[0] if descriptions else "",
            "rights": rights[0] if rights else None,
        }
        return short, meta

    async def _locate_pages(self, short: str, query: str) -> list[tuple[int, str]]:
        try:
            resp = await self.http.get(
                self.content_search_url,
                params={"ark": short, "query": query},
                accept=_ACCEPT_XML,
            )
        except httpx.HTTPError:
            # Échec secondaire (réseau / 403 / 5xx) : on saute ce fascicule sans
            # annuler les autres pages déjà localisées.
            return []
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        pages: dict[int, str] = {}
        for el in root.iter():
            if _localname(el.tag) != "page":
                continue
            number = self._page_number(el)
            if number is None:
                continue
            pages.setdefault(number, self._highlight(el))
        return sorted(pages.items())

    @staticmethod
    def _page_number(el: ET.Element) -> int | None:
        for attr in ("number", "page", "n", "num"):
            value = el.get(attr)
            if value and value.strip().isdigit():
                return int(value.strip())
        for child in el.iter():
            if _localname(child.tag) in ("number", "num", "n") and child.text:
                text = child.text.strip()
                if text.isdigit():
                    return int(text)
        return None

    @staticmethod
    def _highlight(el: ET.Element) -> str:
        for child in el.iter():
            if (
                _localname(child.tag) in ("highlight", "text", "extrait", "snippet")
                and child.text
                and child.text.strip()
            ):
                return " ".join(child.text.split())[:280]
        return ""

    def _build_asset(
        self, short: str, meta: dict, page: int, snippet: str
    ) -> Asset:
        title = meta.get("title") or ""
        date = meta.get("date") or ""
        display_title = (
            f"{title} — {date} (p. {page})" if date else f"{title} (p. {page})"
        )
        viewer = self.viewer_base
        iiif = self.iiif_base

        extra: dict[str, object] = {
            "source": "gallica-sru-contentsearch",
            "fascicule": short,
            "fascicule_url": f"{viewer}/{short}/date",
            "fascicule_date": date,
            "page": page,
        }
        digits = "".join(ch for ch in date if ch.isdigit())
        if len(digits) >= 8:
            extra["fascicule_date_url"] = f"{viewer}/{short}/date{digits[:8]}"
        if snippet:
            extra["snippet"] = snippet

        return Asset.build(
            self.id,
            f"{short}_f{page}",
            title=display_title,
            description=snippet or meta.get("description") or "",
            creator=meta.get("creator"),
            date_text=date or None,
            year=parse_year(date or None),
            rights=meta.get("rights") or self.descriptor.rights,
            license=self.descriptor.license,
            page_url=f"{viewer}/{short}/f{page}.item",
            image_url=f"{iiif}/ark:/12148/{short}/f{page}/full/full/0/native.jpg",
            thumbnail_url=f"{iiif}/ark:/12148/{short}/f{page}/full/384,/0/native.jpg",
            iiif_id=meta.get("ark") or f"ark:/12148/{short}",
            tags=[f"fascicule:{short}"],
            extra=extra,
        )
