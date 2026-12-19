"""The two Kanbans: resolver resolutions and Atelier source missions."""

from __future__ import annotations

from mnemosyne.db import Database
from mnemosyne.observatory.board import build_board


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

        mission_wait = _mission(db, "musee_x")
        db.set_task_status(mission_wait, "running", agent="browser")
        db.create_email_wait(
            mission_wait, "browser", subject_contains="accès", reason="attente accès"
        )
        mission_done = _mission(db, "archive_y")
        db.set_task_status(mission_done, "done", agent="coder", note="Source ajoutée.")

        db.create_resolver_request(
            waiting_sources,
            sentence_id="yt_v_4",
            source_id="musee_x",
            source_name="Musée X",
            agent_task_id=mission_wait,
        )
        db.create_resolver_request(
            waiting_sources,
            sentence_id="yt_v_4",
            source_id="archive_y",
            source_name="Archive Y",
            agent_task_id=mission_done,
        )
        db.complete_resolver_requests_for_agent_task(mission_done, status="done")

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
        assert cards[waiting_sources]["source_count"] == 2
        assert "mission #" in cards[waiting_sources]["waiting"][0]["detail"]
        assert "e-mail" in cards[waiting_sources]["waiting"][0]["detail"]
        assert cards[done]["outcome"] == "match"
        assert cards[done]["outcome_label"] == "Match"
        assert cards[failed]["outcome"] == "budget"
        assert cards[cancelled]["outcome"] == "cancelled"

        assert columns["done"]["summary"][0]["label"] == "Match"
        assert columns["failed"]["summary"]
    finally:
        db.close()


def test_atelier_board_groups_missions_and_resolutions(config):
    db = _db(config)
    try:
        resolution = _resolver_task(db, "Une phrase.", "yt_v_1")
        db.set_task_status(resolution, "running", agent="resolver")
        mission = _mission(db, "musee_x")
        db.set_task_status(mission, "running", agent="browser")
        db.create_resolver_request(
            resolution,
            sentence_id="yt_v_1",
            source_id="musee_x",
            source_name="Musée X",
            agent_task_id=mission,
        )

        board = build_board(db, "atelier")
        assert board["board"] == "atelier"
        assert len(board["cards"]) == 1
        card = board["cards"][0]
        assert card["task_id"] == mission
        assert card["title"] == "Source : Musee X"
        assert card["request_count"] == 1
        assert card["resolutions"][0]["task_id"] == resolution
        assert card["links"]["resolver_requests"]
        assert card["links"]["resolutions"] == [resolution]
        assert card["column"] == "running"

        # An email wait moves the mission to En attente / E-mail.
        db.create_email_wait(mission, "browser", reason="attente accès")
        board = build_board(db, "atelier")
        card = board["cards"][0]
        assert card["column"] == "waiting"
        assert card["waiting_on"] == "email"
    finally:
        db.close()


def test_done_mission_with_failed_request_is_not_source_added(config):
    db = _db(config)
    try:
        resolver = _resolver_task(db, "Une phrase.", "yt_v_1")
        mission = _mission(db, "source_absente")
        db.set_task_status(mission, "done", agent="coder", note="Mission terminée.")
        db.create_resolver_request(
            resolver,
            sentence_id="yt_v_1",
            source_id="source_absente",
            source_name="Source absente",
            agent_task_id=mission,
        )
        db.complete_resolver_requests_for_agent_task(
            mission, status="failed", note="source absente du catalogue"
        )
        board = build_board(db, "atelier")
        card = next(card for card in board["cards"] if card["task_id"] == mission)
        assert card["outcome"] != "source_added"
        assert card["outcome"] == "no_source"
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


def test_review_is_terminal_and_atelier_shows_missions_without_request(config):
    db = _db(config)
    try:
        task_id = db.enqueue_task("coder", "Mission technique sans source")
        db.set_task_status(task_id, "review", agent="coder")
        board = build_board(db, "atelier")
        card = next(card for card in board["cards"] if card["task_id"] == task_id)
        assert card["column"] == "done"
        assert card["outcome"] == "review"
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


def test_atelier_triage_first_duplicate_and_slop(config):
    db = _db(config)
    try:
        first = _mission(db, "source_x")
        duplicate = _mission(db, "source_x")
        technical = db.enqueue_task("coder", "Mission technique sans source")
        invalid = _mission(db, "gallica_browser")
        alias_first = _mission(db, "la_contemporaine")
        alias_duplicate = _mission(db, "la_contemporaine_argonnaute")

        board = build_board(db, "atelier")
        cards = {card["task_id"]: card for card in board["cards"]}

        assert cards[first]["triage"] == "first"
        assert cards[duplicate]["triage"] == "duplicate"
        assert "déjà demandée" in cards[duplicate]["triage_reason"]
        assert cards[technical]["triage"] == "slop"
        assert cards[invalid]["triage"] == "slop"
        assert cards[alias_first]["triage"] == "first"
        assert cards[alias_duplicate]["triage"] == "duplicate"
    finally:
        db.close()
