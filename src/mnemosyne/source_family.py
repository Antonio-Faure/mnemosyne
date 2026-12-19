"""Canonical source ids and families for duplicate-request triage.

The resolver proposes free-form source ids. Two ids can designate the same
institution under different names (aliases), or a base id plus a profile
suffix (``_presse``, ``_photos``, ``_articles``…). The Atelier must never treat
those as a brand-new source when the resolver asks again.
"""

from __future__ import annotations

#: Exact ids that designate the same catalog source under another name.
_ALIASES: dict[str, str] = {
    "gallica_bnf": "gallica",
    "la_contemporaine": "la_contemporaine_argonnaute",
    "citroen_heritage": "terre_blanche",
    "conservatoire_citroen": "terre_blanche",
    "aventure_citroen": "terre_blanche",
    "aventure_michelin": "michelin_heritage",
    "paris_en_images": "paris_musees",
    "pechelbronn_petrole": "musee_petrole_pechelbronn",
    "musee_francais_du_petrole": "musee_petrole_pechelbronn",
}

#: Profile suffixes that do not create a new institution. Kept for the
#: resolver warning/family view, not for hard duplicate rejection.
_PROFILE_SUFFIXES: tuple[str, ...] = (
    "_browser",
    "_fetch",
    "_proxy",
    "_mirror",
    "_articles",
    "_fascicules",
    "_images_items",
    "_reclame",
    "_photos",
)


def source_alias(source_id: str | None) -> str:
    """Exact id after known aliases; safe for hard duplicate detection."""
    value = (source_id or "").strip().lower()
    if not value:
        return ""
    return _ALIASES.get(value, value)


def source_family(source_id: str | None) -> str:
    """Alias + profile suffix stripped; used to warn about sibling requests."""
    value = source_alias(source_id)
    if not value:
        return ""
    for suffix in _PROFILE_SUFFIXES:
        if value.endswith(suffix) and len(value) > len(suffix):
            return value[: -len(suffix)]
    return value
