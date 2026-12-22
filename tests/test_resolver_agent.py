"""Resolver agent tools and result storage (offline)."""

from __future__ import annotations

import asyncio
import io
import json

import httpx
import pytest
import yaml
from PIL import Image
from pydantic import ValidationError
from stirrup.core.models import EmptyParams

from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.catalog import Catalog
from mnemosyne.db import Database
from mnemosyne.engine import SearchReport
from mnemosyne.resolver.agent import (
    MAX_CATALOG_SEARCHES,
    CatalogSearchParams,
    CatalogToggleParams,
    ReadTranscriptParams,
    RecordIllustrationParams,
    RecordResultParams,
    RequestSourceParams,
    ResolverToolProvider,
    SearchPlanParams,
    SearchTranscriptParams,
    SourceSearchParams,
    VideoContextParams,
    WaitForSourcesParams,
    WebResearchParams,
    _fetch_page_text,
    _normalise_source_results,
    _parse_bing_rss,
    _source_document_types,
)
from mnemosyne.resolver.hashing import dhash, hamming
from mnemosyne.resolver.source_requests import (
    cancel_request,
    create_source_mission,
    record_mission_outcome,
)


def _db(config) -> Database:
    return Database(config.db_file())


def _seed_task(db: Database, config) -> int:
    label = {
        "id": "yt_demo_1",
        "video": {
            "id": "demo",
            "title": "Demo",
            "channel": "History",
            "url": "https://www.youtube.com/watch?v=demo",
        },
        "segment": {"start_s": 1.0, "end_s": 4.0, "text": "In 1914, Belgium was invaded."},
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


def _seed_asset(
    provider,
    asset_id: str,
    image_url: str,
    thumbnail_url: str = "",
    *,
    title: str = "",
    year: int | None = None,
    license: str = "",
    rights: str = "",
) -> None:
    provider._catalog_assets[asset_id] = {
        "image_url": image_url,
        "thumbnail_url": thumbnail_url,
        "page_url": f"https://example.org/notice/{asset_id}",
        "source_id": "wikimedia",
        "title": title,
        "description": "",
        "year": year,
        "date_text": str(year) if year is not None else "",
        "license": license,
        "rights": rights,
    }


def test_golden_get_and_result_roundtrip(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        assert db.get_resolver_golden("yt_demo_1")["segment"]["text"].startswith("In 1914")
        assert db.get_resolver_golden("missing") is None
        db.record_resolver_result(
            task_id,
            segment_id="yt_demo_1",
            status="ambiguous",
            evidence="candidate looks like 1918",
        )
        result = db.get_resolver_result(task_id)
        assert result["status"] == "ambiguous"
        assert result["segment_id"] == "yt_demo_1"
    finally:
        db.close()


def test_request_source_creates_agent_task_and_dependency(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["request_source"].executor(
                RequestSourceParams(
                    source_id="kbr_be",
                    source_name="KBR Belgium",
                    reason="1914 Belgium photos",
                    verification_query="Citroën 1933",
                    agent="coder",
                    api_url="https://api.kbr.be/",
                )
            )
        )
        assert result.success is True
        agent_task = db.next_task(agents=("coder", "browser"))
        assert agent_task is not None
        assert agent_task["start_agent"] == "coder"
        payload = json.loads(agent_task["payload"])
        assert payload["kind"] == "resolver_source"
        assert payload["resolver_task_id"] == task_id
        assert payload["source_id"] == "kbr_be"
        assert payload["verification_query"] == "Citroën 1933"
        requests = db.resolver_requests(task_id)
        assert len(requests) == 1
        assert requests[0]["agent_task_id"] == agent_task["id"]
        assert requests[0]["status"] == "open"
        assert requests[0]["verification_query"] == "Citroën 1933"
        assert db.task_waiting_on_sources(task_id) is True
        wait_msg = asyncio.run(
            provider.wait_for_sources_tool().executor(WaitForSourcesParams())
        )
        assert wait_msg.success is True
        assert "1 source" in wait_msg.content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_result_tool(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["record_result"].executor(
                RecordResultParams(
                    status="no_match",
                    evidence="nothing in the meta API for this claim",
                )
            )
        )
        assert result.success is True
        stored = db.get_resolver_result(task_id)
        assert stored["status"] == "no_match"
        assert stored["segment_id"] == "yt_demo_1"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_resolver_loop_uses_its_own_runner_and_lease(config, monkeypatch):
    from mnemosyne.agents import supervisor
    from mnemosyne.agents.outcome import AgentOutcome

    ran: list[int] = []

    async def fake_resolver(
        cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None
    ):
        ran.append(task_id)
        return AgentOutcome(finish="résolu")

    monkeypatch.setitem(supervisor._RUNNERS, "resolver", fake_resolver)

    db = _db(config)
    try:
        task_id = db.enqueue_task("resolver", "illustrate one sentence")
    finally:
        db.close()

    info = asyncio.run(
        supervisor.run_pending_once(
            config, agents=("resolver",), lease="resolver"
        )
    )

    assert info is not None and info["task_id"] == task_id
    assert ran == [task_id]
    db = _db(config)
    try:
        assert db.get_task(task_id)["status"] == "done"
    finally:
        db.close()


def test_request_source_refuses_a_source_already_in_the_catalog(config):
    """Wikimedia is already onboarded: asking for it again must fail loudly."""
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica",
                    source_name="Gallica again",
                    reason="1914 photos",
                    verification_query="Citroën 1933",
                    api_url="https://example.invalid/SRU",
                )
            )
        )
        assert result.success is False
        assert "déjà au catalogue" in result.content
        assert "gallica" in result.content
        assert "catalog_toggle" in result.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_allows_a_same_host_specialisation(config):
    """A photo-only sibling of a text connector is legitimate (PR #74)."""
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_photos_v2",
                    source_name="Gallica again",
                    reason="photos only, the sibling returns books",
                    verification_query="Citroën 1933 photographie",
                    api_url="https://example.invalid/iiif/search",
                    specialisation=True,
                    profile_of="gallica",
                )
            )
        )
        assert result.success is True
        requests = db.resolver_requests(task_id)
        assert len(requests) == 1
        assert requests[0]["profile_of"] == "gallica"
        assert requests[0]["verification_query"] == "Citroën 1933 photographie"
        assert requests[0]["requested_source_id"] == "gallica_photos_v2"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_closing_an_agent_task_wakes_the_parked_resolver(config, monkeypatch):
    """The half that was missing: a finished source task must free the resolver."""
    from mnemosyne.agents import supervisor
    from mnemosyne.agents.outcome import AgentOutcome
    from mnemosyne.agents.source_mission import (
        FinishSourceParams,
        build_finish_source_tool,
    )

    async def fake_browser(cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None):
        tool = build_finish_source_tool(cfg, mailbox.db, task_id)
        result = await tool.executor(
            FinishSourceParams(
                outcome="abandoned",
                summary="impasse technique",
                evidence="aucun endpoint exploitable",
            )
        )
        assert result.success is True
        return AgentOutcome(finish="impasse technique", turns=1)

    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)

    db = _db(config)
    try:
        resolver_id = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver_id, "running", agent="resolver")
        db.update_task_payload(
            resolver_id, {"_search_calls": 6, "_source_search_calls": 4}
        )
        source_task_id, _ = create_source_mission(
            db,
            resolver_task_id=resolver_id,
            sentence_id="yt_demo_1",
            source_id="source_x",
            source_name="Source X",
            verification_query='"Citroën" 1933',
            objective="Intégrer Source X",
            agent="browser",
        )
        assert db.task_waiting_on_sources(resolver_id) is True
    finally:
        db.close()

    info = asyncio.run(
        supervisor.run_pending_once(config, agents=("browser",), lease="agency")
    )
    assert info is not None and info["task_id"] == source_task_id

    db = _db(config)
    try:
        request = db.resolver_requests(resolver_id)[0]
        assert request["status"] == "abandoned"
        assert db.task_waiting_on_sources(resolver_id) is False
        task = db.get_task(resolver_id)
        payload = __import__("json").loads(task["payload"])
        assert payload["_search_calls"] == 0
        assert payload["_source_search_calls"] == 0
        assert task["ready_at"] is not None
        # The wake is deliberately progressive: one resolution per resolver tick.
        woke = supervisor.wake_next_resolver(db, Mailbox(db))
        assert woke == resolver_id
        wake = [
            message
            for message in db.list_messages()
            if message["task_id"] == resolver_id and "[SOURCES READY]" in message["body"]
        ]
        assert wake, "the resolver must receive a [SOURCES READY] message"
        assert wake[0]["sender"] == "system"
        assert "abandoned" in wake[0]["body"]
    finally:
        db.close()


