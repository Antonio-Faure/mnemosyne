"""Cité de l'architecture et du patrimoine — Centre d'archives d'architecture
contemporaine (CAPA).

The CAPA portal (https://archiwebture.citedelarchitecture.fr) runs on the
Ligeo-Archives / Boscop platform (Monocle viewer, ARK NAAN 43435). Access
matrix verified by the browser agent (2026-10):

* IIIF Presentation **v2** manifest per ARK, open and stable:
  ``/ark:/43435/<ark>/manifest`` — one canvas per digitised DAO, each canvas
  carrying a IIIF Image API v3 service id, ``ligeoRestrictedAccess`` and
  ``ligeoPermalink``. The manifest ``label`` is the cote (e.g. ``6-C-042``)
  and ``related`` points to the notice. ``metadata`` keys vary with the fonds
  (BAH: Fonds, Légende, Type de document, Description physique, Dimensions;
  76 IFA: Contexte, Contenu, Conditionnement…). No machine-readable license
  field.
* IIIF Image API **v3**, open: ``<service>/info.json``,
  ``<service>/full/max/0/default.jpg`` and the square thumbnail
  ``<service>/square/200,/0/default.jpg``.
* HTML paths (search, results, notices, sitemap, OAI-PMH, content search) sit
  behind an Anubis proof-of-work challenge for bots and robots.txt disallows
  the search/result query strings. There is no JSON search API, OAI-PMH is
  dead ("Configuration OAI introuvable") and no IIIF Collection is exposed.
  Per project policy (no HTML scraping without written consent, no anti-bot
  bypass) this connector is **seed-only**: it resolves the curated ARKs of the
  descriptor through the open IIIF manifests.
* An ARK that is not digitised answers an HTML notice page on the same
  manifest URL; it is not a manifest and yields no record.

Rights: private fonds, third-party rights — reuse is free only when the author
died more than 70 years ago, otherwise the rights holder's authorisation is
required, and the citation (cote + exact fonds title + fonds notice mentions)
is mandatory. The descriptor is therefore disabled (``enabled: false``) until
the project policy allows it; the connector only builds links to the
institution's IIIF service (no copy, no re-hosting).
"""

from __future__ import annotations

import re
from typing import Any

from mnemosyne.connectors.base import Connector
from mnemosyne.logger import get_logger
from mnemosyne.models import Asset
from mnemosyne.sources.iiif_common import label as _label
from mnemosyne.sources.iiif_common import metadata as _metadata
from mnemosyne.util import parse_year

log = get_logger("sources.capa_cite_architecture")

_DEFAULT_NAAN = "43435"
_DEFAULT_IMAGE_SIZE = "max"
_DEFAULT_THUMB_PATTERN = "{service}/square/200,/0/default.jpg"
_DEFAULT_RIGHTS = (
    "Droits réservés — réutilisation soumise à l'autorisation de l'ayant droit "
    "(fonds privés) ; citation obligatoire : cote + intitulé exact du fonds + "
    "mentions de la fiche du fonds"
)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(html: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html or "")).strip()


def _canvases(manifest: dict) -> list[dict]:
    """Return the manifest's canvases (IIIF v2 ``sequences`` or v3 ``items``)."""
    for seq in manifest.get("sequences", []) or []:
        if isinstance(seq, dict) and isinstance(seq.get("canvases"), list):
            return [c for c in seq["canvases"] if isinstance(c, dict)]
    items = manifest.get("items")
    if isinstance(items, list):
        return [c for c in items if isinstance(c, dict)]
    return []


def _is_manifest(data: Any) -> bool:
    """A manifest has canvases; a notice page or an error payload has none."""
    if not isinstance(data, dict):
        return False
    kind = str(data.get("@type") or data.get("type") or "")
    if "Manifest" in kind:
        return True
    return bool(_canvases(data))


def _is_restricted(canvas: dict) -> bool:
    """A canvas is not displayable when flagged ``ligeoRestrictedAccess``."""
    if canvas.get("ligeoRestrictedAccess") is True:
        return True
    for image in canvas.get("images", []) or []:
        if not isinstance(image, dict):
            continue
        if image.get("ligeoRestrictedAccess") is True:
            return True
        resource = image.get("resource")
        if isinstance(resource, dict) and resource.get("ligeoRestrictedAccess") is True:
            return True
    return False


def _service_id(canvas: dict) -> str | None:
    """IIIF Image API service id for a canvas (``resource.service.@id``)."""
    for image in canvas.get("images", []) or []:
        if not isinstance(image, dict):
            continue
        resource = image.get("resource")
        if not isinstance(resource, dict):
            continue
        service = resource.get("service")
        if isinstance(service, list) and service:
            service = service[0]
        if isinstance(service, dict):
            sid = service.get("@id") or service.get("id")
            if sid:
                return str(sid)
        image_id = resource.get("@id") or resource.get("id")
        if image_id:
            # no service advertised: derive the base from the image URL
            return str(image_id).split("/full/")[0]
    return None


def _metadata_map(manifest: dict) -> dict[str, str]:
    """Every ``metadata`` entry as label -> value (keys vary with the fonds)."""
    out: dict[str, str] = {}
    for entry in manifest.get("metadata", []) or []:
        if not isinstance(entry, dict):
            continue
        key = _label(entry.get("label"))
        value = _label(entry.get("value"))
        if key and value and key not in out:
            out[key] = value
    return out


