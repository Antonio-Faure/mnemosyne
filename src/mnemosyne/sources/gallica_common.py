"""Shared CQL and IIIF helpers for the Gallica SRU connectors.

Gallica's public APIs moved to the ``openapi.bnf.fr`` gateway (see BnF
"Migrer vers les nouveaux points d'accès Gallica"): legacy hosts are behind a
Cloudflare challenge. SRU, ContentSearch, OCR and IIIF all have documented
counterparts there.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET


def localname(tag: str) -> str:
    """Local XML tag name (namespace stripped)."""
    return tag.rsplit("}", 1)[-1]


def texts(elem: ET.Element, name: str) -> list[str]:
    """All non-empty text values of tags named `name` below `elem`."""
    out: list[str] = []
    for child in elem.iter():
        if localname(child.tag) == name and child.text:
            out.append(child.text.strip())
    return out


def first_text(elem: ET.Element, name: str) -> str:
    values = texts(elem, name)
    return values[0] if values else ""


GALLICA_SRU_URL = "https://openapi.bnf.fr/recherche/sru/gallica/1.0.0/sru"
GALLICA_CONTENT_SEARCH_URL = (
    "https://openapi.bnf.fr/occurence/texte/gallica/1.0.0/ContentSearch"
)
GALLICA_IIIF_BASE = "https://openapi.bnf.fr/image/iiif/gallica/1.0.0/image/v3"
GALLICA_VIEWER_BASE = "https://gallica.bnf.fr"


def iiif_page_urls(
    ark: str, page: int = 1, *, iiif_base: str = GALLICA_IIIF_BASE
) -> tuple[str, str]:
    """(full image, 384px thumbnail) for an ARK view via IIIF Image v3."""
    base = iiif_base.rstrip("/")
    view = f"{base}/{ark}/f{page}"
    return (
        f"{view}/full/max/0/default.jpg",
        f"{view}/full/384,/0/default.jpg",
    )


def date_clause(date_from: int | None, date_to: int | None) -> str:
    """CQL clause for an inclusive year window, or empty string."""
    if date_from is None and date_to is None:
        return ""
    if date_from is not None and date_to is not None:
        if date_from == date_to:
            return f' and (dc.date all "{date_from}")'
        return f' and (dc.date >= "{date_from}" and dc.date <= "{date_to}")'
    if date_from is not None:
        return f' and (dc.date >= "{date_from}")'
    return f' and (dc.date <= "{date_to}")'