def test_record_result_cannot_self_validate_while_a_question_is_open(config):
    """match/partial need the answer: never record the verdict you asked about."""
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        db.create_ask(
            "ask-1",
            task_id,
            "resolver",
            "Valide ce candidat ?",
            [{"label": "Valide"}, {"label": "Refuse"}],
        )
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        blocked = asyncio.run(
            by_name["record_result"].executor(
                RecordResultParams(status="match", asset_id="a1", evidence="looks right")
            )
        )
        assert blocked.success is False
        assert "en attente" in blocked.content
        assert db.get_resolver_result(task_id) is None

        db.answer_ask("ask-1", "Valide")
        db.upsert_resolver_illustration(
            task_id,
            segment_id="yt_demo_1",
            sentence="In 1914, Belgium was invaded.",
            context="Vidéo de démonstration",
            image_url="https://example.org/chosen.jpg",
            image_context="Troupes belges",
            asset_id="a1",
        )
        db.record_resolver_review(
            task_id,
            ask_id="ask-1",
            decision="valide",
            asset_id="a1",
            image_url="https://example.org/chosen.jpg",
        )
        allowed = asyncio.run(
            by_name["record_result"].executor(
                RecordResultParams(status="match", asset_id="a1", evidence="validé")
            )
        )
        assert allowed.success is True
        assert db.get_resolver_result(task_id)["status"] == "match"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_refuses_a_similar_name(config, sources_dir):
    """`gallica_bnf` is a declared alias of `gallica`: ask for the canonical source."""
    _write_source(
        sources_dir,
        "gallica",
        enabled=True,
        notes="Bibliothèque nationale de France.",
        aliases=["gallica_bnf"],
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_bnf",
                    source_name="Gallica (BnF) — presse & photographie",
                    reason="press photos",
                    verification_query="Citroën 1933 photographie",
                    api_url="https://api.bnf.fr/",
                )
            )
        )
        assert result.success is False
        assert "déjà couverte" in result.content
        assert "gallica" in result.content
        assert "catalog_toggle" in result.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_refuses_a_source_already_requested(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        params = RequestSourceParams(
            source_id="kbr_be",
            source_name="KBR Belgium",
            reason="1914 Belgium photos",
            verification_query="Citroën 1933",
            api_url="https://api.kbr.be/",
        )
        first = asyncio.run(by_name["request_source"].executor(params))
        assert first.success is True
        second = asyncio.run(by_name["request_source"].executor(params))
        assert second.success is False
        assert "déjà demandée" in second.content
        assert len(db.resolver_requests(task_id)) == 1
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_is_refused_while_onboarding_is_frozen(config):
    """Quota freeze: the resolver abstains instead of queueing a new source."""
    config.dev.sources_freeze = True
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}
        result = asyncio.run(
            by_name["request_source"].executor(
                RequestSourceParams(
                    source_id="kbr_be",
                    source_name="KBR Belgium",
                    reason="1914 Belgium photos",
                    verification_query="Citroën 1933",
                    api_url="https://api.kbr.be/",
                )
            )
        )
        assert result.success is False
        assert "gelé" in result.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_context_and_transcript_tools(config):
    """The resolver can widen the context and search the full transcript."""
    db = _db(config)
    try:
        entries = [
            {
                "id": f"yt_ctx_{i}",
                "text": "Le pétrole de Pechelbronn." if i == 2 else f"Phrase {i}.",
                "start_s": float(i * 10),
                "end_s": float(i * 10 + 8),
                "video": {"id": "ctx", "title": "La France et le pétrole"},
                "claim": {},
            }
            for i in range(6)
        ]
        db.upsert_resolver_corpus(entries)
        db.upsert_video_context(
            "ctx",
            title="La France et le pétrole",
            duration_s=60,
            summary="Le pétrole français oublié.",
            outline=[{"start_s": 0, "end_s": 60, "title": "Le gisement", "summary": ""}],
            meta={"period": "1920", "places": ["Alsace"], "entities": ["Pechelbronn"]},
            model="fake",
        )
        task_id = db.enqueue_task(
            "resolver",
            "illustrate the sentence",
            payload={
                "kind": "resolver",
                "segment_id": "yt_ctx_2",
                "corpus": entries[2],
            },
        )
        db.set_task_status(task_id, "running", agent="resolver")

        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = asyncio.run(provider.__aenter__())
        by_name = {tool.name: tool for tool in tools}

        context = asyncio.run(
            by_name["video_context"].executor(VideoContextParams(before=1, after=1))
        )
        assert context.success is True
        assert "Résumé : Le pétrole français oublié." in context.content
        assert "← phrase" in context.content

        found = asyncio.run(
            by_name["search_transcript"].executor(
                SearchTranscriptParams(query="Pechelbronn")
            )
        )
        assert found.success is True
        assert "yt_ctx_2" not in found.content  # compact display, not the raw id
        assert "Pechelbronn" in found.content

        window = asyncio.run(
            by_name["read_transcript"].executor(
                ReadTranscriptParams(start_s=10, end_s=20)
            )
        )
        assert window.success is True
        assert "Phrase 1." in window.content
        assert "Pechelbronn" in window.content

        catalog = asyncio.run(by_name["catalog_inventory"].executor(EmptyParams()))
        assert catalog.success is True
        assert "gallica" in catalog.content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def _png_bytes() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1, 1), (0, 0, 0)).save(out, format="PNG")
    return out.getvalue()


def _fake_image_check(url: str, **kwargs):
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


