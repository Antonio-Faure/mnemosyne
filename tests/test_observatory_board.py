"""The two Kanbans: resolver resolutions and Atelier source missions."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from mnemosyne.db import Database
from mnemosyne.observatory.board import build_board
from mnemosyne.resolver.source_requests import (
    create_source_mission,
    record_mission_outcome,
    refresh_pr_states,
)


def _db(config) -> Database:
    return Database(config.db_file())


def _resolver_task(db: Database, text: str, segment: str) -> int:
    return db.enqueue_task(
        "resolver",
        f"Phrase : {text}\nSegment : {segment}",
        payload={
            "kind": "resolver",
            "segment_id": segment,
            "corpus": {
                "id": segment,
                "text": text,
                "start_s": 12.0,
                "video": {"id": "video", "title": "Vidéo"},
            },
        },
    )


def _mission(db: Database, source: str) -> int:
    return db.enqueue_task(
        "browser",
        f"Source {source}",
        payload={
            "kind": "resolver_source",
            "source_id": source,
            "source_name": source.replace("_", " ").title(),
        },
    )


def _source_mission(
    db: Database,
    resolver: int,
    source_id: str,
    *,
    agent: str = "coder",
) -> tuple[int, int]:
    return create_source_mission(
        db,
        resolver_task_id=resolver,
        sentence_id="yt_v_1",
        source_id=source_id,
        source_name=source_id.replace("_", " ").title(),
        verification_query='"Citroën" 1933',
        reason="photos d'usine en 1933",
        agent=agent,
        objective=f"Intégrer {source_id}",
    )


def test_resolver_board_columns_outcomes_and_dependencies(config):
    db = _db(config)
    try:
        queued = _resolver_task(db, "Une phrase en file.", "yt_v_1")
        running = _resolver_task(db, "Une phrase active.", "yt_v_2")
        db.set_task_status(running, "running", agent="resolver")
        waiting_operator = _resolver_task(db, "Une phrase qui attend.", "yt_v_3")
        db.set_task_status(waiting_operator, "running", agent="resolver")
        db.create_ask(
            "ask1", waiting_operator, "resolver", "Quelle image ?",
            [{"label": "A"}, {"label": "B"}],
        )
        waiting_sources = _resolver_task(db, "Une phrase sans source.", "yt_v_4")
        db.set_task_status(waiting_sources, "running", agent="resolver")
        mission_wait, _ = _source_mission(
            db, waiting_sources, "musee_x", agent="browser"
        )
        db.set_task_status(mission_wait, "running", agent="browser")
        db.create_email_wait(
            mission_wait, "browser", subject_contains="accès", reason="attente accès"
        )

        done = _resolver_task(db, "Une phrase trouvée.", "yt_v_5")
        db.set_task_status(done, "done", agent="resolver")
        db.record_resolver_result(
            done, segment_id="yt_v_5", status="match", asset_id="a1", evidence="ok"
        )
        failed = _resolver_task(db, "Une phrase en échec.", "yt_v_6")
        db.set_task_status(failed, "failed", agent="resolver", note="quota 429")
        cancelled = _resolver_task(db, "Une phrase annulée.", "yt_v_7")
        db.set_task_status(cancelled, "cancelled", agent="resolver")

        board = build_board(db, "resolver")
        columns = {column["id"]: column for column in board["columns"]}
        cards = {card["task_id"]: card for card in board["cards"]}

        assert columns["queued"]["count"] == 1
        assert columns["running"]["count"] == 1
        assert columns["waiting"]["count"] == 2
        assert columns["done"]["count"] == 1
        assert columns["failed"]["count"] == 2

        assert cards[queued]["column"] == "queued"
        assert cards[waiting_operator]["waiting_on"] == "operator"
        assert cards[waiting_sources]["waiting_on"] == "sources"
        assert cards[waiting_sources]["source_count"] == 1
        assert "mission #" in cards[waiting_sources]["waiting"][0]["detail"]
        assert "e-mail" in cards[waiting_sources]["waiting"][0]["detail"]
        assert cards[done]["outcome"] == "match"
        assert cards[done]["outcome_label"] == "Match"
        # No text keyword classification: a failed resolution is `technique`.
        assert cards[failed]["outcome"] == "technique"
        assert cards[cancelled]["outcome"] == "cancelled"

        assert columns["done"]["summary"][0]["label"] == "Match"
        assert columns["failed"]["summary"]
    finally:
        db.close()


def test_pr_open_request_is_sources_wait_with_pr_link(config):
    db = _db(config)
    try:
        resolver = _resolver_task(db, "Une phrase.", "yt_v_1")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, request_id = _source_mission(db, resolver, "source_x")
        pr_url = "https://github.com/example/mnemosyne/pull/3"
        record_mission_outcome(
            db,
            mission,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur + test",
            pr_url=pr_url,
            verification={"query": '"Citroën" 1933', "assets": 1},
        )
        db.set_task_status(mission, "done", agent="coder")

        board = build_board(db, "resolver")
        card = next(card for card in board["cards"] if card["task_id"] == resolver)
        assert card["column"] == "waiting"
        assert card["waiting_on"] == "sources"
        item = card["waiting"][0]
        assert item["type"] == "sources"
        assert item["pr_open"] is True
        assert item["pr_url"] == pr_url
        assert item["pr_state"] == "open"
        assert "PR en revue" in item["detail"]
        assert pr_url in item["detail"]
        assert card["pr_url"] == pr_url

        atelier = build_board(db, "atelier")
        mission_card = next(
            card for card in atelier["cards"] if card["task_id"] == mission
        )
        assert mission_card["outcome"] == "added"
        assert mission_card["outcome_label"] == "Source ajoutée"
        assert mission_card["pr_url"] == pr_url
        assert mission_card["pr_state"] == "open"
        assert mission_card["evidence"]["evidence"] == (
            "descripteur + connecteur + test"
        )
        assert mission_card["requests"][0]["id"] == request_id
        assert mission_card["column"] == "done"
    finally:
        db.close()


def test_terminal_source_outcomes_are_shown_from_data_not_note(config):
    db = _db(config)
    try:
        for outcome in ("cancelled", "refused", "no_access", "abandoned"):
            resolver = _resolver_task(
                db, f"Une phrase {outcome}.", f"yt_{outcome}"
            )
            mission, request_id = _source_mission(
                db, resolver, f"source_{outcome}"
            )
            record_mission_outcome(
                db,
                mission,
                outcome=outcome,
                summary=f"issue {outcome}",
                evidence=f"preuve {outcome}",
            )
            # The free-text note claims the opposite; the board must ignore it.
            db.set_task_status(
                mission, "done", agent="coder", note="Source ajoutée, PR mergée"
            )

        board = build_board(db, "atelier")
        by_source = {card["source_id"]: card for card in board["cards"]}
        expected = {
            "source_cancelled": ("cancelled", "Annulé"),
            "source_refused": ("refused", "Refusée"),
            "source_no_access": ("no_access", "Sans accès"),
            "source_abandoned": ("abandoned", "Abandonnée"),
        }
        for source_id, (outcome, label) in expected.items():
            card = by_source[source_id]
            assert card["outcome"] == outcome
            assert card["outcome_label"] == label
            assert card["pr_url"] is None
            assert card["requests"][0]["status"] == outcome
            assert card["column"] == "done"
        assert all("triage" not in card for card in board["cards"])
    finally:
        db.close()


def test_archived_missions_are_hidden_from_the_atelier_board(config):
    db = _db(config)
    try:
        mission = _mission(db, "vieille_mission")
        db.set_task_status(mission, "failed", agent="coder", note="quota 429")
        before = build_board(db, "atelier")
        assert next(c for c in before["columns"] if c["id"] == "failed")["count"] == 1

        db.set_task_status(mission, "archived", agent="coder")
        after = build_board(db, "atelier")
        assert all(card["task_id"] != mission for card in after["cards"])
        assert next(c for c in after["columns"] if c["id"] == "failed")["count"] == 0
    finally:
        db.close()


def test_warmup_browser_sessions_are_hidden_from_the_atelier_board(config):
    db = _db(config)
    try:
        mission = _mission(db, "source_x")
        db.set_task_status(mission, "done", agent="coder")
        warmup = db.enqueue_task(
            "browser",
            "MISSION WARMUP (~5 min, lecture seule)",
            payload={"kind": "warmup"},
        )
        db.set_task_status(warmup, "done", agent="browser")

        board = build_board(db, "atelier")
        ids = {card["task_id"] for card in board["cards"]}
        assert mission in ids
        assert warmup not in ids
    finally:
        db.close()


def test_pending_mailbox_message_is_waiting_not_running(config):
    db = _db(config)
    try:
        resolver = _resolver_task(db, "Une phrase prête à reprendre.", "yt_v_1")
        db.set_task_status(resolver, "running", agent="resolver")
        db.post_message("system", "resolver", "[SOURCES READY]", resolver)
        card = next(
            card
            for card in build_board(db, "resolver")["cards"]
            if card["task_id"] == resolver
        )
        assert card["column"] == "waiting"

        mission = _mission(db, "source_x")
        db.set_task_status(mission, "running", agent="browser")
        db.post_message("system", "browser", "contexte", mission)
        mission_card = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert mission_card["column"] == "waiting"
    finally:
        db.close()


def test_operator_email_approval_wait_is_structured_without_email_body(config):
    db = _db(config)
    try:
        mission = _mission(db, "source_x")
        db.set_task_status(mission, "running", agent="browser")
        # Deliberately put email content in the question: the board must not
        # display it (nor parse free-text notes) for an email approval.
        ask_marker = db.post_message(
            "browser", "operator", "Approuver cet e-mail ?", mission
        )
        db.create_ask(
            "approval-1",
            mission,
            "browser",
            "Approuver cet e-mail ?\n\nCorps secret personne@example.org",
            [{"label": "Valide — envoyer"}, {"label": "Refuse"}],
            message_id=ask_marker,
            kind="email_approval",
            ref_type="email_send",
            ref_id="12",
            expected_hash="abc123",
        )
        wait_marker = db.post_message("browser", "email", "[EMAIL WAIT]", mission)
        db.create_email_wait(
            mission,
            "browser",
            from_address="personne@example.org",
            subject_contains="secret-objet",
            reason="attente accès " + ("x" * 180) + " SECRET_REPLY_BODY",
            marker_message_id=wait_marker,
        )
        db._conn.execute(
            "UPDATE operator_asks SET created_at = '2026-12-20T10:00:00+00:00' "
            "WHERE id = 'approval-1'"
        )
        db._conn.commit()

        card = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert card["column"] == "waiting"
        assert card["waiting_on"] == "operator"
        # Operator/email markers are structured waits, not a spurious Reprise.
        assert [item["type"] for item in card["waiting"]] == ["operator", "email"]
        operator = next(item for item in card["waiting"] if item["type"] == "operator")
        assert operator["kind"] == "email_approval"
        assert operator["ask_id"] == "approval-1"
        assert operator["status"] == "pending"
        assert operator["approval"]["send_id"] == 12
        assert "approbation" in operator["detail"].lower()
        assert "secret" not in operator["detail"].lower()
        assert "personne@example.org" not in operator["detail"]
        assert isinstance(operator["age_s"], int) and operator["age_s"] >= 0

        email_item = next(item for item in card["waiting"] if item["type"] == "email")
        assert email_item["kind"] == "email_wait"
        assert email_item["wait_id"] is not None
        assert email_item["status"] == "pending"
        assert isinstance(email_item["age_s"], int) and email_item["age_s"] >= 0
        assert email_item["created_at"]
        assert "attente accès" in email_item["detail"]
        assert len(email_item["detail"]) <= 140

        serialized = json.dumps(card, ensure_ascii=False)
        assert "personne@example.org" not in serialized
        assert "person@example.org" not in serialized
        assert "secret-objet" not in serialized
        assert "SECRET_REPLY_BODY" not in serialized
        assert "Corps secret" not in serialized
    finally:
        db.close()


def test_cancelled_task_hides_pending_waits_on_board(config):
    db = _db(config)
    try:
        mission = _mission(db, "source_x")
        db.set_task_status(mission, "running", agent="browser")
        db.create_ask(
            "approval-cancel",
            mission,
            "browser",
            "Approuver cet e-mail ?",
            [{"label": "Valide — envoyer"}, {"label": "Refuse"}],
            kind="email_approval",
            ref_type="email_send",
            ref_id="7",
            expected_hash="hash",
        )
        db.create_email_wait(
            mission,
            "browser",
            from_address="person@example.org",
            subject_contains="accès",
            reason="attente accès",
        )
        db.set_task_status(mission, "cancelled", agent="browser")

        card = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert card["status"] == "cancelled"
        assert card["column"] == "failed"
        assert card["waiting"] == []
        assert card["waiting_on"] is None
        assert card["outcome"] == "cancelled"
    finally:
        db.close()


def test_terminal_task_never_displays_stale_pending_waits(config):
    """The board is a read-only projection: legacy/orphan children don't count."""
    db = _db(config)
    try:
        mission = _mission(db, "source_stale")
        db.set_task_status(mission, "running", agent="browser")
        db.create_ask(
            "approval-stale",
            mission,
            "browser",
            "Approuver ?",
            [{"label": "Valide — envoyer"}, {"label": "Refuse"}],
            kind="email_approval",
            ref_type="email_send",
            ref_id="8",
            expected_hash="hash",
        )
        db.create_email_wait(
            mission,
            "browser",
            from_address="person@example.org",
            reason="attente",
        )
        # Simulate a legacy/inconsistent row left after cancellation without
        # going through the normal child-closing transition.
        db._conn.execute(
            "UPDATE tasks SET status = 'cancelled' WHERE id = ?", (mission,)
        )
        db._conn.commit()

        card = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert card["status"] == "cancelled"
        assert card["waiting"] == []
        assert card["waiting_on"] is None
    finally:
        db.close()


