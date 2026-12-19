"""Document-type and date filters for resolver catalog searches.

The resolver's target is not "a picture of X" but "the document of X at that
date": a press photograph of the strike, a newspaper clipping, a poster, a
print.  Connectors expose a title/description/creator/date; this module turns
those signals into one explainable document type and applies exact-year
filters.  It is deliberately heuristic: the model still reads the rows and
makes the final call.
"""

from __future__ import annotations

from typing import Literal

from mnemosyne.models import Asset

DocumentType = Literal[
    "any",
    "photo",
    "press",
    "portrait",
    "poster",
    "print",
    "document",
]

#: Order matters: a poster that also says "photographie" is still a poster.
_POSTER_TERMS = ("affiche", "publicité", "publicitaire", "poster")
_PRINT_TERMS = (
    "estampe",
    "gravure",
    "lithographie",
    "caricature",
    "dessin",
    "eau-forte",
    "bois gravé",
)
_DOCUMENT_TERMS = (
    "acte",
    "certificat",
    "avis",
    "lettre",
    "facture",
    "communiqué",
    "brevet",
    "carte d'action",
)
_PORTRAIT_TERMS = ("portrait", "buste", "médaillon")
_PRESS_TERMS = (
    "photographie de presse",
    "agence rol",
    "agence meurisse",
    "agence mondial",
    "agence de presse",
    "presse",
    "journal",
    "quotidien",
    "coupure",
)


def infer_document_type(asset: Asset) -> DocumentType:
    """Return one explainable document type from the asset's own text."""
    explicit = str(asset.extra.get("document_type") or "").strip().lower()
    if explicit in {
        "photo", "press", "portrait", "poster", "print", "document",
    }:
        return explicit  # type: ignore[return-value]
    text = " ".join(
        part
        for part in (
            asset.title,
            asset.description,
            asset.creator,
            " ".join(asset.tags),
            str(asset.extra.get("genre") or ""),
            str(asset.extra.get("agence") or ""),
        )
        if part
    ).lower()
    for terms, label in (
        (_POSTER_TERMS, "poster"),
        (_PRINT_TERMS, "print"),
        (_DOCUMENT_TERMS, "document"),
        (_PORTRAIT_TERMS, "portrait"),
        (_PRESS_TERMS, "press"),
    ):
        if any(term in text for term in terms):
            return label  # type: ignore[return-value]
    return "photo"


def matches_date(asset: Asset, date_from: int | None, date_to: int | None) -> bool:
    """True when the asset has a known year inside the requested range."""
    if date_from is None and date_to is None:
        return True
    if asset.year is None:
        return False
    if date_from is not None and asset.year < date_from:
        return False
    if date_to is not None and asset.year > date_to:
        return False
    return True


def filter_assets(
    assets: list[Asset],
    *,
    date_from: int | None = None,
    date_to: int | None = None,
    document_type: DocumentType = "any",
) -> list[Asset]:
    """Apply the date and document-type filters before ranking."""
    out = [asset for asset in assets if matches_date(asset, date_from, date_to)]
    if document_type != "any":
        out = [asset for asset in out if infer_document_type(asset) == document_type]
    return out
