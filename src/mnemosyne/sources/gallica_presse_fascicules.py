"""Gallica (BnF) — Presse : fascicules et pages de journaux (niveau article/OCR).

Source sœur **presse** des connecteurs ``gallica`` (générique),
``gallica_agences_photos`` (photo) et ``gallica_estampes_affiches``
(estampe/affiche).

Le connecteur ``gallica`` générique interroge le SRU et ne remonte, pour la
presse, que les notices de TITRE / collection de périodiques : une requête de
contenu comme ``gallica all "Citroën liquidation"`` renvoie le run « L'Éveil
ouvrier » 1934-1939 (``ark:/12148/cb327716304/date``) sans exposer le
fascicule/page daté où « Citroën » apparaît. Le filtre ``dc.type "fascicule"``
ne donne lui aussi que le titre du journal, ni l'issue ni la page.

Cette spécialisation **descend au niveau du fascicule / de la page** pour
retrouver l'article daté et son extrait OCR, en deux temps sur des accès 100 %
programmatiques et officiels (aucun scraping HTML) :

1. **Découverte des runs** — un appel SRU (Dublin Core, API officielle) restreint
   la recherche de contenu à la presse (``dc.type all "fascicule"``) et renvoie
   les titres de périodiques qui contiennent les termes, avec leur ark de run.
2. **Descente page / OCR** — pour chaque run, le service *Recherche dans le
   document* de Gallica (``/services/Recherche``, plein texte OCR) renvoie les
   pages où les termes apparaissent : leur date, l'ARK de la vue
   (``ark:/12148/…/f<n>``) et l'extrait OCR (``legende``).

Chaque page est normalisée vers un ``Asset`` : ``page_url`` = vue Gallica,
dérivés IIIF image / vignette, ``iiif_id`` = ark de vue avec folio, extrait OCR
dans ``description`` et ``extra.ocr_extrait``. Si aucune page n'est trouvée pour
un run, une fiche **coarse** du run (niveau fascicule-collection) est renvoyée
afin que le résultat ne soit jamais vide face à un journal pertinent, marquée
``extra.niveau = "fascicule"`` (les pages portent ``extra.niveau = "page"``).

Accès : l'hôte ``gallica.bnf.fr`` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les autres sources
Gallica (voir leurs descripteurs et ``docs/SOURCES.md``). Le connecteur frappe
bien les API officielles ; il ne contourne volontairement rien (règle 403
respectée).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

#: Service « Recherche dans le document » de Gallica (plein texte OCR d'un run).
_SEARCH_IN_DOCUMENT_URL = "https://gallica.bnf.fr/services/Recherche"

#: Ark de base d'un document (sans suffixe ni folio).
_BASE_ARK_RE = re.compile(r"ark:/12148/[A-Za-z0-9._-]+")

#: Ark d'un run de périodique : ``ark:/12148/<id>`` éventuellement suivi de
#: ``/date`` (racine datée de la collection, cf. ``cb327716304/date``).
_RUN_ARK_RE = re.compile(r"ark:/12148/[A-Za-z0-9._-]+(?:/date)?")

#: Folio d'une vue dans une URL Gallica (``…/f5``).
_FOLIO_RE = re.compile(r"/f(\d+)")

#: Date éditoriale dans un libellé : « 21 décembre 1934 », « 1er janvier 1935 ».
_MONTHS = (
    "janvier",
    "février|fevrier",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août|aout",
    "septembre",
    "octobre",
    "novembre",
    "décembre|decembre",
)
_DATE_RE = re.compile(
    r"\b\d{1,2}(?:er)?\s+(?:" + "|".join(_MONTHS) + r")\s+\d{4}\b",
    re.IGNORECASE,
)

#: Valeur du facette ``dc.type`` de Gallica qui isole les périodiques.
#: Surchargeable via ``descriptor.extra["doc_type"]``.
_DEFAULT_DOC_TYPE = "fascicule"


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def _first(elem: ET.Element, name: str) -> str:
    texts = _texts(elem, name)
    return texts[0] if texts else ""


def _child(elem: ET.Element, name: str) -> ET.Element | None:
    for child in elem.iter():
        if _localname(child.tag) == name:
            return child
    return None


def _inner_text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return " ".join("".join(elem.itertext()).split())


def _clean_grid(text: str) -> str:
    """Collapse whitespace so a highlighted OCR snippet reads as one line."""
    return " ".join(text.split())


class GallicaPresseFasciculesConnector(Connector):
    """SRU press search that descends to the dated page and its OCR excerpt."""

    def _doc_type(self) -> str:
        return str(self.descriptor.extra.get("doc_type") or _DEFAULT_DOC_TYPE)

    def _max_runs(self) -> int:
        raw = self.descriptor.extra.get("max_runs", 5)
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return 5

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        if limit <= 0:
            return []
        runs = await self._discover_runs(query, limit)
        if not runs:
            return []

        cap = self._max_runs()
        if cap:
            runs = runs[:cap]

        assets: list[Asset] = []
        for run in runs:
            pages = await self._search_in_document(run, query, limit - len(assets))
            assets.extend(pages)
            if len(assets) >= limit:
                return assets[:limit]

        # Aucune page remontée : on renvoie la fiche coarse du run pour ne pas
        # perdre un périodique pertinent (le niveau page reste l'objectif).
        if not assets:
            for run in runs:
                assets.append(self._run_asset(run))
                if len(assets) >= limit:
                    break
        return assets[:limit]

    async def _discover_runs(self, query: str, limit: int) -> list[dict[str, str | None]]:
        doc_type = self._doc_type()
        # Restriction *au niveau requête* : sans elle, livres et fascicules
        # noient les périodiques qui contiennent réellement les termes.
        cql = f'(gallica all "{query}") and (dc.type all "{doc_type}")'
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
            accept="application/xml, text/xml;q=0.9, */*;q=0.5",
        )
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        runs: list[dict[str, str | None]] = []
        for record in root.iter():
            if _localname(record.tag) != "record":
                continue
            run = self._parse_run(record)
            if run:
                runs.append(run)
        return runs

    def _parse_run(self, record: ET.Element) -> dict[str, str | None] | None:
        run_ark = None
        for identifier in _texts(record, "identifier"):
            match = _RUN_ARK_RE.search(identifier)
            if match:
                run_ark = match.group(0)
                break
        if not run_ark:
            return None
        titles = _texts(record, "title")
        dates = _texts(record, "date")
        rights = _texts(record, "rights")
        return {
            "run_ark": run_ark,
            "title": titles[0] if titles else "",
            "date_text": dates[0] if dates else None,
            "rights": rights[0] if rights else None,
        }

    async def _search_in_document(
        self, run: dict[str, str | None], query: str, want: int
    ) -> list[Asset]:
        if want <= 0 or not run.get("run_ark"):
            return []
        params = {
            "query": query,
            "url": str(run["run_ark"]),
            "page": "1",
        }
        resp = await self.http.get(
            _SEARCH_IN_DOCUMENT_URL,
            params=params,
            accept="application/xml, text/xml;q=0.9, */*;q=0.5",
        )
        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError:
            return []

        pages: list[Asset] = []
        for resultat in root.iter():
            if _localname(resultat.tag) != "resultat":
                continue
            asset = self._parse_page(resultat, run)
            if asset:
                pages.append(asset)
            if len(pages) >= want:
                break
        return pages

    def _parse_page(
        self, resultat: ET.Element, run: dict[str, str | None]
    ) -> Asset | None:
        lien = _first(resultat, "lien")
        titre = _first(resultat, "titre")
        intitule = _first(resultat, "intitule")
        num = _first(resultat, "num")
        snippet = _clean_grid(_inner_text(_child(resultat, "legende")))
        if not lien and not snippet:
            return None

        base_ark = None
        folio = None
        if lien:
            ark_match = _BASE_ARK_RE.search(lien)
            if ark_match:
                base_ark = ark_match.group(0)
                if base_ark.endswith(".item"):
                    base_ark = base_ark[: -len(".item")]
            folio_match = _FOLIO_RE.search(lien)
            if folio_match:
                folio = folio_match.group(1)

        if base_ark and folio:
            view_ark = f"{base_ark}/f{folio}"
            source_asset_id = f"{base_ark.rsplit('/', 1)[-1]}_f{folio}"
        elif base_ark:
            view_ark = base_ark
            source_asset_id = base_ark.rsplit("/", 1)[-1]
        else:
            run_id = (run.get("run_ark") or "gallica").rsplit("/", 1)[-1]
            view_ark = None
            source_asset_id = f"{run_id}_p{num or 'x'}"

        if lien and lien.startswith("http"):
            page_url = lien
        elif lien:
            page_url = f"https://gallica.bnf.fr/{lien.lstrip('/')}"
        else:
            page_url = None

        image_url = thumbnail_url = None
        if view_ark:
            base = f"https://gallica.bnf.fr/iiif/{view_ark}"
            image_url = f"{base}/full/full/0/native.jpg"
            thumbnail_url = f"{base}/full/384,/0/native.jpg"

        run_title = str(run.get("title") or "")
        title = run_title
        if titre and run_title and titre.lower() not in run_title.lower():
            title = f"{run_title} — {titre}"
        elif not title:
            title = titre

        date_text = _DATE_RE.search(" ".join(filter(None, (titre, intitule, snippet))))
        date_label = date_text.group(0) if date_text else run.get("date_text")
        year = parse_year(date_label) or parse_year(str(run.get("date_text") or ""))

        extra: dict[str, object] = {
            "source": "gallica-sru-presse",
            "niveau": "page",
            "journal": run_title or None,
            "fascicule_ark": run.get("run_ark"),
            "ocr_extrait": snippet or None,
        }
        if num:
            extra["page"] = num

        return Asset.build(
            self.id,
            source_asset_id,
            title=title,
            description=snippet,
            date_text=date_label,
            year=year,
            rights=run.get("rights") or self.descriptor.rights,
            license=self.descriptor.license,
            page_url=page_url,
            image_url=image_url,
            thumbnail_url=thumbnail_url,
            iiif_id=view_ark,
            tags=["presse:fascicule"],
            extra=extra,
        )

    def _run_asset(self, run: dict[str, str | None]) -> Asset:
        run_ark = str(run.get("run_ark") or "")
        clean_ark = run_ark[: -len("/date")] if run_ark.endswith("/date") else run_ark
        source_asset_id = clean_ark.rsplit("/", 1)[-1] or "run"
        base = f"https://gallica.bnf.fr/iiif/{clean_ark}" if clean_ark else None
        page_url = (
            f"https://gallica.bnf.fr/{run_ark.lstrip('/')}" if run_ark else None
        )
        return Asset.build(
            self.id,
            source_asset_id,
            title=str(run.get("title") or ""),
            date_text=run.get("date_text"),
            year=parse_year(str(run.get("date_text") or "")),
            rights=run.get("rights") or self.descriptor.rights,
            license=self.descriptor.license,
            page_url=page_url,
            image_url=f"{base}/f1/full/full/0/native.jpg" if base else None,
            thumbnail_url=f"{base}/f1/full/384,/0/native.jpg" if base else None,
            iiif_id=clean_ark or None,
            tags=["presse:fascicule"],
            extra={
                "source": "gallica-sru-presse",
                "niveau": "fascicule",
                "fascicule_ark": run.get("run_ark"),
            },
        )
