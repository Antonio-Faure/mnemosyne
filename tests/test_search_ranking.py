from mnemosyne import search_ranking
from mnemosyne.models import Asset
from mnemosyne.resolver import ranking as resolver_ranking


def _asset(title, *, year=None, creator=None, description="", source="gallica"):
    return Asset.build(
        source,
        title.lower().replace(" ", "-"),
        title=title,
        year=year,
        creator=creator,
        description=description,
        image_url="https://example.org/i.jpg",
    )


def test_ranking_functions_are_shared_with_resolver():
    assert resolver_ranking.fold is search_ranking.fold
    assert resolver_ranking.tokens is search_ranking.tokens
    assert resolver_ranking.query_years is search_ranking.query_years
    assert resolver_ranking.lexical_score is search_ranking.lexical_score


def test_lexical_score_rewards_title_and_exact_year():
    title_match = _asset("Citroën traction avant 1934", year=1934)
    description_match = _asset(
        "Voiture", description="Citroën traction avant 1934", year=1934
    )
    title_score = search_ranking.lexical_score("Citroën traction 1934", title_match)
    description_score = search_ranking.lexical_score(
        "Citroën traction 1934", description_match
    )
    assert title_score > description_score
    exact = _asset("Usine Citroën", year=1934)
    off_window = _asset("Usine Citroën", year=1950)
    assert search_ranking.lexical_score(
        "usine", exact, date_from=1934, date_to=1934
    ) > search_ranking.lexical_score("usine", off_window, date_from=1934, date_to=1934)


def test_rank_scored_returns_best_first_with_scores():
    weak = _asset("Paysage de Tahiti", year=1964)
    strong = _asset("Citroën traction avant", year=1934)
    scored = search_ranking.rank_scored("Citroën 1934", [weak, strong])
    assert [asset.id for asset, _ in scored] == [strong.id, weak.id]
    assert scored[0][1] > scored[1][1]


def test_empty_query_keeps_catalog_order():
    first = _asset("Puits de Lacq", source="a")
    second = _asset("Raffinerie", source="b")
    assert search_ranking.rank("", [first, second]) == [first, second]