def test_record_illustration_records_a_provisional_image_then_result(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-photo", "https://example.org/photo.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        params = RecordIllustrationParams(
            image_url="https://example.org/photo.jpg#frag",
            sentence="In 1914, Belgium was invaded.",
            context="Vidéo de démonstration",
            image_context="Troupes belges traversant une place",
            status="partial",
            asset_id="asset-photo",
            page_url="https://example.org/notice",
            source_id="wikimedia",
            evidence="Domaine public, 1914",
        )
        result = asyncio.run(tools["record_illustration"].executor(params))
        assert result.success is True
        assert isinstance(result.content, list) and len(result.content) == 2
        stored = db.get_resolver_illustration_for_task(task_id)
        assert stored["image_url"] == "https://example.org/photo.jpg"
        assert stored["sentence"] == params.sentence
        assert stored["image_context"] == params.image_context
        assert stored["quality"] == []
        # The illustration is provisional: no verdict before the operator.
        assert db.get_resolver_result(task_id) is None
        db.record_resolver_review(
            task_id,
            ask_id="ask-photo",
            decision="valide",
            asset_id="asset-photo",
            image_url=stored["image_url"],
        )
        verdict = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(
                    status="partial", asset_id="asset-photo", evidence="validé"
                )
            )
        )
        assert verdict.success is True
        assert db.get_resolver_result(task_id)["status"] == "partial"
        assert db.get_resolver_result(task_id)["asset_id"] == "asset-photo"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_illustration_refuses_a_reused_image(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        first = _seed_task(db, config)
        second = db.enqueue_task(
            "resolver",
            "another sentence",
            payload={"kind": "resolver", "segment_id": "yt_demo_1"},
        )
        db.set_task_status(second, "running", agent="resolver")
        for task_id, asset in ((first, "asset-a"), (second, "asset-b")):
            provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
            _seed_asset(provider, asset, "https://example.org/same.jpg")
            tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
            params = RecordIllustrationParams(
                image_url="https://example.org/same.jpg",
                sentence=f"sentence {task_id}",
                context="contexte",
                image_context="même image",
                asset_id=asset,
            )
            result = asyncio.run(tools["record_illustration"].executor(params))
            if task_id == first:
                assert result.success is True
            else:
                assert result.success is False
                assert "déjà utilisée" in result.content
            asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_result_match_requires_an_illustration(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="a1", evidence="ok")
            )
        )
        assert result.success is False
        assert "record_illustration" in result.content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_illustration_refusal_carries_the_reason(config, monkeypatch):
    async def fake(url, **kwargs):
        return {
            "ok": False,
            "image_url": url,
            "final_url": url,
            "content_type": "text/html",
            "image_format": None,
            "width": None,
            "height": None,
            "image_bytes": 60,
            "hard_failures": ["le lien ne renvoie pas une image"],
            "warnings": [],
            "preview": None,
        }

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-page", "https://example.org/notice")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/notice",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="une page",
                    asset_id="asset-page",
                )
            )
        )
        assert result.success is False
        assert "ne renvoie pas une image" in result.content
        assert db.get_resolver_illustration_for_task(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_no_match_clears_a_provisional_illustration(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-photo", "https://example.org/photo.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        recorded = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/photo.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="troupes",
                    asset_id="asset-photo",
                )
            )
        )
        assert recorded.success is True
        assert db.get_resolver_illustration_for_task(task_id) is not None
        result = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="no_match", evidence="finalement non")
            )
        )
        assert result.success is True
        assert db.get_resolver_illustration_for_task(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_pending_operator_question_writes_nothing(config):
    """A validation guard is not an image: it must leave the database untouched."""
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        db.create_ask(
            "pending-1",
            task_id,
            "resolver",
            "Valide ?",
            [{"label": "Oui"}, {"label": "Non"}],
        )
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-photo", "https://example.org/photo.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/photo.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="troupes",
                    asset_id="asset-photo",
                )
            )
        )
        assert result.success is False
        assert "en attente" in result.content
        assert db.get_resolver_illustration_for_task(task_id) is None
        assert db.get_resolver_result(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def _write_source(
    sources_dir,
    source_id: str,
    *,
    enabled: bool,
    notes: str,
    tags: list[str] | None = None,
    aliases: list[str] | None = None,
    profile_of: str | None = None,
) -> None:
    descriptor = {
        "id": source_id,
        "name": source_id.title(),
        "protocol": "rest",
        "base_url": f"https://{source_id}.example.invalid/api",
        "auth": "none",
        "enabled": enabled,
        "notes": notes,
        "tags": tags or [],
        "seeds": ["test seed"],
    }
    if aliases:
        descriptor["aliases"] = aliases
    if profile_of:
        descriptor["profile_of"] = profile_of
    (sources_dir / f"{source_id}.yaml").write_text(
        yaml.safe_dump(descriptor),
        encoding="utf-8",
    )


def test_catalog_toggle_flips_the_session_perimeter(config, sources_dir):
    _write_source(
        sources_dir,
        "local",
        enabled=False,
        notes="Fonds local désactivé pour raison de licence.",
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        inventory = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        assert inventory.success is True
        assert "global=activée" in inventory.content
        assert "global=désactivée" in inventory.content
        # New default: nothing is selected until the resolver chooses.
        assert "recherche=non" in inventory.content
        assert "périmètre de recherche : 0" in inventory.content
        assert "contexte: Bibliothèque nationale de France" in inventory.content
        assert "contexte: Fonds local désactivé" in inventory.content

        blocked = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["local"]))
        )
        assert blocked.success is False
        assert "désactivée globalement" in blocked.content

        on = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        assert on.success is True
        assert "activée(s) : gallica" in on.content
        assert "1/1" in on.content

        off = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        assert off.success is True
        assert "désactivée(s) : gallica" in off.content
        assert "0/1" in off.content

        empty = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="1900"))
        )
        assert empty.success is False
        assert "aucune source sélectionnée" in empty.content

        again = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        assert again.success is True
        assert "1/1" in again.content

        listed = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        assert "recherche=oui" in listed.content
    finally:
        db.close()


def test_catalog_toggle_flips_several_sources_and_search_uses_the_perimeter(
    config, sources_dir, monkeypatch
):
    _write_source(sources_dir, "other", enabled=True, notes="Autre fonds.")
    seen: list[list[str] | None] = []

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        seen.append(source_ids)
        return SearchReport(assets=[], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        both_on = asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica", "other"])
            )
        )
        assert both_on.success is True
        assert "activée(s) : gallica, other" in both_on.content
        assert "2/2" in both_on.content

        asyncio.run(tools["catalog_search"].executor(CatalogSearchParams(query="1900")))
        assert sorted(seen[-1] or []) == ["gallica", "other"]

        one_off = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        assert "désactivée(s) : gallica" in one_off.content
        assert "1/2" in one_off.content
        asyncio.run(tools["catalog_search"].executor(CatalogSearchParams(query="1900")))
        assert seen[-1] == ["other"]

        empty = asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["other"]))
        )
        assert "0/2" in empty.content
        asyncio.run(tools["catalog_search"].executor(CatalogSearchParams(query="1900")))
        assert seen[-1] == ["other"]  # empty perimeter never reaches the engine
    finally:
        db.close()


def test_catalog_search_has_no_source_switch():
    assert "source_ids" not in CatalogSearchParams.model_fields
    assert "source_ids" in CatalogToggleParams.model_fields


def _seed_corpus_task_with_context(db: Database, config) -> int:
    db.upsert_video_context(
        "demo-car",
        title="Démo automobile",
        duration_s=60.0,
        summary="Une entreprise française redoute une prise de contrôle étrangère.",
        meta={"entities": ["Citroën", "Lazard", "SOVAC", "Michelin"]},
    )
    db.upsert_resolver_corpus(
        [
            {
                "id": "yt_demo-car_64",
                "text": "En 1930, l'entreprise rachète ses engagements.",
                "start_s": 50.0,
                "end_s": 58.0,
                "video": {"id": "demo-car", "title": "Démo automobile"},
            },
            {
                "id": "yt_demo-car_65",
                "text": (
                    "Et dans le cas d'une prise de contrôle par un groupe "
                    "étranger, cela pourrait servir de cheval de Troie."
                ),
                "start_s": 59.0,
                "end_s": 60.0,
                "video": {"id": "demo-car", "title": "Démo automobile"},
            },
        ]
    )
    task_id = db.enqueue_task(
        "resolver",
        "illustrate the sentence",
        payload={
            "kind": "resolver",
            "segment_id": "yt_demo-car_65",
            "corpus": {
                "id": "yt_demo-car_65",
                "text": (
                    "Et dans le cas d'une prise de contrôle par un groupe "
                    "étranger, cela pourrait servir de cheval de Troie."
                ),
                "video": {"id": "demo-car", "title": "Démo automobile"},
            },
        },
    )
    db.set_task_status(task_id, "running", agent="resolver")
    return task_id


def test_search_plan_requires_new_actor_names_for_an_anonymous_actor(config):
    db = _db(config)
    try:
        task_id = _seed_corpus_task_with_context(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        missing = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=[],
                    candidate_actors=[],
                )
            )
        )
        assert missing.success is False
        assert "acteur anonyme" in missing.content

        known = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["Lazard", "SOVAC"],
                    actions=["prise de contrôle"],
                )
            )
        )
        assert known.success is False
        assert "Lazard" in known.content
        assert "SOVAC" in known.content
        assert "déjà nommé" in known.content

        too_many = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=[
                        "General Motors",
                        "Chrysler",
                        "FIAT",
                        "Opel",
                    ],
                )
            )
        )
        assert too_many.success is False
        assert "2 à 3" in too_many.content

        planned = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["General Motors", "Chrysler"],
                    actions=["prise de contrôle"],
                )
            )
        )
        assert planned.success is True
        assert "Citroën General Motors absorption" in planned.content
        assert "keywords" in planned.content
        payload = json.loads(db.get_task(task_id)["payload"])
        assert payload["_search_plan"]["candidate_actors"] == [
            "General Motors",
            "Chrysler",
        ]
    finally:
        db.close()


def test_search_plan_treats_transcript_year_as_hint_not_hard_pivot(config):
    db = _db(config)
    try:
        task_id = _seed_corpus_task_with_context(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        later = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1935,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["General Motors", "Chrysler"],
                )
            )
        )
        assert later.success is True
        assert "1930" in later.content
        assert "repère" in later.content.lower()
        payload = json.loads(db.get_task(task_id)["payload"])
        plan = payload["_search_plan"]
        assert plan["date_pivot"] == 1935
        assert plan["date_from"] == 1933
        assert plan["date_to"] == 1936

        match = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["General Motors", "Chrysler"],
                )
            )
        )
        assert match.success is True
        assert "1928-1931" in match.content
    finally:
        db.close()