def test_legacy_text_heuristics_are_removed_from_source():
    repo = Path(__file__).resolve().parents[1]
    forbidden = (
        "source_family",
        "reconcile_resolver_requests",
        "_mission_outcome",
        "_looks_like_open_pr",
        "_triage_missions",
        "_ready_to_wake",
    )
    hits: list[str] = []
    for path in (repo / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in forbidden:
            if re.search(rf"\b{re.escape(name)}\b", text):
                hits.append(f"{path.relative_to(repo)}: {name}")
    assert hits == []
    assert not (repo / "src" / "mnemosyne" / "source_family.py").exists()
    assert not (repo / "tests" / "test_source_family.py").exists()


def test_prompts_state_the_structured_source_contract():
    repo = Path(__file__).resolve().parents[1]
    resolver = (repo / "agents" / "resolver.md").read_text(encoding="utf-8")
    method = (repo / "harness" / "skills" / "resolution-method.md").read_text(
        encoding="utf-8"
    )
    discovery = (repo / "harness" / "skills" / "source-discovery.md").read_text(
        encoding="utf-8"
    )
    coder = (repo / "agents" / "coder.md").read_text(encoding="utf-8")
    browser = (repo / "agents" / "browser.md").read_text(encoding="utf-8")

    for text in (resolver, method):
        assert "verification_query" in text
        assert "profile_of" in text
        assert "finish_source" in text
        assert "catalog_inventory" in text
        assert "catalog_search" in text
        assert "erreur" in text.lower() or "error" in text.lower()

    for text in (coder, browser):
        assert "finish_source" in text
        assert 'finish_source(outcome="' in text
        assert "finish_source(outcome=" in text
        assert "hors mission de source" in text.lower()
        assert "added" in text
        assert "abandoned" in text
        assert "PR" in text
        # No PR for a non-added outcome (abandon/refusal/coverage).
        assert "aucune pr" in text.lower() or "pas de pr" in text.lower()

    assert 'finish_source(outcome="added"' in coder
    assert "open_pr` →\n  `finish_source" in coder
    assert "pas de scraper — `finish`" not in coder
    assert '`send_message(to="coder")` + `finish`' not in browser
    assert "puis `finish` avec un bilan factuel" not in browser
    assert "`send_message(to=\"coder\")` si utile, puis sur une mission de source" in browser

    assert "source_family" not in resolver
    assert "source_family" not in method
    assert "source_family" not in discovery
    assert "`review`" not in method
    assert " en review " not in method


def test_board_card_renders_structured_pr_links():
    repo = Path(__file__).resolve().parents[1]
    text = (repo / "web" / "src" / "components" / "BoardCard.tsx").read_text(
        encoding="utf-8"
    )
    assert 'rel="noopener noreferrer"' in text
    assert 'target="_blank"' in text
    assert "mission.pr_url" in text
    assert "card.pr_url" in text
    assert "item.pr_url" in text
    assert "stopPropagation" in text


def test_board_prefers_failed_request_outcome_over_added_task(config):
    db = _db(config)
    try:
        resolver = _resolver_task(db, "Une phrase avec PR.", "yt_pr")
        db.set_task_status(resolver, "running", agent="resolver")
        mission, request_id = _source_mission(db, resolver, "source_pr")
        pr_url = "https://github.com/example/mnemosyne/pull/5"
        record_mission_outcome(
            db,
            mission,
            outcome="added",
            summary="source ajoutée",
            evidence="descripteur + connecteur + test",
            pr_url=pr_url,
            verification={"query": '"Citroën" 1933', "assets": 1},
        )
        db.set_task_status(mission, "done", agent="coder")

        before = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert before["outcome"] == "added"
        assert before["outcome_label"] == "Source ajoutée"

        async def fetch(method, url, headers):
            return {"state": "closed", "merged": False}

        armed = asyncio.run(refresh_pr_states(config, db, fetch=fetch))
        assert armed == [resolver]

        board = build_board(db, "atelier")
        card = next(card for card in board["cards"] if card["task_id"] == mission)
        assert card["outcome"] == "failed"
        assert card["outcome_label"] == "Échec"
        assert card["pr_state"] == "closed"
        assert card["requests"][0]["id"] == request_id
        assert card["requests"][0]["status"] == "failed"

        resolver_card = next(
            card
            for card in build_board(db, "resolver")["cards"]
            if card["task_id"] == resolver
        )
        assert resolver_card["missions"][0]["outcome"] == "failed"
        assert resolver_card["missions"][0]["outcome_label"] == "Échec"
    finally:
        db.close()


def test_terminal_resolver_hides_active_source_request_wait(config):
    db = _db(config)
    try:
        resolver = _resolver_task(db, "Une phrase terminée.", "yt_term")
        db.set_task_status(resolver, "running", agent="resolver")
        _source_mission(db, resolver, "source_term")
        db.set_task_status(resolver, "done", agent="resolver")
        card = next(
            card
            for card in build_board(db, "resolver")["cards"]
            if card["task_id"] == resolver
        )
        assert card["status"] == "done"
        assert card["waiting"] == []
        assert card["waiting_on"] is None
    finally:
        db.close()


def test_email_wait_item_without_reason_never_exposes_subject(config):
    db = _db(config)
    try:
        mission = _mission(db, "source_secret")
        db.set_task_status(mission, "running", agent="browser")
        db.create_email_wait(
            mission, "browser", subject_contains="SECRET_SUBJECT_CONTENT"
        )
        card = next(
            card
            for card in build_board(db, "atelier")["cards"]
            if card["task_id"] == mission
        )
        assert card["waiting_on"] == "email"
        assert "SECRET_SUBJECT_CONTENT" not in json.dumps(card, ensure_ascii=False)
        item = next(item for item in card["waiting"] if item["type"] == "email")
        assert "SECRET_SUBJECT_CONTENT" not in item["detail"]
    finally:
        db.close()
