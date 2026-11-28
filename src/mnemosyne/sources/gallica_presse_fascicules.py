"""Gallica (BnF) — Presse : numéros (fascicules/pages).

Source sœur **numéro/page-level** du connecteur `gallica` générique. Même API
officielle (SRU Dublin Core + images exposées via IIIF, aucun scraping HTML),
mais la requête SRU est restreinte au type documentaire « fascicule » **et**
demande à Gallica de *décollapser* les résultats : par défaut Gallica replie les
numéros sous la notice de périodique (le `<numberOfRecordsDecollapser>` compte
les fascicules cachés sous les titres). Le connecteur générique — et ses variantes
`gallica_agences_photos` / `gallica_estampes_affiches` — ne remonte donc, en
requête presse, que la notice de titre ; ici on force `collapsing=false` pour
obtenir un enregistrement par fascicule (ark `bpt6k…`), exposé en IIIF.

Cible éditoriale : pages/coupures de presse de 1934-1935 autour de la reprise de
Citroën par Michelin et de l'assignation au tribunal de commerce de Paris
(Le Figaro, Le Petit Parisien, L'Excelsior, …), c'est-à-dire les numéros des
quotidiens numérisés par la BnF sur Gallica.

Accès : l'hôte `gallica.bnf.fr` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les sources `gallica`,
`gallica_agences_photos` et `gallica_estampes_affiches` (voir leurs descripteurs
et docs/SOURCES.md). Le connecteur frappe bien l'API officielle ; il ne
contourne volontairement rien (règle 403 respectée) et sera réévalué depuis une
IP de production.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")

#: Type documentaire `dc.type` de Gallica qui isole les numéros de presse
#: (fascicules). Surchargeable via `descriptor.extra["doc_type"]`.
_DEFAULT_DOC_TYPE = "fascicule"

#: Paramètre SRU qui décollapse les résultats. `false` = un enregistrement par
#: numéro au lieu de la notice de périodique repliée. Surchargeable via
#: `descriptor.extra["collapsing"]`.
_DEFAULT_COLLAPSING = "false"

#: Champs Dublin Core où l'on cherche l'ark du périodique (notice `cb…`).
_PERIODICAL_FIELDS = ("source", "relation", "isPartOf")


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def _is_document_ark(ark: str) -> bool:
    """True pour un ark de document (numéro ``bpt6k…``), False pour une notice.

    Les notices de périodiques utilisent un ark ``cb…`` (catalogue) qui ne
    porte pas d'image IIIF : les exclure évite d'émettre un ``Asset`` cassé si
    le décollapse n'a pas eu l'effet attendu.
    """
    ident = ark.rsplit("/", 1)[-1]
    return not ident.lower().startswith("cb")


class GallicaPresseFasciculesConnector(Connector):
    """SRU search restricted to press issues (fascicules), images via IIIF."""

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

    @staticmethod
    def _date_clause(filters: dict) -> str:
        """Optional ``dc.date`` narrowing (a year or a full date) from filters."""
        value = filters.get("year") or filters.get("date")
        if value is None:
            return ""
        term = str(value).strip().replace('"', "")
        return f' and (dc.date all "{term}")' if term else ""

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        doc_type = self._doc_type()
        # Restriction *au niveau requête* au type « fascicule » : sans elle la
        # notice de périodique domine et enfouit les numéros (cf. `gallica`).
        cql = (
            f'(gallica all "{query}") and (dc.type all "{doc_type}")'
            f"{self._date_clause(filters)}"
        )
        params = {
            "operation": "searchRetrieve",
            "version": "1.2",
            "query": cql,
            "maximumRecords": str(min(limit, 50)),
            "startRecord": "1",
            # Décollapse : un enregistrement par numéro au lieu de la notice.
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

        assets: list[Asset] = []
        for record in root.iter():
            if _localname(record.tag) != "record":
                continue
            asset = self._parse_record(record)
            if asset:
                assets.append(asset)
            if len(assets) >= limit:
                break
        return assets

    def _parse_record(self, record: ET.Element) -> Asset | None:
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
        source_asset_id = ark.split("/")[-1]

        titles = _texts(record, "title")
        dates = _texts(record, "date")
        descriptions = _texts(record, "description")
        rights = _texts(record, "rights")
        periodical = self._detect_periodical(record)

        base = f"https://gallica.bnf.fr/iiif/{ark}/f1"
        extra: dict[str, object] = {
            "source": "gallica-sru",
            "doc_type": self._doc_type(),
        }
        if periodical:
            extra["periodique"] = periodical
        return Asset.build(
            self.id,
            source_asset_id,
            title=titles[0] if titles else "",
            description=descriptions[0] if descriptions else "",
            date_text=dates[0] if dates else None,
            year=parse_year(dates[0] if dates else None),
            rights=rights[0] if rights else self.descriptor.rights,
            license=self.descriptor.license,
            page_url=(
                page_url
                if page_url.startswith("http")
                else f"https://gallica.bnf.fr/{page_url}"
            ),
            image_url=f"{base}/full/full/0/native.jpg",
            thumbnail_url=f"{base}/full/384,/0/native.jpg",
            iiif_id=ark,
            tags=["presse:fascicule"],
            extra=extra,
        )

    @staticmethod
    def _detect_periodical(record: ET.Element) -> str | None:
        """Ark of the parent periodical notice (``cb…``) if the record carries it."""
        for name in _PERIODICAL_FIELDS:
            for text in _texts(record, name):
                match = _ARK_RE.search(text)
                if match and not _is_document_ark(match.group(1)):
                    return match.group(1)
        return None
