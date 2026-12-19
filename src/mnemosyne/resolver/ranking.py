"""Rank catalog candidates for one historical sentence (cheap lexical scoring).

`catalog_search` can return hundreds of rows across 50+ providers. Providers
come back in catalog-priority order, so truncating the payload used to throw
away the *relevant* records and keep the first ones alphabetically. Ranking
before truncation is what makes the tool usable by the resolver.

The lexical primitives are shared with the public search; the resolver only
adds its document-type bonus. The adversarial judgement stays with the resolver
+ the operator.
"""

from __future__ import annotations

from mnemosyne.models import Asset
from mnemosyne.resolver.documents import DocumentType, infer_document_type
from mnemosyne.search_ranking import fold, lexical_score, query_years, tokens

__all__ = ["fold", "tokens", "query_years", "lexical_score", "score", "rank"]


def score(
    query: str,
    asset: Asset,
    *,
    date_from: int | None = None,
    date_to: int | None = None,
    document_type: DocumentType = "any",
) -> float:
    """Lexical score plus the resolver's document-type bonus."""
    value = lexical_score(query, asset, date_from=date_from, date_to=date_to)
    if document_type != "any" and infer_document_type(asset) == document_type:
        value += 0.5
    return round(value, 4)


def rank(
    query: str,
    assets: list[Asset],
    limit: int | None = None,
    *,
    date_from: int | None = None,
    date_to: int | None = None,
    document_type: DocumentType = "any",
) -> list[Asset]:
    """Best first; the catalog order breaks ties (deterministic)."""
    scored = [
        (
            score(
                query,
                asset,
                date_from=date_from,
                date_to=date_to,
                document_type=document_type,
            ),
            index,
            asset,
        )
        for index, asset in enumerate(assets)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    ordered = [asset for _value, _index, asset in scored]
    return ordered[:limit] if limit is not None else ordered
