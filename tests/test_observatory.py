"""Observatory store + API: sessions, events, replay and live stream.

No agent is launched here: the observatory only reads/writes its own tables.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from mnemosyne.db import Database
from mnemosyne.observatory import events


def test_task_becomes_a_session_with_its_creation_event(config):
    db = Database(config.db_file())
    task_id = db.enqueue_task(
        "browser", "MISSION WARMUP — test\nseconde ligne", payload={"kind": "warmup"}
    )
    session = db.get_session(f"task:{task_id}")
    assert session["family"] == "task"
    assert session["type"] == "warmup"
    assert session["title"] == "MISSION WARMUP — test"
    assert session["status"] == "pending"
    assert session["notable"] == 1
    assert [r["kind"] for r in db.list_events(f"task:{task_id}")] == [
        "session.created"
    ]
    db.close()


def test_status_changes_are_mirrored_and_terminal_closes_the_session(config):
    db = Database(config.db_file())
    task_id = db.enqueue_task("coder", "mission")
    db.set_task_status(task_id, "running", agent="coder")
    db.set_task_status(task_id, "done", note="fini")
    session = db.get_session(f"task:{task_id}")
    assert session["status"] == "done"
    assert session["ended_at"]
    rows = db.list_events(f"task:{task_id}")
    assert [r["kind"] for r in rows] == [
        "session.created",
        "task.status",
        "task.status",
    ]
    # the observatory lights ONE orchestrator link: the agent is in the payload
    assert json.loads(rows[1]["payload"])["agent"] == "coder"
    assert "agent" not in json.loads(rows[2]["payload"])
    db.close()


def test_job_runs_are_sessions_and_silent_runs_are_hidden(config):
    db = Database(config.db_file())
    db.open_job_session(7, "verify")
    db.close_job_session(
        7, status="done", activity="verify gallica « usine » → OK"
    )
    db.open_job_session(8, "agency")
    db.close_job_session(8, status="done", activity=None)

    visible = {s["id"] for s in db.list_sessions()}
    assert "job:7" in visible
    assert "job:8" not in visible, "un run silencieux ne pollue pas la sidebar"
    assert {s["id"] for s in db.list_sessions(include_silent=True)} >= {
        "job:7",
        "job:8",
    }

    session = db.get_session("job:7")
    assert session["title"].startswith("verify gallica")
    assert session["ended_at"]
    assert session["notable"] == 1
    db.close()


def test_record_is_bound_to_the_current_context(config):
    db = Database(config.db_file())
    task_id = db.enqueue_task("browser", "mission")
    session_id = events.task_session_id(task_id)

    events.record("outside")  # no context: silent no-op
    token = events.use_context(db, session_id, "browser")
    try:
        events.record("tool.call", {"name": "navigate"})
        events.record("llm.call", {"model": "m"})
    finally:
        events.reset_context(token)

    kinds = [r["kind"] for r in db.list_events(session_id)]
    assert kinds[-2:] == ["tool.call", "llm.call"]
    db.close()


def test_mailbox_messages_become_events(config):
    from mnemosyne.agents.mailbox import Mailbox

    db = Database(config.db_file())
    task_id = db.enqueue_task("browser", "mission")
    mailbox = Mailbox(db)
    token = events.use_context(db, events.task_session_id(task_id), "browser")
    try:
        mailbox.post(
            "browser", "coder", "peux-tu brancher le connecteur ?", task_id=task_id
        )
    finally:
        events.reset_context(token)

    kinds = [r["kind"] for r in db.list_events(f"task:{task_id}")]
    assert "mailbox.message" in kinds
    db.close()


@pytest.mark.asyncio
async def test_scheduler_titles_the_job_session_with_activity(config, monkeypatch):
    """`_activity` titles the job session and never leaks into the job payload."""
    from mnemosyne.heartbeat import scheduler as sch
    from mnemosyne.heartbeat.jobs import HANDLERS
    from mnemosyne.models import Job

    async def handler(ctx, job):
        return {"interval_s": 999999, "_activity": "test run: 3 things"}

    monkeypatch.setitem(HANDLERS, "testkind", handler)
    heartbeat = sch.Heartbeat(config)
    try:
        job_id = heartbeat.engine.db.enqueue(
            Job(
                kind="testkind",
                payload={"interval_s": 999999},
                run_at="2000-01-01T00:00:00+00:00",
            )
        )
        claimed = heartbeat.engine.db.claim_due_jobs("2100-01-01T00:00:00+00:00", 5)
        job = next(j for j in claimed if j.id == job_id)
        await heartbeat._run_job(job)

        session = heartbeat.engine.db.get_session(f"job:{job_id}")
        assert session["title"] == "test run: 3 things"
        assert session["status"] == "done"
        assert session["notable"] == 1

        end = next(
            row
            for row in heartbeat.engine.db.list_events(f"job:{job_id}")
            if row["kind"] == "job.end"
        )
        assert "duration_s" in json.loads(end["payload"])

        again = heartbeat.engine.db.claim_due_jobs("2200-01-01T00:00:00+00:00", 5)
        assert len(again) == 1
        assert "_activity" not in again[0].payload
        assert again[0].payload["interval_s"] == 999999
    finally:
        await heartbeat.aclose()


@pytest.mark.parametrize("kind", ["agency", "warmup"])
@pytest.mark.asyncio
async def test_task_wrapper_job_sessions_stay_silent(config, monkeypatch, kind):
    """Agency/warmup job runs are wrappers: the task session has the real trace."""
    from mnemosyne.heartbeat import scheduler as sch
    from mnemosyne.heartbeat.jobs import HANDLERS
    from mnemosyne.models import Job

    async def handler(ctx, job):
        return {"interval_s": 999999, "_activity": f"{kind} wrapper"}

    monkeypatch.setitem(HANDLERS, kind, handler)
    heartbeat = sch.Heartbeat(config)
    try:
        job_id = heartbeat.engine.db.enqueue(
            Job(
                kind=kind,
                payload={"interval_s": 999999},
                run_at="2000-01-01T00:00:00+00:00",
            )
        )
        claimed = heartbeat.engine.db.claim_due_jobs("2100-01-01T00:00:00+00:00", 5)
        job = next(j for j in claimed if j.id == job_id)
        await heartbeat._run_job(job)

        session = heartbeat.engine.db.get_session(f"job:{job_id}")
        assert session["notable"] == 0
        assert session["title"] == f"{kind} wrapper"
        visible = {s["id"] for s in heartbeat.engine.db.list_sessions()}
        assert f"job:{job_id}" not in visible
        everything = {
            s["id"] for s in heartbeat.engine.db.list_sessions(include_silent=True)
        }
        assert f"job:{job_id}" in everything
    finally:
        await heartbeat.aclose()


@pytest.mark.asyncio
async def test_empty_mechanical_job_stays_silent(config, monkeypatch):
    """A mechanical job with no activity is a silent run (no `_activity`)."""
    from mnemosyne.heartbeat import scheduler as sch
    from mnemosyne.heartbeat.jobs import HANDLERS
    from mnemosyne.models import Job

    async def handler(ctx, job):
        return {"seed_index": 42}

    monkeypatch.setitem(HANDLERS, "verify", handler)
    heartbeat = sch.Heartbeat(config)
    try:
        job_id = heartbeat.engine.db.enqueue(
            Job(
                kind="verify",
                payload={"source_id": "x", "seed_index": 1},
                run_at="2000-01-01T00:00:00+00:00",
            )
        )
        claimed = heartbeat.engine.db.claim_due_jobs("2100-01-01T00:00:00+00:00", 5)
        job = next(j for j in claimed if j.id == job_id)
        await heartbeat._run_job(job)

        session = heartbeat.engine.db.get_session(f"job:{job_id}")
        assert session["notable"] == 0
        visible = {s["id"] for s in heartbeat.engine.db.list_sessions()}
        assert f"job:{job_id}" not in visible
    finally:
        await heartbeat.aclose()


def test_backfill_creates_sessions_for_past_tasks(config):
    db = Database(config.db_file())
    task_id = db.enqueue_task("browser", "old warmup", payload={"kind": "warmup"})
    db.set_task_status(task_id, "done", note="ok")
    # simulate a task that predates the observatory
    with db._lock:
        db._conn.execute("DELETE FROM events")
        db._conn.execute("DELETE FROM sessions")
        db._conn.commit()

    from mnemosyne.observatory.backfill import backfill

    result = backfill(db, days=365)
    assert result["tasks"] == 1
    session = db.get_session(f"task:{task_id}")
    assert session["title"] == "old warmup"
    kinds = [row["kind"] for row in db.list_events(f"task:{task_id}")]
    assert kinds[0] == "session.created"
    assert "task.status" in kinds
    assert backfill(db, days=365)["tasks"] == 0, "idempotent"
    db.close()


def test_tool_results_are_emitted_once(config):
    from mnemosyne.browser.stirrup_client import UsageSink, _CompletionsProxy

    db = Database(config.db_file())
    task_id = db.enqueue_task("browser", "mission")
    token = events.use_context(db, events.task_session_id(task_id), "browser")
    try:
        proxy = _CompletionsProxy(None, UsageSink())
        messages = [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c1", "function": {"name": "navigate", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "page loaded"},
        ]
        proxy._record_tool_results(messages)
        proxy._record_tool_results(messages)  # deduplicated per activation
        # a NEW activation replays the conversation: the DB dedupes on call_id
        _CompletionsProxy(None, UsageSink())._record_tool_results(messages)
    finally:
        events.reset_context(token)

    rows = [
        row
        for row in db.list_events(f"task:{task_id}")
        if row["kind"] == "tool.result"
    ]
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["name"] == "navigate"
    assert "page loaded" in payload["preview"]
    db.close()


def test_tool_screenshot_is_copied_to_the_shared_artifacts_dir(tmp_path, monkeypatch):
    from mnemosyne.browser.stirrup_client import _copy_artifacts

    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path))
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    artifacts = _copy_artifacts(
        f'{{"code": "capture_screenshot(\\"{shot}\\", max_dim=1800)"}}'
    )
    assert len(artifacts) == 1
    assert artifacts[0]["url"].startswith("/api/obs/artifacts/")
    name = artifacts[0]["url"].rsplit("/", 1)[1]
    assert (tmp_path / "obs-artifacts" / name).read_bytes().startswith(b"\x89PNG")


def test_api_serves_a_screenshot_artifact(tmp_path, monkeypatch):
    from mnemosyne.api.app import create_app

    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path))
    base = tmp_path / "obs-artifacts"
    base.mkdir()
    (base / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    client = TestClient(create_app())
    response = client.get("/api/obs/artifacts/shot.png")
    assert response.status_code == 200
    assert response.content.startswith(b"\x89PNG")
    assert client.get("/api/obs/artifacts/missing.png").status_code == 404


def test_api_reports_the_silent_runs_it_hides(config, monkeypatch):
    db = Database(config.db_file())
    db.upsert_session(
        "job:silent",
        family="job",
        type="agency",
        title="agency",
        status="done",
        notable=False,
    )
    task_id = db.enqueue_task("browser", "mission")
    db.close()

    client = _client(config, monkeypatch)
    listing = client.get("/api/obs/sessions").json()
    ids = [session["id"] for session in listing["sessions"]]
    assert f"task:{task_id}" in ids
    assert "job:silent" not in ids
    assert listing["silent_count"] == 1

    everything = client.get("/api/obs/sessions?include_silent=true").json()
    assert everything["silent_count"] == 0


def _client(config, monkeypatch) -> TestClient:
    import mnemosyne.api.observatory as obs
    from mnemosyne.api.app import create_app

    monkeypatch.setattr(obs, "get_config", lambda: config)
    return TestClient(create_app())


def test_api_lists_and_serves_sessions(config, monkeypatch):
    db = Database(config.db_file())
    task_id = db.enqueue_task(
        "browser", "MISSION WARMUP — test", payload={"kind": "warmup"}
    )
    db.close()

    client = _client(config, monkeypatch)
    listing = client.get("/api/obs/sessions").json()
    assert f"task:{task_id}" in [s["id"] for s in listing["sessions"]]
    assert listing["latest_event_id"] >= 1

    detail = client.get(f"/api/obs/sessions/task:{task_id}").json()
    assert detail["type"] == "warmup"
    assert detail["event_count"] == 1

    rows = client.get(f"/api/obs/sessions/task:{task_id}/events").json()["events"]
    assert rows[0]["kind"] == "session.created"

    assert client.get("/api/obs/sessions/task:999").status_code == 404


def test_api_serves_the_search_page(config, monkeypatch):
    import mnemosyne.api.app as app_module

    monkeypatch.setattr(app_module, "get_config", lambda: config)
    client = TestClient(app_module.create_app())
    response = client.get("/explorer")
    assert response.status_code == 200
    assert "Mnemosyne" in response.text
    assert 'id="search-form"' in response.text


def test_api_serves_the_two_kanbans(config, monkeypatch):
    db = Database(config.db_file())
    task_id = db.enqueue_task("resolver", "Phrase : Une phrase de test.")
    db.close()

    client = _client(config, monkeypatch)
    resolver = client.get("/api/obs/tasks?board=resolver").json()
    assert resolver["board"] == "resolver"
    assert [column["id"] for column in resolver["columns"]] == [
        "queued", "running", "waiting", "done", "failed",
    ]
    assert any(card["task_id"] == task_id for card in resolver["cards"])
    assert resolver["cards"][0]["kind"] == "resolution"

    atelier = client.get("/api/obs/tasks?board=atelier").json()
    assert atelier["board"] == "atelier"
    assert atelier["cards"] == []
    compact = client.get("/api/obs/tasks?board=resolver&compact=1").json()
    assert "cards" not in compact
    assert compact["columns"]
    assert client.get("/api/obs/tasks?board=nope").status_code == 422


def test_board_payload_is_gzipped(config, monkeypatch):
    db = Database(config.db_file())
    for index in range(8):
        db.enqueue_task("resolver", f"Phrase : test {index}.")
    db.close()

    client = _client(config, monkeypatch)
    response = client.get(
        "/api/obs/tasks?board=resolver&compact=1",
        headers={"Accept-Encoding": "gzip"},
    )
    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "gzip"
    assert "cards" not in response.json()


def _resolver_task(db, text: str = "Une phrase de test.", segment: str = "yt_v_1") -> int:
    return db.enqueue_task(
        "resolver",
        f"Phrase : {text}",
        payload={
            "kind": "resolver",
            "segment_id": segment,
            "corpus": {
                "id": segment,
                "text": text,
                "start_s": 1.0,
                "video": {"id": "v", "title": "Vidéo"},
            },
        },
    )


def test_api_lists_resolver_results_with_image_and_context(config, monkeypatch):
    db = Database(config.db_file())
    task_id = _resolver_task(db, "André Citroën fonde l'entreprise.", "yt_v_1")
    db.record_resolver_result(
        task_id,
        segment_id="yt_v_1",
        status="partial",
        asset_id="asset-1",
        evidence="Evidence from record_result",
    )
    db.upsert_resolver_illustration(
        task_id,
        segment_id="yt_v_1",
        sentence="André Citroën fonde l'entreprise.",
        context="Contexte de la phrase",
        image_url="https://example.org/image.jpg",
        image_context="Ce que montre l'image",
        page_url="https://example.org/notice",
        source_id="europeana",
        width=1200,
        height=800,
        evidence="Droits : domaine public",
    )
    db.record_resolver_review(
        task_id,
        ask_id="ask-1",
        decision="valide",
        asset_id="asset-1",
        image_url="https://example.org/image.jpg",
        notes="Valide",
    )
    missing_id = _resolver_task(db, "Phrase sans image.", "yt_v_2")
    db.record_resolver_result(
        missing_id,
        segment_id="yt_v_2",
        status="no_match",
        evidence="Aucun document défendable.",
    )
    db.close()

    client = _client(config, monkeypatch)
    payload = client.get("/api/obs/results").json()
    assert len(payload["results"]) == 2
    with_image = next(r for r in payload["results"] if r["task_id"] == task_id)
    assert with_image["sentence"] == "André Citroën fonde l'entreprise."
    assert with_image["context"] == "Contexte de la phrase"
    assert with_image["image_context"] == "Ce que montre l'image"
    assert with_image["image_url"] == "https://example.org/image.jpg"
    assert with_image["page_url"] == "https://example.org/notice"
    assert with_image["has_image"] is True
    assert with_image["validated"] is True
    assert with_image["review"]["decision"] == "valide"
    assert with_image["source_id"] == "europeana"
    assert with_image["source_name"]

    without_image = next(r for r in payload["results"] if r["task_id"] == missing_id)
    assert without_image["sentence"] == "Phrase sans image."
    assert without_image["has_image"] is False
    assert without_image["status_label"] == "Aucun match"
    assert "Aucun document" in without_image["evidence"]
