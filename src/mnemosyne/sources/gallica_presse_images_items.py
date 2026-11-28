"""Gallica (BnF) — images de presse au niveau item (`dc.type=image`).

Source sœur **image-item** du connecteur `gallica` générique. Même API 100 %
officielle et programmatique (SRU Dublin Core + images exposées via IIIF, aucun
scraping HTML), mais la requête SRU est restreinte au type documentaire
« image » (`dc.type all "image"`) pour ne renvoyer que des **fiches image au
niveau item** — photos de presse du fonds Agence Meurisse / Mondial / Rol, arks
`btv1b…` — et non des séries de périodiques.

Pourquoi une source de plus (périmètre distinct) :

* le connecteur `gallica` générique (`gallica all "<q>"`, sans filtre de type)
  renvoie surtout des titres de périodiques (« La Dépêche de Madagascar »,
  « Revue du froid »…) et enfouit l'image ;
* le connecteur `gallica_agences_photos` filtre `dc.type all "photographie"` et
  renvoie 0 résultat au niveau item — il est de fait cassé.

La sonde de l'endpoint officiel prouve que la requête
`(gallica all "Citroën") and (dc.type all "image")` renvoie HTTP 200 + 609
notices d'images (Agence Meurisse, « Image de presse », domaine public), ex.
ark https://gallica.bnf.fr/ark:/12148/btv1b90228393. C'est ce filtre
`dc.type=image`, fonctionnel au niveau item, que ce connecteur applique — c'est
lui qui débloque la couverture Citroën (faillite / liquidation judiciaire du
21 décembre 1934, André Citroën).

Accès : `gallica.bnf.fr` renvoie HTTP 403 (WAF Cloudflare) depuis l'IP
d'exécution de l'agent — même blocage infrastructurel que les sources `gallica`,
`gallica_agences_photos` et `gallica_estampes_affiches` (voir leurs descripteurs
et docs/SOURCES.md). Le connecteur frappe bien l'API officielle ; le 403 est
IP/ASN, pas un bug de chemin. Il ne contourne volontairement rien (règle 403
respectée).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset
from mnemosyne.util import parse_year

_ARK_RE = re.compile(r"(ark:/12148/[A-Za-z0-9._-]+)")

#: Agences de presse dont les photographies sont visées par cette source.
_AGENCIES = ("Agence Meurisse", "Agence Mondial", "Agence Rol")

#: Facette `dc.type` de Gallica qui isole les fiches image au niveau item.
#: C'est la valeur prouvée fonctionnelle (609 notices « Citroën »).
#: Surchargeable via `descriptor.extra["doc_type"]`.
_ITEM_IMAGE_TYPE = "image"

#: Champs Dublin Core où l'on cherche une mention d'agence de presse.
_AGENCY_FIELDS = (
    "title",
    "creator",
    "description",
    "subject",
    "source",
    "relation",
    "publisher",
)


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _texts(elem: ET.Element, name: str) -> list[str]:
    out = []
    for child in elem.iter():
        if _localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


class GallicaPresseImagesItemsConnector(Connector):
    """SRU search restricted to item-level images (``dc.type=image``)."""

    def _doc_type(self) -> str:
        raw = self.descriptor.extra.get("doc_type")
        return str(raw).strip() if raw and str(raw).strip() else _ITEM_IMAGE_TYPE

    async def search(self, query: str, limit: int = 20, **filters) -> list[Asset]:
        doc_type = self._doc_type()
        # Restriction *au niveau requête* au type « image » : c'est ce filtre
        # qui fait remonter les fiches image et écarte les périodiques.
        cql = f'(gallica all "{query}") and (dc.type all "{doc_type}")'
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
            asset = self._parse_record(record)
            if asset:
                assets.append(asset)
            if len(assets) >= limit:
                break
        return assets

    def _parse_record(self, record: ET.Element) -> Asset | None:
        identifiers = [i for i in _texts(record, "identifier") if _ARK_RE.search(i)]
        if not identifiers:
            return None
        page_url = identifiers[0]
        ark_match = _ARK_RE.search(page_url)
        if not ark_match:
            return None
        ark = ark_match.group(1)
        source_asset_id = ark.split("/")[-1]

        titles = _texts(record, "title")
        dates = _texts(record, "date")
        creators = _texts(record, "creator")
        descriptions = _texts(record, "description")
        rights = _texts(record, "rights")
        types = _texts(record, "type")

        agency = self._detect_agency(record)

        base = f"https://gallica.bnf.fr/iiif/{ark}/f1"
        extra: dict[str, object] = {"source": "gallica-sru"}
        if agency:
            extra["agence"] = agency
        if types:
            extra["types"] = types
        return Asset.build(
            self.id,
            source_asset_id,
            title=titles[0] if titles else "",
            description=descriptions[0] if descriptions else "",
            creator=creators[0] if creators else (agency or None),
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
            tags=[f"agence:{agency}"] if agency else [],
            extra=extra,
        )

    @staticmethod
    def _detect_agency(record: ET.Element) -> str | None:
        """Return the press agency named in the record, if any (case-insensitive)."""
        haystack = " ".join(
            text for name in _AGENCY_FIELDS for text in _texts(record, name)
        ).lower()
        for agency in _AGENCIES:
            if agency.lower() in haystack:
                return agency
        return None
