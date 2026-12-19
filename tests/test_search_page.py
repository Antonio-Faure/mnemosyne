from pathlib import Path


def test_search_page_uses_the_stream_and_bounds_results():
    html = (Path(__file__).resolve().parents[1] / "web" / "search.html").read_text(encoding="utf-8")
    assert "/search/stream" in html
    assert "MAX_RESULTS = 60" in html
    assert "TextDecoder" in html
    assert "AbortController" in html
    assert ".result.is-broken .result-media { display: none; }" in html


def test_search_page_tries_thumbnail_then_image_url():
    html = (Path(__file__).resolve().parents[1] / "web" / "search.html").read_text(encoding="utf-8")
    assert "function imageCandidates" in html
    assert "[asset.thumbnail_url, asset.image_url]" in html
    assert "candidates.includes(url)" in html
    assert "candidateIndex < images.length" in html