def test_search_plan_shortens_target_and_keeps_actor_in_recommendations(config):
    db = _db(config)
    try:
        task_id = _seed_corpus_task_with_context(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën, Hinstin et compagnie",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["General Motors", "Chrysler"],
                    actions=["fondation", "constitution"],
                )
            )
        )
        assert result.success is True
        payload = json.loads(db.get_task(task_id)["payload"])
        plan = payload["_search_plan"]
        recommended = plan["recommended_queries"]
        assert recommended
        for query in recommended:
            assert any(
                actor.casefold() in query.casefold()
                for actor in plan["candidate_actors"]
            ), query
            assert "Citroën" in query
            assert "Hinstin" not in query
            assert "fondation" in query or "absorption" in query or any(
                action in query for action in plan["actions"]
            )
        assert any("fondation" in query for query in recommended)
    finally:
        db.close()


def test_catalog_search_enforces_the_search_plan_for_an_anonymous_actor(
    config, monkeypatch
):
    calls: list[str] = []

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        calls.append(query)
        return SearchReport(assets=[], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    db = _db(config)
    try:
        task_id = _seed_corpus_task_with_context(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )

        no_plan = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(query="Citroën Lazard absorption")
            )
        )
        assert no_plan.success is False
        assert "search_plan" in no_plan.content
        assert calls == []

        asyncio.run(
            tools["search_plan"].executor(
                SearchPlanParams(
                    date_pivot=1930,
                    target="Citroën",
                    anonymous_actors=["un groupe étranger"],
                    candidate_actors=["General Motors", "Chrysler"],
                    actions=["absorption"],
                )
            )
        )

        old_actor = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Michelin Citroën pneus contrôle",
                    date_from=1928,
                    date_to=1934,
                )
            )
        )
        assert old_actor.success is False
        assert "acteur candidat" in old_actor.content
        assert "General Motors" in old_actor.content
        assert calls == []

        wrong_window = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën General Motors absorption",
                    date_from=1930,
                    date_to=1935,
                )
            )
        )
        assert wrong_window.success is False
        assert "1928" in wrong_window.content
        assert calls == []

        planned = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query="Citroën General Motors absorption",
                    date_from=1928,
                    date_to=1930,
                )
            )
        )
        assert planned.success is True
        assert calls == ["Citroën General Motors absorption"]
        assert provider._search_calls == 1
    finally:
        db.close()


def test_catalog_search_rejects_sentence_query_without_spending_budget(
    config, monkeypatch
):
    calls: list[str] = []

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        calls.append(query)
        return SearchReport(assets=[], sources=[])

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

        rejected = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(
                    query=(
                        "Coupure de presse de 1930 sur la prise de contrôle "
                        "de Citroën par un groupe étranger et les pneus"
                    )
                )
            )
        )
        assert rejected.success is False
        assert "trop longue" in rejected.content
        assert "2 à 5 mots" in rejected.content
        assert calls == []
        assert provider._search_calls == 0

        accepted = asyncio.run(
            tools["catalog_search"].executor(
                CatalogSearchParams(query="Citroën Lazard absorption")
            )
        )
        assert accepted.success is True
        assert "recherche 1/" in accepted.content
        assert calls == ["Citroën Lazard absorption"]
    finally:
        db.close()


def test_catalog_search_budget_is_configurable(config, monkeypatch):
    calls: list[str] = []

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        calls.append(query)
        return SearchReport(assets=[], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    config.resolver.max_catalog_searches = 2
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        for number in (1, 2):
            result = asyncio.run(
                tools["catalog_search"].executor(
                    CatalogSearchParams(query=f"query {number}")
                )
            )
            assert result.success is True
            assert f"recherche {number}/2" in result.content
        blocked = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="one too many"))
        )
        assert blocked.success is False
        assert "budget de 2" in blocked.content
        assert len(calls) == 2
    finally:
        db.close()


def test_catalog_search_budget_stops_the_loop(config, monkeypatch):
    calls: list[str] = []

    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        calls.append(query)
        return SearchReport(assets=[], sources=[])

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

        for number in range(1, MAX_CATALOG_SEARCHES + 1):
            result = asyncio.run(
                tools["catalog_search"].executor(
                    CatalogSearchParams(query=f"query {number}")
                )
            )
            assert result.success is True
            assert f"recherche {number}/{MAX_CATALOG_SEARCHES}" in result.content

        blocked = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="one too many"))
        )
        assert blocked.success is False
        assert "budget" in blocked.content
        assert len(calls) == MAX_CATALOG_SEARCHES
    finally:
        db.close()


