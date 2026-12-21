"""Resolver flow: exact-date/document filters, preview, source linking, skills."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

from PIL import Image

from mnemosyne.agents import supervisor
from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.engine import SearchReport
from mnemosyne.models import Asset
from mnemosyne.operator.telegram import question_text
from mnemosyne.resolver.agent import (
    CatalogSearchParams,
    CatalogToggleParams,
    PreviewCandidateParams,
    ProbeSourceParams,
    RequestSourceParams,
    ResolverToolProvider,
    build_system_prompt,
)
from mnemosyne.resolver.decision import DecisionResult
from mnemosyne.resolver.source_requests import (
    create_source_mission,
    record_mission_outcome,
)


def _db(config) -> Database:
    return Database(config.db_file())


def _seed_task(db: Database, config) -> int:
    label = {
        "id": "yt_demo_1",
        "video": {"id": "demo", "title": "Demo"},
        "segment": {"start_s": 1.0, "end_s": 4.0, "text": "Texte de démonstration."},
        "gold": {"status": "no_match", "images": []},
    }
    db.upsert_resolver_golden([label])
    task_id = db.enqueue_task(
        "resolver",
        "illustrate the sentence",
        payload={"kind": "resolver", "segment_id": "yt_demo_1", "label": label},
    )
    db.set_task_status(task_id, "running", agent="resolver")
    return task_id


def _seed_asset(provider, asset_id: str, image_url: str, thumbnail_url: str = "") -> None:
    provider._catalog_assets[asset_id] = {
        "image_url": image_url,
        "thumbnail_url": thumbnail_url,
        "page_url": f"https://example.org/notice/{asset_id}",
        "source_id": "gallica",
    }


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _fake_image_check(url: str, **kwargs) -> dict:
    return {
        "ok": True,
        "image_url": url,
        "final_url": url,
        "content_type": "image/jpeg",
        "image_format": "JPEG",
        "width": 800,
        "height": 600,
        "image_bytes": 50000,
        "hard_failures": [],
        "warnings": [],
        "preview": _png_bytes(),
    }


def test_catalog_search_filters_exact_year_and_document_type(config, monkeypatch):
    portrait = Asset.build(
        "gallica",
        "portrait-1932",
        title="Portrait d'André Citroën, constructeur",
        description="photographie de presse",
        year=1932,
        date_text="1932",
        image_url="https://example.org/portrait.jpg",
        page_url="https://example.org/portrait",
    )
    strike = Asset.build(
        "gallica",
        "greve-1933",
        title="30/3/33, fermeture chez Citroën [grève contre la baisse des salaires]",
        description="photographie de presse / Agence Rol",
        year=1933,
        date_text="1933",
        image_url="https://example.org/greve.jpg",
        page_url="https://example.org/greve",
    )

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        return SearchReport(assets=[portrait, strike], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        result = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën grève",
                    date_from=1933,
                    date_to=1933,
                    document_type="press",
                )
            )
        )
        assert result.success is True
        assert "fermeture chez Citroën" in result.content
        assert "Portrait d'André Citroën" not in result.content
        assert 'document_type": "press"' in result.content
    finally:
        db.close()


def test_preview_is_read_only_and_has_a_budget(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    config.resolver.max_previews = 1
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        _seed_asset(provider, "asset-b", "https://example.org/b.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        first = asyncio.run(
            tools["preview_candidate"].executor(
                PreviewCandidateParams(asset_id="asset-a")
            )
        )
        assert first.success is True
        assert isinstance(first.content, list) and len(first.content) == 2
        assert db.get_resolver_illustration_for_task(task_id) is None
        assert db.get_resolver_result(task_id) is None

        second = asyncio.run(
            tools["preview_candidate"].executor(
                PreviewCandidateParams(asset_id="asset-b")
            )
        )
        assert second.success is False
        assert "budget" in second.content
    finally:
        db.close()


def test_request_source_links_to_an_open_mission(config):
    db = _db(config)
    try:
        first_id = _seed_task(db, config)
        second_id = db.enqueue_task("resolver", "second sentence")
        db.set_task_status(second_id, "running", agent="resolver")
        mission_id, first_request = create_source_mission(
            db,
            resolver_task_id=first_id,
            sentence_id="yt_demo_1",
            source_id="kbr_be",
            source_name="KBR Belgium",
            api_url="https://api.kbr.be/",
            verification_query='"Belgique" 1914',
            reason="1914 Belgium photos",
            objective="Intégrer KBR Belgium",
        )
        assert first_request
        provider = ResolverToolProvider(config, Mailbox(db), task_id=second_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        before = len(db.list_tasks())
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="kbr_be",
                    source_name="KBR Belgium",
                    reason="1914 Belgium photos",
                    verification_query="Citroën 1933",
                    api_url="https://api.kbr.be/",
                )
            )
        )
        assert result.success is True
        assert "liée à la mission" in result.content
        assert len(db.list_tasks()) == before
        linked = db.resolver_requests(second_id)
        assert len(linked) == 1
        assert linked[0]["agent_task_id"] == mission_id
        assert linked[0]["status"] == "open"
        assert linked[0]["verification_query"] == '"Belgique" 1914'
    finally:
        db.close()


def test_request_source_links_to_a_pr_open_mission_already_done(config):
    """A finished mission with a PR still open accepts another resolution."""
    db = _db(config)
    try:
        first_id = _seed_task(db, config)
        second_id = db.enqueue_task("resolver", "second sentence")
        db.set_task_status(second_id, "running", agent="resolver")
        mission_id, first_request = create_source_mission(
            db,
            resolver_task_id=first_id,
            sentence_id="yt_demo_1",
            source_id="kbr_be",
            source_name="KBR Belgium",
            api_url="https://api.kbr.be/",
            verification_query='"Belgique" 1914',
            reason="1914 Belgium photos",
            objective="Intégrer KBR Belgium",
        )
        assert first_request
        pr_url = "https://github.com/o/r/pull/12"
        record_mission_outcome(
            db,
            mission_id,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur + test",
            pr_url=pr_url,
            verification={"query": '"Belgique" 1914', "assets": 1},
        )
        db.set_task_status(mission_id, "done", agent="coder", note="PR ouverte")
        assert db.resolver_requests(first_id)[0]["status"] == "pr_open"

        provider = ResolverToolProvider(config, Mailbox(db), task_id=second_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        before = len(db.list_tasks())
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="kbr_be",
                    source_name="KBR Belgium",
                    reason="1914 Belgium photos",
                    verification_query="Citroën 1933",
                    api_url="https://api.kbr.be/",
                )
            )
        )
        assert result.success is True
        assert "liée à la mission" in result.content
        assert len(db.list_tasks()) == before
        linked = db.resolver_requests(second_id)
        assert len(linked) == 1
        assert linked[0]["agent_task_id"] == mission_id
        assert linked[0]["status"] == "pr_open"
        assert linked[0]["pr_url"] == pr_url
        assert linked[0]["pr_state"] == "open"
        assert linked[0]["verification_query"] == '"Belgique" 1914'
        assert linked[0]["profile_of"] is None
    finally:
        db.close()


def test_wake_next_resolver_is_one_per_tick(config):
    db = _db(config)
    try:
        first = db.enqueue_task("resolver", "one")
        second = db.enqueue_task("resolver", "two")
        db.set_task_status(first, "running", agent="resolver")
        db.set_task_status(second, "running", agent="resolver")
        db.set_resolver_ready(first)
        db.set_resolver_ready(second)
        mailbox = Mailbox(db)
        assert supervisor.wake_next_resolver(db, mailbox) == first
        assert supervisor.wake_next_resolver(db, mailbox) == second
        assert supervisor.wake_next_resolver(db, mailbox) is None
        messages = [
            message
            for message in db.list_messages()
            if "[SOURCES READY]" in message["body"]
        ]
        assert len(messages) == 2
    finally:
        db.close()


def test_probe_source_rejects_non_http(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["probe_source"].executor(
                ProbeSourceParams(url="file:///etc/passwd")
            )
        )
        assert result.success is False
        assert "http(s)" in result.content
    finally:
        db.close()


def test_operator_question_can_carry_an_image(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        db.create_ask(
            "ask-img",
            task_id,
            "resolver",
            "Valide ce candidat ?",
            [{"label": "Valide"}, {"label": "Refuse"}],
            image_url="https://example.org/candidate.jpg",
        )
        ask = db.get_ask("ask-img")
        assert ask["image_url"] == "https://example.org/candidate.jpg"
        text = question_text(ask)
        assert "https://example.org/candidate.jpg" in text
    finally:
        db.close()


def test_resolver_review_is_stored(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        db.record_resolver_review(
            task_id, ask_id="ask-1", decision="refuse", notes="trop générique"
        )
        reviews = db.list_resolver_reviews(task_id)
        assert len(reviews) == 1
        assert reviews[0]["decision"] == "refuse"
        assert reviews[0]["notes"] == "trop générique"
    finally:
        db.close()


def test_catalog_search_judge_scores_all_and_returns_top_30(config, monkeypatch):
    assets = [
        Asset.build(
            "gallica",
            f"a{i}",
            title=f"André Citroën, grève, Javel {i}",
            description="André Citroën pendant la grève à Javel.",
            year=1933,
            date_text="1933",
            image_url=f"https://example.org/{i}.jpg",
            page_url=f"https://example.org/{i}",
        )
        for i in range(150)
    ]

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        return SearchReport(assets=assets, sources=[])

    calls = {"decide": 0}

    class FakeDecisionClient:
        def __init__(self, **kwargs):
            pass

        async def decide(self, *, state, questions):
            calls["decide"] += 1
            answers = {
                key: {"type": "noul", "noul": 0.9} for key in questions
            }
            return DecisionResult(
                answers=answers, model="fake", usage={}, latency_s=0.0
            )

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    monkeypatch.setattr(
        "mnemosyne.resolver.agent.resolve_openrouter_key", lambda vault_get=None: "key"
    )
    monkeypatch.setattr("mnemosyne.resolver.agent.DecisionClient", FakeDecisionClient)
    config.resolver.judge_lexical_guard = False
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        result = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën grève Javel",
                    brief="André Citroën pendant la grève de 1933 à Javel.",
                    keywords=["André Citroën", "grève", "Javel"],
                    date_from=1933,
                    date_to=1933,
                    limit=200,
                )
            )
        )
        assert result.success is True
        assert "top 30/150" in result.content
        assert "#1 5/5" in result.content
        assert len(provider._catalog_assets) == 30
        assert calls["decide"] == 15  # 150 candidates / batch 10
        assert len(db.list_resolver_judgements(task_id)) == 150
    finally:
        db.close()


def test_catalog_search_falls_back_without_openrouter_key(config, monkeypatch):
    asset = Asset.build(
        "gallica",
        "a0",
        title="André Citroën à Javel",
        description="André Citroën.",
        year=1933,
        date_text="1933",
        image_url="https://example.org/a0.jpg",
        page_url="https://example.org/a0",
    )

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        return SearchReport(assets=[asset], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    monkeypatch.setattr(
        "mnemosyne.resolver.agent.resolve_openrouter_key", lambda vault_get=None: None
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        result = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën",
                    brief="André Citroën à Javel.",
                    keywords=["André Citroën"],
                )
            )
        )
        assert result.success is True
        assert "OpenRouter" in result.content
        assert "bruts" in result.content
    finally:
        db.close()


def test_catalog_search_judge_rejects_a_year_as_keyword(config, monkeypatch):
    monkeypatch.setattr(
        "mnemosyne.resolver.agent.resolve_openrouter_key", lambda vault_get=None: "key"
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        result = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën",
                    brief="André Citroën à Javel en 1927.",
                    keywords=["André Citroën", "1927"],
                )
            )
        )
        assert result.success is False
        assert "question séparée" in result.content
    finally:
        db.close()


def test_catalog_search_judge_marks_incertain(config, monkeypatch):
    asset = Asset.build(
        "gallica",
        "a0",
        title="André Citroën",
        description="Portrait d'André Citroën.",
        year=1933,
        date_text="1933",
        image_url="https://example.org/a0.jpg",
        page_url="https://example.org/a0",
    )

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        return SearchReport(assets=[asset], sources=[])

    class UncertainClient:
        def __init__(self, **kwargs):
            pass

        async def decide(self, *, state, questions):
            answers = {
                key: {"type": "noul", "noul": 0.5} for key in questions
            }
            return DecisionResult(
                answers=answers, model="fake", usage={}, latency_s=0.0
            )

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    monkeypatch.setattr(
        "mnemosyne.resolver.agent.resolve_openrouter_key", lambda vault_get=None: "key"
    )
    monkeypatch.setattr("mnemosyne.resolver.agent.DecisionClient", UncertainClient)
    config.resolver.judge_lexical_guard = False
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        result = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën",
                    brief="André Citroën à Javel en 1933.",
                    keywords=["André Citroën"],
                    date_from=1933,
                    date_to=1933,
                )
            )
        )
        assert result.success is True
        assert "2/3" in result.content
        assert "André Citroën incertain" in result.content
        assert "date ✓" in result.content
    finally:
        db.close()


def test_resolver_prompt_contains_the_method_and_source_funnel():
    repo = Path(__file__).resolve().parents[1]
    cfg = Config()
    cfg.root = repo
    prompt = build_system_prompt(cfg, "task")
    assert "%%RESOLUTION_METHOD%%" not in prompt
    assert "%%SOURCE_DISCOVERY%%" not in prompt
    assert "Fiche de compréhension" in prompt
    assert "catalog_search" in prompt
    assert "mode juge" in prompt
    assert "preview_candidate" in prompt
    assert "date_from" in prompt
    assert "région du monde" in prompt
    assert "Demander à l'Atelier" in prompt
    assert "enquête historiographique" in prompt
    assert "même page" in prompt.lower()
    assert "année de l'énoncé" in prompt
    assert "absorption" in prompt
    assert "acteur anonyme" in prompt.lower()
    assert "2 à 5 mots" in prompt
    assert "année pivot - 2" in prompt
    assert "phrase complète" in prompt.lower()
    assert "search_plan" in prompt
    assert "keywords" in prompt and "juge" in prompt


def test_infer_document_type_prefers_explicit_metadata():
    from mnemosyne.resolver.documents import infer_document_type

    page = Asset.build(
        "gallica_presse",
        "bd6t541912987_f3",
        title="L'Officiel de l'automobile — 1935 (p. 3)",
        description="affiche publicitaire Citroën, gravure",
        tags=["presse:page"],
        extra={"document_type": "press"},
    )
    assert infer_document_type(page) == "press"
