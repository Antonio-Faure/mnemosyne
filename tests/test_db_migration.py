"""Database migration: legacy columns and source-request lifecycle (v2)."""

from __future__ import annotations

import json
import sqlite3

from mnemosyne.db import Database


def _old_database(path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE resolver_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resolver_task_id INTEGER NOT NULL,
            sentence_id TEXT,
            source_id TEXT,
            source_name TEXT,
            biagent_task_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            completed_at TEXT,
            note TEXT
        );
        CREATE INDEX idx_resolver_requests_biagent
            ON resolver_requests(biagent_task_id, status);
        INSERT INTO resolver_requests
            (resolver_task_id, source_id, biagent_task_id, status, created_at)
        VALUES (7, 'src', 42, 'pending', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()


def test_biagent_task_id_is_renamed_to_agent_task_id(tmp_path):
    path = tmp_path / "old.db"
    _old_database(path)

    db = Database(path)
    try:
        cols = {row["name"] for row in db._conn.execute("PRAGMA table_info(resolver_requests)")}
        assert "agent_task_id" in cols
        assert "biagent_task_id" not in cols
        row = db._conn.execute(
            "SELECT resolver_task_id, agent_task_id FROM resolver_requests"
        ).fetchone()
        assert row["resolver_task_id"] == 7
        assert row["agent_task_id"] == 42
        indexes = {row["name"] for row in db._conn.execute("PRAGMA index_list(resolver_requests)")}
        assert "idx_resolver_requests_agent_task" in indexes
        assert "idx_resolver_requests_biagent" not in indexes
    finally:
        db.close()

    # idempotent: opening the migrated database again must not fail
    db = Database(path)
    db.close()


def _v1_source_request_database(path) -> None:
    """Legacy database with every old request status and coupled resolutions."""
    resolver_payload = {
        "_search_calls": 5,
        "_source_search_calls": 3,
        "_previewed_assets": ["asset-1"],
        "source_scope": ["gallica"],
        "keep": "yes",
    }
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_agent TEXT NOT NULL,
            objective TEXT NOT NULL,
            turn_cap INTEGER,
            payload TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            note TEXT
        );
        CREATE TABLE resolver_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resolver_task_id INTEGER NOT NULL,
            sentence_id TEXT,
            source_id TEXT,
            source_name TEXT,
            agent_task_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            completed_at TEXT,
            note TEXT
        );
        CREATE TABLE sources (
            id TEXT PRIMARY KEY,
            descriptor TEXT NOT NULL,
            state TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    for task_id in range(1, 8):
        conn.execute(
            "INSERT INTO tasks (id, start_agent, objective, payload, status, created_at) "
            "VALUES (?, 'resolver', ?, ?, 'running', '2026-01-01T00:00:00+00:00')",
            (task_id, f"resolution {task_id}", json.dumps(resolver_payload)),
        )
    mission_payload = json.dumps(
        {"kind": "resolver_source", "source_id": "src_pending"}
    )
    for task_id, agent, status in (
        (101, "coder", "pending"),
        (102, "browser", "running"),
        (103, "coder", "running"),
        (104, "coder", "done"),
    ):
        conn.execute(
            "INSERT INTO tasks (id, start_agent, objective, payload, status, "
            "created_at, started_at, finished_at, note) "
            "VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00+00:00', ?, ?, ?)",
            (
                task_id,
                agent,
                f"mission {task_id}",
                mission_payload,
                status,
                "2026-01-01T00:01:00+00:00" if status != "pending" else None,
                "2026-01-01T00:02:00+00:00" if status == "done" else None,
                None if status != "running" else "en cours",
            ),
        )
    descriptor = {
        "id": "gallica",
        "name": "Gallica (BnF)",
        "base_url": "https://example.invalid/SRU",
        "enabled": True,
    }
    conn.execute(
        "INSERT INTO sources (id, descriptor, state, updated_at) "
        "VALUES ('gallica', ?, 'connected', '2026-01-01T00:00:00+00:00')",
        (json.dumps(descriptor),),
    )
    requests = [
        (1, "src_pending", "pending", 101),
        (2, "src_running", "running", 102),
        (3, "src_review", "review", 103),
        (4, "gallica", "done", 104),
        (5, "src_missing", "done", None),
        (6, "src_covered", "covered", None),
        (7, "src_failed", "failed", None),
    ]
    for index, (resolver_task_id, source_id, status, agent_task_id) in enumerate(
        requests, start=1
    ):
        conn.execute(
            "INSERT INTO resolver_requests "
            "(id, resolver_task_id, sentence_id, source_id, source_name, "
            "agent_task_id, status, created_at, note) "
            "VALUES (?, ?, 'yt_1', ?, ?, ?, ?, "
            "'2026-01-01T00:00:00+00:00', ?)",
            (
                index,
                resolver_task_id,
                source_id,
                source_id.title(),
                agent_task_id,
                status,
                f"legacy note {status}",
            ),
        )
    conn.commit()
    conn.close()


def test_v1_source_requests_are_migrated_with_structured_statuses_and_wakeup(tmp_path):
    path = tmp_path / "v1.db"
    _v1_source_request_database(path)

    db = Database(path)
    try:
        rows = {
            row["id"]: dict(row)
            for row in db._conn.execute("SELECT * FROM resolver_requests")
        }
        assert rows[1]["status"] == "cancelled"
        assert rows[2]["status"] == "cancelled"
        assert rows[3]["status"] == "cancelled"
        assert rows[4]["status"] == "added"
        assert rows[5]["status"] == "abandoned"
        assert rows[6]["status"] == "covered"
        assert rows[7]["status"] == "failed"

        for request_id in (1, 2, 3, 4, 5):
            evidence = json.loads(rows[request_id]["evidence"])
            assert evidence["legacy_status"] in {
                "pending",
                "running",
                "review",
                "done",
            }
            assert "migration" in evidence["summary"]
            assert rows[request_id]["completed_at"] is not None
        assert json.loads(rows[4]["evidence"])["canonical_source_id"] == "gallica"
        # covered and failed are left untouched (no migration evidence added).
        assert rows[6]["evidence"] is None
        assert rows[7]["evidence"] is None

        for resolver_task_id in (1, 2, 3, 4, 5):
            task = db.get_task(resolver_task_id)
            assert task["ready_at"] is not None
            payload = json.loads(task["payload"])
            assert payload["_search_calls"] == 0
            assert payload["_source_search_calls"] == 0
            assert payload["_previewed_assets"] == []
            assert payload["source_scope"] == ["gallica"]
            assert payload["keep"] == "yes"
        for resolver_task_id in (6, 7):
            assert db.get_task(resolver_task_id)["ready_at"] is None

        # Linked legacy missions whose requests became `cancelled` are closed
        # as cancelled with their proof; the supervisor must never pick them.
        for mission_id, previous_status in (
            (101, "pending"),
            (102, "running"),
            (103, "running"),
        ):
            mission = db.get_task(mission_id)
            assert mission["status"] == "cancelled"
            assert mission["outcome"] == "cancelled"
            assert mission["finished_at"] is not None
            assert mission["ready_at"] is None
            assert "migration v2" in (mission["note"] or "")
            assert "mission de source" in (mission["note"] or "")
            if previous_status == "running" and mission_id == 102:
                assert "en cours" in (mission["note"] or "")
        # A done mission linked to a legacy done request is not rewritten.
        done_mission = db.get_task(104)
        assert done_mission["status"] == "done"
        assert done_mission["outcome"] is None
        assert done_mission["note"] is None
        assert db.next_task(agents=("coder", "browser")) is None

        marker = db._conn.execute(
            "SELECT value FROM kv WHERE key = 'source_requests_v2'"
        ).fetchone()
        assert marker is not None and marker["value"]

        snapshot = {
            row["id"]: (row["status"], row["evidence"], row["completed_at"])
            for row in db._conn.execute("SELECT * FROM resolver_requests")
        }
        ready_snapshot = {
            row["id"]: (
                row["ready_at"],
                row["payload"],
                row["status"],
                row["outcome"],
                row["note"],
            )
            for row in db._conn.execute("SELECT * FROM tasks ORDER BY id")
        }
    finally:
        db.close()

    # Re-opening is a no-op: the marker prevents a second migration.
    db = Database(path)
    try:
        reopened = {
            row["id"]: (row["status"], row["evidence"], row["completed_at"])
            for row in db._conn.execute("SELECT * FROM resolver_requests")
        }
        assert reopened == snapshot
        reopened_ready = {
            row["id"]: (
                row["ready_at"],
                row["payload"],
                row["status"],
                row["outcome"],
                row["note"],
            )
            for row in db._conn.execute("SELECT * FROM tasks ORDER BY id")
        }
        assert reopened_ready == ready_snapshot

        # Even a row reverted to an old status is not re-migrated once marked.
        db._conn.execute(
            "UPDATE resolver_requests SET status = 'pending' WHERE id = 1"
        )
        db._conn.commit()
    finally:
        db.close()

    db = Database(path)
    try:
        row = db._conn.execute(
            "SELECT status FROM resolver_requests WHERE id = 1"
        ).fetchone()
        assert row["status"] == "pending"
    finally:
        db.close()