def test_bing_rss_parser_returns_results():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>Archive Citroën 1901</title>
        <link>https://example.org/archive</link>
        <description>Photographies de l'atelier et des engrenages.</description>
      </item>
      <item>
        <title>Musée des Arts et Métiers</title>
        <link>https://example.org/musee</link>
        <description>Collections industrielles.</description>
      </item>
    </channel></rss>
    """
    rows = _parse_bing_rss(xml, limit=1)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://example.org/archive"
    assert "engrenages" in rows[0]["snippet"]


def test_bing_rss_parser_rejects_garbage():
    assert _parse_bing_rss("<html>not rss</html>") == []
    assert _parse_bing_rss("<rss><channel></channel></rss>") == []


def test_record_illustration_refuses_an_image_not_seen_in_catalog(config):
    """A web result is not image provenance: the asset must come from catalog_search."""
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/web-image.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="image trouvée sur le web",
                    asset_id="asset-from-source-search",
                )
            )
        )
        assert result.success is False
        assert "provenance manquante" in result.content
        assert "source_search" in result.content
        assert db.get_resolver_illustration_for_task(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_transient_image_failure_is_not_cached(config, monkeypatch):
    """A 403 must stay retryable: the second call must not reuse the cached failure."""
    calls = {"n": 0}

    async def fake(url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "hard_failures": ["HTTP 403"], "warnings": []}
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-photo", "https://example.org/photo.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        params = RecordIllustrationParams(
            image_url="https://example.org/photo.jpg",
            sentence="In 1914, Belgium was invaded.",
            context="contexte",
            image_context="troupes",
            asset_id="asset-photo",
        )
        first = asyncio.run(tools["record_illustration"].executor(params))
        assert first.success is False
        assert "403" in first.content
        second = asyncio.run(tools["record_illustration"].executor(params))
        assert second.success is True
        assert calls["n"] == 2
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_illustration_falls_back_to_the_official_thumbnail(config, monkeypatch):
    async def fake(url, **kwargs):
        if "native" in url:
            return {"ok": False, "hard_failures": ["HTTP 403"], "warnings": []}
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(
            provider,
            "asset-photo",
            "https://example.org/native.jpg",
            "https://example.org/thumb.jpg",
        )
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/native.jpg",
                    thumbnail_url="https://example.org/thumb.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="troupes",
                    asset_id="asset-photo",
                )
            )
        )
        assert result.success is True
        stored = db.get_resolver_illustration_for_task(task_id)
        assert stored["image_url"] == "https://example.org/thumb.jpg"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_search_budget_survives_a_new_activation(config, monkeypatch):
    async def fake_search_report(self, query, source_ids=None, limit=20, **kwargs):
        return SearchReport(assets=[], sources=[])

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.Engine.search_report", fake_search_report
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        first = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(first.__aenter__())}
        asyncio.run(
            tools["catalog_toggle"].executor(CatalogToggleParams(source_ids=["gallica"]))
        )
        for number in range(2):
            result = asyncio.run(
                tools["catalog_search"].executor(
                    CatalogSearchParams(query=f"query {number}")
                )
            )
            assert result.success is True

        second = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(second.__aenter__())}
        assert second._search_calls == 2
        for number in range(MAX_CATALOG_SEARCHES - 2):
            result = asyncio.run(
                tools["catalog_search"].executor(
                    CatalogSearchParams(query=f"next {number}")
                )
            )
            assert result.success is True
        blocked = asyncio.run(
            tools["catalog_search"].executor(CatalogSearchParams(query="one too many"))
        )
        assert blocked.success is False
        assert "budget" in blocked.content
        assert second._search_calls == MAX_CATALOG_SEARCHES
    finally:
        db.close()


def test_catalog_assets_survive_a_new_activation(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        first = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        first._catalog_assets["asset-from-first-activation"] = {
            "image_url": "https://example.org/first.jpg",
            "thumbnail_url": "",
            "page_url": "https://example.org/notice/first",
            "source_id": "wikimedia",
        }
        first._save_progress()

        second = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        assert "asset-from-first-activation" in second._catalog_assets
    finally:
        db.close()


def test_source_task_closed_without_finish_source_is_failed(config, monkeypatch):
    from mnemosyne.agents import supervisor
    from mnemosyne.agents.outcome import AgentOutcome

    async def fake_browser(cfg, task, mailbox, journal, vault_get, task_id=None, max_turns=None):
        return AgentOutcome(finish="source added")

    monkeypatch.setitem(supervisor._RUNNERS, "browser", fake_browser)
    db = _db(config)
    try:
        resolver_id = db.enqueue_task("resolver", "illustrate a sentence")
        db.set_task_status(resolver_id, "running", agent="resolver")
        source_task_id, _ = create_source_mission(
            db,
            resolver_task_id=resolver_id,
            sentence_id="yt_demo_1",
            source_id="not_in_catalog",
            source_name="Missing source",
            verification_query='"Citroën" 1933',
            objective="Intégrer Missing source",
            agent="browser",
        )
    finally:
        db.close()

    asyncio.run(
        supervisor.run_pending_once(config, agents=("browser",), lease="agency")
    )

    db = _db(config)
    try:
        request = db.resolver_requests(resolver_id)[0]
        assert request["agent_task_id"] == source_task_id
        assert request["status"] == "failed"
        evidence = __import__("json").loads(request["evidence"])
        assert "finish_source" in evidence["evidence"]
        assert db.get_task(source_task_id)["outcome"] == "failed"
    finally:
        db.close()


def test_request_source_refuses_a_bypass_specialisation(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_browser",
                    source_name="Gallica via navigateur",
                    reason="contournement du 403 Cloudflare",
                    verification_query="Citroën 1933 photographie",
                    api_url="https://example.invalid/iiif",
                    specialisation=True,
                )
            )
        )
        assert result.success is False
        assert "identifiant de source refusé" in result.content
        second = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_fetch",
                    source_name="Gallica photos",
                    reason="récupération via fetch",
                    verification_query="Citroën 1933 photographie",
                    api_url="https://example.invalid/iiif",
                    specialisation=True,
                )
            )
        )
        assert second.success is False
        assert "identifiant de source refusé" in second.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_illustration_refuses_an_image_from_another_asset(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        _seed_asset(provider, "asset-b", "https://example.org/b.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/b.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="mauvais asset",
                    asset_id="asset-a",
                )
            )
        )
        assert result.success is False
        assert "ne correspond pas à l'asset" in result.content
        assert db.get_resolver_illustration_for_task(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_result_refuses_a_different_asset(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        recorded = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/a.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="bon asset",
                    asset_id="asset-a",
                )
            )
        )
        assert recorded.success is True
        bad = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-b", evidence="faux")
            )
        )
        assert bad.success is False
        assert "asset_id incohérent" in bad.content
        db.record_resolver_review(
            task_id,
            ask_id="ask-asset",
            decision="valide",
            asset_id="asset-a",
            image_url="https://example.org/a.jpg",
        )
        good = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a", evidence="ok")
            )
        )
        assert good.success is True
        assert db.get_resolver_result(task_id)["asset_id"] == "asset-a"
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_no_match_writes_no_asset_id(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/a.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="provisoire",
                    asset_id="asset-a",
                )
            )
        )
        result = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="no_match", asset_id="bogus", evidence="non")
            )
        )
        assert result.success is True
        stored = db.get_resolver_result(task_id)
        assert stored["status"] == "no_match"
        assert stored["asset_id"] is None
        assert db.get_resolver_illustration_for_task(task_id) is None
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_specialisation_is_not_blocked_by_the_similar_name_check(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_photos_v3",
                    source_name="Gallica (BnF)",
                    reason="photographies seulement, le connecteur général renvoie des livres",
                    verification_query="Citroën 1933 photographie",
                    api_url="https://example.invalid/iiif",
                    specialisation=True,
                    profile_of="gallica",
                )
            )
        )
        assert result.success is True
        assert len(db.resolver_requests(task_id)) == 1
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


@pytest.mark.asyncio
async def test_fetch_page_text_delegates_to_httpclient_and_strips_html(monkeypatch):
    seen: dict = {}

    class FakeHttpClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            seen["url"] = url
            return httpx.Response(
                200,
                text="<html><body><script>x()</script><p>Texte accessible</p></body></html>",
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr("mnemosyne.resolver.agent.HttpClient", FakeHttpClient)
    text = await _fetch_page_text("https://archives.example.org/page")
    assert "Texte accessible" in text
    assert "x()" not in text
    assert seen["url"] == "https://archives.example.org/page"


def test_web_research_is_context_only_and_budgeted(config, monkeypatch):
    async def fake_bing(query, limit=6):
        return [
            {
                "title": "Contexte industriel",
                "url": "https://example.org/contexte",
                "snippet": "Les usines de guerre en 1916.",
            }
        ]

    async def fake_page(url, max_chars=1200, *, data_path=None, **kwargs):
        return "Texte de contexte sur les munitionnettes."

    monkeypatch.setattr("mnemosyne.resolver.agent._bing_search", fake_bing)
    monkeypatch.setattr("mnemosyne.resolver.agent._fetch_page_text", fake_page)
    monkeypatch.delenv("TINYFISH_API_KEY", raising=False)
    monkeypatch.delenv("tinyfish_api_key", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("openrouter_api_key", raising=False)
    config.resolver.tinyfish_enabled = False
    config.resolver.triage_enabled = False
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        for number in range(4):
            result = asyncio.run(
                tools["web_research"].executor(
                    WebResearchParams(query=f"contexte {number}")
                )
            )
            assert result.success is True
            assert "contexte externe" in result.content
            assert "Texte seulement" in result.content
        blocked = asyncio.run(
            tools["web_research"].executor(WebResearchParams(query="trop"))
        )
        assert blocked.success is False
        assert "budget" in blocked.content
        assert provider._catalog_assets == {}
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_record_result_requires_a_validated_review(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        recorded = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/a.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="bon asset",
                    asset_id="asset-a",
                )
            )
        )
        assert recorded.success is True
        blocked = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a")
            )
        )
        assert blocked.success is False
        assert "pas été validée" in blocked.content

        db.record_resolver_review(
            task_id,
            ask_id="ask-1",
            decision="refuse",
            asset_id="asset-a",
            image_url="https://example.org/a.jpg",
        )
        refused = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a")
            )
        )
        assert refused.success is False

        db.record_resolver_review(
            task_id,
            ask_id="ask-2",
            decision="valide",
            asset_id="asset-other",
            image_url="https://example.org/a.jpg",
        )
        mismatch = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a")
            )
        )
        assert mismatch.success is False
        assert "autre asset" in mismatch.content

        db.record_resolver_review(
            task_id,
            ask_id="ask-3",
            decision="valide",
            asset_id="asset-a",
            image_url="https://example.org/a.jpg",
        )
        good = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a")
            )
        )
        assert good.success is True
    finally:
        db.close()


def test_record_illustration_refuses_a_perceptual_duplicate(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        first_task = _seed_task(db, config)
        first = ResolverToolProvider(config, Mailbox(db), task_id=first_task)
        _seed_asset(first, "asset-a", "https://example.org/a.jpg")
        first_tools = {tool.name: tool for tool in asyncio.run(first.__aenter__())}
        recorded = asyncio.run(
            first_tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/a.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="première image",
                    asset_id="asset-a",
                )
            )
        )
        assert recorded.success is True

        second_task = db.enqueue_task("resolver", "another sentence")
        db.set_task_status(second_task, "running", agent="resolver")
        second = ResolverToolProvider(config, Mailbox(db), task_id=second_task)
        _seed_asset(second, "asset-b", "https://example.org/b.jpg")
        second_tools = {tool.name: tool for tool in asyncio.run(second.__aenter__())}
        duplicate = asyncio.run(
            second_tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/b.jpg",
                    sentence="Another sentence.",
                    context="contexte",
                    image_context="même image sous une autre URL",
                    asset_id="asset-b",
                )
            )
        )
        assert duplicate.success is False
        assert "doublon perceptuel" in duplicate.content
    finally:
        db.close()


def test_normalise_source_results_dedupes_and_classifies():
    rows = [
        {
            "title": "Archives nationales — fonds photographique",
            "url": "https://www.archives-nationales.culture.gouv.fr/photo",
            "snippet": "archives",
        },
        {
            "title": "Archives nationales",
            "url": "https://archives-nationales.culture.gouv.fr/",
            "snippet": "doublon",
        },
        {
            "title": "Bibliothèque nationale de France",
            "url": "https://www.bnf.fr/fr",
            "snippet": "bibliothèque",
        },
        {
            "title": "Facebook",
            "url": "https://www.facebook.com/archive",
            "snippet": "social",
        },
    ]
    result = _normalise_source_results(rows)
    assert [row["domain"] for row in result] == [
        "archives-nationales.culture.gouv.fr",
        "bnf.fr",
    ]
    assert result[0]["kind"] == "archives"
    assert result[1]["kind"] == "bibliothèque"


def test_source_document_types_from_tags():
    assert _source_document_types(["photography", "industry"]) == ["industrie", "photo"]
    assert _source_document_types(["books"]) == ["livres"]
    assert _source_document_types(["press"]) == ["presse"]
    assert _source_document_types(["presse"]) == ["presse"]


def test_request_source_requires_an_endpoint_url(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="kbr_be",
                    source_name="KBR Belgium",
                    reason="1914 Belgium photos",
                    verification_query="Citroën 1933",
                )
            )
        )
        assert result.success is False
        assert "URL d'API" in result.content
    finally:
        db.close()


def test_inventory_shows_state_and_document_types(config, sources_dir):
    _write_source(
        sources_dir,
        "photo_fund",
        enabled=True,
        notes="Fonds photo.",
        tags=["photography", "industry"],
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        assert result.success is True
        assert "state=" in result.content
        assert "types: industrie, photo" in result.content
        assert "types de documents:" in result.content
        assert "photo (1)" in result.content
    finally:
        db.close()


def test_preview_includes_rights_metadata(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(
            provider,
            "asset-meta",
            "https://example.org/meta.jpg",
            title="André Citroën",
            year=1933,
            license="Public domain",
            rights="BnF, utilisation libre",
        )
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        from mnemosyne.resolver.agent import PreviewCandidateParams

        result = asyncio.run(
            tools["preview_candidate"].executor(
                PreviewCandidateParams(asset_id="asset-meta")
            )
        )
        assert result.success is True
        text = result.content[0] if isinstance(result.content, list) else result.content
        assert "licence=Public domain" in text
        assert "année=1933" in text
        assert "André Citroën" in text
    finally:
        db.close()


def test_dhash_is_stable_for_identical_images():
    png = _png_bytes()
    assert dhash(png) is not None
    assert hamming(dhash(png), dhash(png)) == 0


def test_request_source_rejects_image_and_social_endpoints(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        image = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="photo_host",
                    source_name="Photo host",
                    reason="photos",
                    verification_query="Citroën 1933",
                    api_url="https://example.org/photo.jpg",
                )
            )
        )
        assert image.success is False
        assert "est une image" in image.content

        social = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="photo_host",
                    source_name="Photo host",
                    reason="photos",
                    verification_query="Citroën 1933",
                    api_url="https://www.facebook.com/archive",
                )
            )
        )
        assert social.success is False
        assert "réseau social" in social.content
    finally:
        db.close()


def test_probe_source_detects_a_iiif_manifest(config, monkeypatch):
    class FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = (
            '{"@context": "http://iiif.io/api/presentation/3/context.json", '
            '"type": "Manifest", "items": []}'
        )
        content = text.encode()

        def json(self):
            import json as _json

            return _json.loads(self.text)

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def get(self, url, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(
        "mnemosyne.resolver.agent.HttpClient", lambda *args, **kwargs: FakeClient()
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        from mnemosyne.resolver.agent import ProbeSourceParams

        result = asyncio.run(
            tools["probe_source"].executor(
                ProbeSourceParams(url="https://example.org/iiif/manifest")
            )
        )
        assert result.success is True
        assert "IIIF manifest probable" in result.content
        assert '"type": "Manifest"' in result.content
    finally:
        db.close()


def test_operator_review_is_tied_to_the_image_the_operator_saw(config):
    from mnemosyne.operator import telegram
    from mnemosyne.operator.models import AskOperatorParams

    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        db.upsert_resolver_illustration(
            task_id,
            segment_id="yt_demo_1",
            sentence="In 1914, Belgium was invaded.",
            context="contexte",
            image_url="https://example.org/new.jpg",
            image_context="image courante",
            asset_id="asset-new",
        )
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        assert "ask_operator" not in {
            tool.name for tool in asyncio.run(provider.__aenter__())
        }
        result = asyncio.run(
            provider.ask_operator_tool().executor(
                AskOperatorParams(
                    question="Valide cette image ?",
                    options=[{"label": "Valide"}, {"label": "Refuse"}],
                    image_url="https://example.org/old.jpg",
                )
            )
        )
        assert result.success is True
        ask = db.pending_asks_for(task_id)[0]
        assert ask["image_url"] == "https://example.org/old.jpg"
        assert db.latest_resolver_review(task_id) is None

        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{ask['id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"
        # The next activation records the verdict tied to the image shown.
        resumed = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(resumed.__aenter__())}
        review = db.latest_resolver_review(task_id)
        assert review["decision"] == "valide"
        assert review["image_url"] == "https://example.org/old.jpg"
        assert review["asset_id"] is None
        assert len(db.list_resolver_reviews(task_id)) == 1

        verdict = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-new")
            )
        )
        assert verdict.success is False
        assert "autre image" in verdict.content
    finally:
        db.close()


def test_answered_ask_without_image_cannot_validate_a_later_illustration(
    config, monkeypatch
):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    from mnemosyne.operator import telegram
    from mnemosyne.operator.models import AskOperatorParams

    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        result = asyncio.run(
            provider.ask_operator_tool().executor(
                AskOperatorParams(
                    question="Valide l'accès à cette source ?",
                    options=[{"label": "Valide"}, {"label": "Refuse"}],
                )
            )
        )
        assert result.success is True
        ask = db.pending_asks_for(task_id)[0]
        assert ask["image_url"] is None
        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{ask['id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"

        resumed = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(resumed, "asset-b", "https://example.org/b.jpg")
        tools = {tool.name: tool for tool in asyncio.run(resumed.__aenter__())}
        assert db.latest_resolver_review(task_id) is None
        recorded = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/b.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="image B",
                    asset_id="asset-b",
                )
            )
        )
        assert recorded.success is True
        verdict = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-b")
            )
        )
        assert verdict.success is False
        assert "pas été validée" in verdict.content
        assert db.list_resolver_reviews(task_id) == []
    finally:
        db.close()


def test_image_bound_answer_validates_that_image_after_resume(config, monkeypatch):
    async def fake(url, **kwargs):
        return _fake_image_check(url)

    monkeypatch.setattr("mnemosyne.resolver.agent.inspect_image", fake)
    from mnemosyne.operator import telegram
    from mnemosyne.operator.models import AskOperatorParams

    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        _seed_asset(provider, "asset-a", "https://example.org/a.jpg")
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        recorded = asyncio.run(
            tools["record_illustration"].executor(
                RecordIllustrationParams(
                    image_url="https://example.org/a.jpg",
                    sentence="In 1914, Belgium was invaded.",
                    context="contexte",
                    image_context="image A",
                    asset_id="asset-a",
                )
            )
        )
        assert recorded.success is True
        asked = asyncio.run(
            provider.ask_operator_tool().executor(
                AskOperatorParams(
                    question="Valide cette image ?",
                    options=[{"label": "Valide"}, {"label": "Refuse"}],
                    image_url="https://example.org/a.jpg",
                )
            )
        )
        assert asked.success is True
        ask = db.pending_asks_for(task_id)[0]
        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{ask['id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"

        resumed = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(resumed.__aenter__())}
        review = db.latest_resolver_review(task_id)
        assert review["decision"] == "valide"
        assert review["asset_id"] == "asset-a"
        assert review["image_url"] == "https://example.org/a.jpg"
        verdict = asyncio.run(
            tools["record_result"].executor(
                RecordResultParams(status="match", asset_id="asset-a")
            )
        )
        assert verdict.success is True
        assert db.get_resolver_result(task_id)["status"] == "match"
    finally:
        db.close()


def test_resolver_ask_operator_is_a_finish_tool(config):
    from mnemosyne.operator.models import AskOperatorParams

    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        ordinary = {tool.name for tool in asyncio.run(provider.__aenter__())}
        assert "ask_operator" not in ordinary
        tool = provider.ask_operator_tool()
        assert tool.name == "ask_operator"
        assert tool.parameters is AskOperatorParams
    finally:
        db.close()


def test_calling_ask_operator_parks_the_task_and_frees_the_next_task(config):
    from mnemosyne.operator import telegram
    from mnemosyne.operator.models import AskOperatorParams

    db = _db(config)
    try:
        parked_task = _seed_task(db, config)
        other_task = db.enqueue_task("resolver", "illustrate another sentence")
        db.set_task_status(other_task, "running", agent="resolver")
        provider = ResolverToolProvider(config, Mailbox(db), task_id=parked_task)
        result = asyncio.run(
            provider.ask_operator_tool().executor(
                AskOperatorParams(
                    question="Valide ce candidat ?",
                    options=[{"label": "Valide"}, {"label": "Refuse"}],
                )
            )
        )
        assert result.success is True
        assert "question enregistrée" in result.content
        assert "session en pause" in result.content
        pending = db.pending_asks_for(parked_task)
        assert len(pending) == 1
        assert "ask_operator" not in {
            tool.name for tool in asyncio.run(provider.__aenter__())
        }

        nxt = db.next_task(agents=("resolver",))
        assert nxt is not None and nxt["id"] == other_task

        order = telegram.handle_update(
            db,
            "resolver",
            {
                "callback_query": {
                    "id": "cb1",
                    "data": f"q:{pending[0]['id']}:0",
                    "message": {"chat": {"id": 42}},
                }
            },
        )
        assert order["kind"] == "answered"
        nxt = db.next_task(agents=("resolver",))
        assert nxt is not None and nxt["id"] == parked_task
    finally:
        db.close()


class _FakeTriageClient:
    def __init__(self, *args, **kwargs):
        pass

    async def decide(self, *, state, questions):
        import json

        from mnemosyne.resolver.decision import DecisionResult

        leads = json.loads(state[1].split("\n", 1)[1])
        by_id = {item["id"]: item for item in leads}
        strict = "Deuxième passe stricte" in next(iter(questions.values()))[
            "instructions"
        ]
        answers = {}
        for key in questions:
            index = int(key[1:].split("__", 1)[0])
            title = by_id[f"c{index}"]["title"].lower()
            if "blog" in title:
                probability = 0.05
            elif "archives" in title:
                probability = 0.90
            else:
                probability = 0.80 if strict else 0.50
            answers[key] = {"type": "noul", "noul": probability}
        return DecisionResult(
            answers=answers, model="fake-decider", usage={}, latency_s=0.0
        )


def _tiny_source_rows():
    return [
        {
            "title": "Archives nationales — fonds photographique",
            "url": "https://archives-nationales.culture.gouv.fr/photo",
            "snippet": "archives",
            "site_name": "archives-nationales.culture.gouv.fr",
        },
        {
            "title": "Blog photo",
            "url": "https://blog.example.org/citroen",
            "snippet": "blog",
            "site_name": "blog.example.org",
        },
        {
            "title": "Musée de l'automobile",
            "url": "https://musee.example.org/collection",
            "snippet": "musée",
            "site_name": "musee.example.org",
        },
    ]


def test_source_search_uses_tinyfish_and_decision_triage(config, monkeypatch):
    async def fake_tiny(query, **kwargs):
        return _tiny_source_rows()

    async def fake_bing(query, limit=6):
        raise AssertionError("Bing must not be called when TinySearch works")

    monkeypatch.setenv("TINYFISH_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter")
    monkeypatch.setattr("mnemosyne.resolver.agent.tiny_search", fake_tiny)
    monkeypatch.setattr("mnemosyne.resolver.agent._bing_search", fake_bing)
    monkeypatch.setattr("mnemosyne.resolver.agent.DecisionClient", _FakeTriageClient)
    config.resolver.triage_min_keep = 0
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["source_search"].executor(
                SourceSearchParams(query="Citroën 1933 photographies")
            )
        )
        assert result.success is True
        assert "TinySearch" in result.content
        assert "Triage : 2/3 retenues" in result.content
        assert "Archives nationales" in result.content
        assert "Blog photo" not in result.content
        assert "Écartées par le triage" in result.content
        assert "reformule avec « archives »" in result.content
        assert provider._source_search_calls == 1
    finally:
        db.close()


def test_source_search_falls_back_to_bing_when_tinyfish_fails(config, monkeypatch):
    async def fake_tiny(query, **kwargs):
        raise RuntimeError("quota")

    async def fake_bing(query, limit=6):
        return [
            {
                "title": "Archives de la ville",
                "url": "https://archives.example.org/photo",
                "snippet": "fonds photo",
            }
        ]

    monkeypatch.setenv("TINYFISH_API_KEY", "test-key")
    monkeypatch.setattr("mnemosyne.resolver.agent.tiny_search", fake_tiny)
    monkeypatch.setattr("mnemosyne.resolver.agent._bing_search", fake_bing)
    config.resolver.triage_enabled = False
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["source_search"].executor(SourceSearchParams(query="fonds photo"))
        )
        assert result.success is True
        assert "Bing" in result.content
        assert "TinySearch indisponible" in result.content
        assert "Archives de la ville" in result.content
    finally:
        db.close()


def test_web_research_uses_tinyfetch_markdown(config, monkeypatch):
    from mnemosyne.websearch import FetchedPage

    async def fake_tiny(query, **kwargs):
        return [
            {
                "title": "Les munitionnettes",
                "url": "https://histoire.example.org/munitionnettes",
                "snippet": "court extrait",
                "site_name": "histoire.example.org",
            }
        ]

    async def fake_fetch(urls, **kwargs):
        return {
            urls[0]: FetchedPage(
                url=urls[0],
                final_url=urls[0],
                title="Les munitionnettes",
                description="",
                text="Texte long sur les munitionnettes en 1916.",
            )
        }

    async def forbidden(url, max_chars=1200, *, data_path=None):
        raise AssertionError("plain fetch must not be called when TinyFetch works")

    monkeypatch.setenv("TINYFISH_API_KEY", "test-key")
    monkeypatch.setattr("mnemosyne.resolver.agent.tiny_search", fake_tiny)
    monkeypatch.setattr("mnemosyne.resolver.agent.tiny_fetch", fake_fetch)
    monkeypatch.setattr("mnemosyne.resolver.agent._fetch_page_text", forbidden)
    config.resolver.triage_enabled = False
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["web_research"].executor(
                WebResearchParams(query="munitionnettes 1916")
            )
        )
        assert result.success is True
        assert "Texte long sur les munitionnettes" in result.content
    finally:
        db.close()


def test_source_search_keeps_raw_leads_when_triage_fails(config, monkeypatch):
    async def fake_tiny(query, **kwargs):
        return _tiny_source_rows()

    class BrokenDecisionClient:
        def __init__(self, *args, **kwargs):
            pass

        async def decide(self, **kwargs):
            raise RuntimeError("decider down")

    monkeypatch.setenv("TINYFISH_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter")
    monkeypatch.setattr("mnemosyne.resolver.agent.tiny_search", fake_tiny)
    monkeypatch.setattr(
        "mnemosyne.resolver.agent.DecisionClient", BrokenDecisionClient
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["source_search"].executor(
                SourceSearchParams(query="Citroën 1933 photographies")
            )
        )
        assert result.success is True
        assert "triage indisponible" in result.content
        assert "Archives nationales" in result.content
        assert "Blog photo" in result.content
    finally:
        db.close()


def test_wait_for_sources_fails_without_a_pending_request(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        result = asyncio.run(
            provider.wait_for_sources_tool().executor(WaitForSourcesParams())
        )
        assert result.success is False
        assert "aucune source" in result.content
    finally:
        db.close()


def test_request_source_refuses_terminal_same_id_even_with_specialisation(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        params = RequestSourceParams(
            source_id="source_done",
            source_name="Source done",
            reason="first request",
            verification_query="Citroën 1933",
            api_url="https://example.invalid/api",
        )
        first = asyncio.run(tools["request_source"].executor(params))
        assert first.success is True
        mission = db.resolver_requests(task_id)[0]["agent_task_id"]
        record_mission_outcome(
            db,
            mission,
            outcome="abandoned",
            summary="impasse",
            evidence="aucun endpoint exploitable",
        )
        db.set_task_status(mission, "done", agent="coder")

        second = asyncio.run(
            tools["request_source"].executor(
                params.model_copy(update={"specialisation": True})
            )
        )
        assert second.success is False
        assert "déjà une mission" in second.content
        assert "Ne recrée pas" in second.content
        assert len(db.resolver_requests(task_id)) == 1
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_params_require_verification_query():
    with pytest.raises(ValidationError):
        RequestSourceParams(
            source_id="kbr_be",
            source_name="KBR Belgium",
            reason="1914 Belgium photos",
            api_url="https://api.kbr.be/",
        )
    with pytest.raises(ValidationError):
        RequestSourceParams(
            source_id="kbr_be",
            source_name="KBR Belgium",
            reason="1914 Belgium photos",
            verification_query="ab",
            api_url="https://api.kbr.be/",
        )


def test_request_source_requires_profile_of_for_existing_profile_prefix(
    config, sources_dir
):
    _write_source(
        sources_dir,
        "gallica_presse",
        enabled=True,
        notes="Presse Gallica.",
        profile_of="gallica",
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_presse_contenu",
                    source_name="Gallica presse contenu",
                    reason="contenu éditorial",
                    verification_query="Citroën 1933 contenu",
                    api_url="https://gallica.bnf.fr/SRU",
                )
            )
        )
        assert result.success is False
        assert "gallica_presse" in result.content
        assert "profile_of" in result.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_accepts_declared_profile_and_persists_contract(
    config, sources_dir
):
    _write_source(
        sources_dir,
        "gallica_presse",
        enabled=True,
        notes="Presse Gallica.",
        profile_of="gallica",
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_presse_contenu",
                    source_name="Gallica presse contenu",
                    reason="contenu éditorial distinct de la presse générique",
                    verification_query='"Citroën" 1933 contenu',
                    api_url="https://gallica.bnf.fr/SRU",
                    specialisation=True,
                    profile_of="gallica_presse",
                )
            )
        )
        assert result.success is True
        requests = db.resolver_requests(task_id)
        assert len(requests) == 1
        request = requests[0]
        assert request["source_id"] == "gallica_presse_contenu"
        assert request["profile_of"] == "gallica_presse"
        assert request["verification_query"] == '"Citroën" 1933 contenu'
        mission = db.get_task(request["agent_task_id"])
        assert mission is not None
        payload = json.loads(mission["payload"])
        assert payload["source_id"] == "gallica_presse_contenu"
        assert payload["profile_of"] == "gallica_presse"
        assert payload["verification_query"] == '"Citroën" 1933 contenu'
        assert '"Citroën" 1933 contenu' in mission["objective"]
        assert "gallica_presse" in mission["objective"]
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_catalog_inventory_exposes_identity_health_flags_and_request_status(
    config, sources_dir, monkeypatch, tmp_path
):
    _write_source(
        sources_dir,
        "gallica",
        enabled=True,
        notes="Bibliothèque nationale de France.",
        aliases=["gallica_bnf"],
    )
    _write_source(
        sources_dir,
        "gallica_presse",
        enabled=True,
        notes="Presse Gallica.",
        profile_of="gallica",
    )
    flags = tmp_path / "flags.json"
    flags.write_text(
        json.dumps({"gallica": {"reason": "maintenance", "temporary": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(flags))
    db = _db(config)
    try:
        Catalog(config.sources_path, db).sync()
        db.record_source_failure("gallica_presse", "HTTP 503 upstream", threshold=1)
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        created = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="gallica_presse_contenu",
                    source_name="Gallica presse contenu",
                    reason="contenu éditorial",
                    verification_query="Citroën 1933 contenu",
                    api_url="https://gallica.bnf.fr/SRU",
                    specialisation=True,
                    profile_of="gallica_presse",
                )
            )
        )
        assert created.success is True
        request = db.resolver_requests(task_id)[0]
        record_mission_outcome(
            db,
            int(request["agent_task_id"]),
            outcome="added",
            summary="source ajoutée",
            evidence="1 asset vérifié",
            pr_url="https://github.com/o/r/pull/9",
            verification={"query": "Citroën 1933 contenu", "assets": 1},
        )
        inventory = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        content = inventory.content
        assert "canonical_id=gallica" in content
        assert "aliases=gallica_bnf" in content
        assert "profile_of=gallica" in content
        assert "root_id=gallica" in content
        assert "state=degraded" in content
        assert "failure_count=1" in content
        assert "last_error=HTTP 503 upstream" in content
        assert "temporary_flag=maintenance" in content
        presse_line = next(
            line
            for line in content.splitlines()
            if line.startswith("- gallica_presse —")
        )
        assert "global=activée" in presse_line
        assert "profile_of=gallica" in presse_line
        assert "temporary_flag" not in presse_line
        assert "status=pr_open" in content
        assert "evidence=" in content
        assert "1 asset vérifié" in content
        assert "pr_url=https://github.com/o/r/pull/9" in content
        assert "pr_state=open" in content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_wait_for_sources_reads_only_open_and_pr_open(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        mission_id, request_id = create_source_mission(
            db,
            resolver_task_id=task_id,
            sentence_id="yt_demo_1",
            source_id="wait_source",
            source_name="Wait source",
            verification_query="Citroën 1933",
            objective="Intégrer Wait source",
        )
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        open_result = asyncio.run(
            provider.wait_for_sources_tool().executor(WaitForSourcesParams())
        )
        assert open_result.success is True
        assert "1 source" in open_result.content
        assert "open" in open_result.content

        record_mission_outcome(
            db,
            mission_id,
            outcome="added",
            summary="PR ouverte",
            evidence="1 asset",
            pr_url="https://github.com/o/r/pull/1",
        )
        pr_result = asyncio.run(
            provider.wait_for_sources_tool().executor(WaitForSourcesParams())
        )
        assert pr_result.success is True
        assert "pr_open" in pr_result.content

        cancel_request(db, request_id, actor="operator", reason="abandon")
        terminal_result = asyncio.run(
            provider.wait_for_sources_tool().executor(WaitForSourcesParams())
        )
        assert terminal_result.success is False
        assert "aucune source" in terminal_result.content
    finally:
        db.close()


def test_inventory_lists_atelier_source_requests(config):
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        created = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="inventory_source",
                    source_name="Inventory source",
                    reason="inventory test",
                    verification_query="Citroën 1933",
                    api_url="https://example.invalid/api",
                )
            )
        )
        assert created.success is True
        inventory = asyncio.run(tools["catalog_inventory"].executor(EmptyParams()))
        assert "Demandes de source (Atelier)" in inventory.content
        assert "inventory_source" in inventory.content
        assert "status=open" in inventory.content
        assert "une source = une mission" in inventory.content
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_request_source_refuses_alias_same_source_even_with_specialisation(
    config, sources_dir
):
    _write_source(
        sources_dir,
        "terre_blanche",
        enabled=True,
        notes="Collection Citroën.",
        aliases=["citroen_heritage"],
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}
        result = asyncio.run(
            tools["request_source"].executor(
                RequestSourceParams(
                    source_id="citroen_heritage",
                    source_name="Citroën heritage",
                    reason="same institution, new name",
                    verification_query="Citroën 1933",
                    api_url="https://example.invalid/api",
                    specialisation=True,
                )
            )
        )
        assert result.success is False
        assert "déjà" in result.content
        assert "terre_blanche" in result.content
        assert "catalog_toggle" in result.content
        assert db.resolver_requests(task_id) == []
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()


def test_catalog_toggle_resolves_declared_source_aliases(config, sources_dir):
    _write_source(
        sources_dir,
        "gallica",
        enabled=True,
        notes="Bibliothèque nationale de France.",
        aliases=["gallica_bnf"],
    )
    db = _db(config)
    try:
        task_id = _seed_task(db, config)
        provider = ResolverToolProvider(config, Mailbox(db), task_id=task_id)
        tools = {tool.name: tool for tool in asyncio.run(provider.__aenter__())}

        on = asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica_bnf"])
            )
        )
        assert on.success is True
        assert "activée(s) : gallica" in on.content
        assert "1/1" in on.content
        assert provider._source_scope == {"gallica"}

        off = asyncio.run(
            tools["catalog_toggle"].executor(
                CatalogToggleParams(source_ids=["gallica_bnf"])
            )
        )
        assert off.success is True
        assert "désactivée(s) : gallica" in off.content
        assert provider._source_scope == set()
        asyncio.run(provider.__aexit__(None, None, None))
    finally:
        db.close()