def _related_url(manifest: dict) -> str | None:
    """The notice URL advertised by ``related`` (string, object or list)."""
    related = manifest.get("related")
    if isinstance(related, str):
        return related.strip() or None
    if isinstance(related, dict):
        value = related.get("@id") or related.get("id")
        return str(value) if value else None
    if isinstance(related, list):
        for item in related:
            url = _related_url({"related": item})
            if url:
                return url
    return None


def _reuse_content(manifest: dict) -> str:
    profile = manifest.get("ligeoReUseProfil")
    if isinstance(profile, dict):
        content = profile.get("content")
        if isinstance(content, str):
            return content
    if isinstance(profile, str):
        return profile
    return ""


def _image_url(service: str, size: str) -> str:
    return f"{service}/full/{size}/0/default.jpg"


class CapaCiteArchitectureConnector(Connector):
    """Seed-only Ligeo-Archives IIIF connector for the CAPA (Archiwebture)."""

    # -- URL templates (generic, driven by ``extra``) ----------------------

    def _naan(self) -> str:
        return str((self.descriptor.extra or {}).get("ark_naan") or _DEFAULT_NAAN)

    def _manifest_url(self, ark: str) -> str:
        template = (self.descriptor.extra or {}).get("manifest_pattern")
        if template:
            return str(template).format(ark=ark)
        return f"{self.descriptor.base_url.rstrip('/')}/ark:/{self._naan()}/{ark}/manifest"

    def _notice_url(self, ark: str) -> str:
        template = (self.descriptor.extra or {}).get("notice_pattern")
        if template:
            return str(template).format(ark=ark)
        return f"{self.descriptor.base_url.rstrip('/')}/ark:/{self._naan()}/{ark}"

    def _thumbnail_url(self, service: str) -> str:
        template = (self.descriptor.extra or {}).get("thumbnail_pattern")
        return str(template or _DEFAULT_THUMB_PATTERN).format(service=service)

    def _attribution(self) -> str:
        extra = self.descriptor.extra or {}
        return str(
            extra.get("attribution")
            or self.descriptor.institution
            or self.descriptor.name
        )

    # -- fetching ----------------------------------------------------------

    async def _fetch_manifest(self, ark: str) -> dict | None:
        url = self._manifest_url(ark)
        try:
            data = await self.http.get_json(url, headers={"Accept": "application/json"})
        except Exception as exc:  # noqa: BLE001
            # A non-digitised ARK answers the notice page (not JSON); an
            # Anubis challenge or a 404 lands here too. Never fatal.
            log.debug("capa manifest %s unavailable: %s", url, exc)
            return None
        if not _is_manifest(data):
            log.debug("capa %s is not a IIIF manifest", url)
            return None
        return data

    # -- normalization -----------------------------------------------------

    def _records_from_manifest(self, manifest: dict, ark: str) -> list[Asset]:
        canvases = _canvases(manifest)
        if not canvases:
            return []

        extra = self.descriptor.extra or {}
        image_size = str(extra.get("image_size") or _DEFAULT_IMAGE_SIZE)
        attribution = self._attribution()
        manifest_url = self._manifest_url(ark)
        notice_url = _related_url(manifest) or self._notice_url(ark)

        cote = _label(manifest.get("label"))
        metadata = _metadata_map(manifest)
        fonds = _metadata(manifest, "fonds", "contexte")
        legende = _metadata(manifest, "légende", "legende", "contenu")
        doc_type = _metadata(manifest, "type de document")
        date_text = _metadata(
            manifest, "date", "datation", "période", "periode", "date de création"
        )
        year = parse_year(date_text)
        rights = self.descriptor.rights or _DEFAULT_RIGHTS

        title = " — ".join(part for part in (cote, legende) if part)
        description = " · ".join(part for part in (fonds, doc_type) if part)

        records: list[Asset] = []
        for index, canvas in enumerate(canvases):
            if _is_restricted(canvas):
                continue
            service = _service_id(canvas)
            if not service:
                continue
            page_label = _label(canvas.get("label"))
            permalink = canvas.get("ligeoPermalink")
            page_url = (
                str(permalink)
                if isinstance(permalink, str) and permalink
                else notice_url
            )
            records.append(
                Asset.build(
                    self.id,
                    f"{ark}#{index}",
                    title=title or page_label or cote or "Sans titre",
                    description=description or page_label,
                    date_text=date_text,
                    year=year,
                    license=self.descriptor.license,
                    rights=rights,
                    page_url=page_url,
                    image_url=_image_url(service, image_size),
                    thumbnail_url=self._thumbnail_url(service),
                    iiif_id=service,
                    width=canvas.get("width"),
                    height=canvas.get("height"),
                    extra={
                        "ark": ark,
                        "cote": cote,
                        "fonds": fonds,
                        "legende": legende,
                        "page_label": page_label,
                        "manifest": manifest_url,
                        "notice": notice_url,
                        "attribution": attribution,
                        "metadata": metadata,
                        "reuse_profile": _strip_html(_reuse_content(manifest))[:1200],
                    },
                )
            )
        return records

    # -- Connector API -----------------------------------------------------

    async def search(self, query: str, limit: int = 20, **filters: Any) -> list[Asset]:
        # No HTML search (Anubis + robots.txt Disallow, off-policy without
        # written consent): the curated seeds are resolved through IIIF.
        assets: list[Asset] = []
        seen: set[str] = set()
        for seed in self.descriptor.seeds:
            ark = str(seed).strip()
            if not ark or ark in seen:
                continue
            seen.add(ark)
            manifest = await self._fetch_manifest(ark)
            if manifest is None:
                continue
            assets.extend(self._records_from_manifest(manifest, ark))
            if len(assets) >= limit:
                break
        return assets[:limit]
