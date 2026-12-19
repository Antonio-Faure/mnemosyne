"""Shared CQL helpers for the Gallica SRU connectors."""

from __future__ import annotations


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
