"""Database migration: legacy columns and source-request lifecycle (v2)."""

from __future__ import annotations

import json
import sqlite3

import pytest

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


def _old_email_database(path) -> None:
    """Legacy database with the pre-email-sessions waits and asks schema."""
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
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            sender TEXT NOT NULL,
            recipient TEXT NOT NULL,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            handled_at TEXT,
            note TEXT
        );
        CREATE TABLE operator_asks (
            id TEXT PRIMARY KEY,
            task_id INTEGER NOT NULL,
            agent TEXT NOT NULL,
            question TEXT NOT NULL,
            options TEXT NOT NULL,
            image_url TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            answer TEXT,
            message_id INTEGER,
            tg_chat_id TEXT,
            tg_message_id INTEGER,
            tg_prompt_id INTEGER,
            delivery_attempts INTEGER NOT NULL DEFAULT 0,
            delivery_error TEXT,
            delivery_next_at TEXT,
            created_at TEXT NOT NULL,
            answered_at TEXT
        );
        CREATE TABLE email_waits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            agent TEXT NOT NULL,
            from_address TEXT,
            subject_contains TEXT,
            in_reply_to TEXT,
            timeout_s INTEGER NOT NULL DEFAULT 0,
            reason TEXT,
            marker_message_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            matched_at TEXT,
            matched_uid TEXT,
            matched_from TEXT,
            matched_subject TEXT,
            matched_message_id TEXT,
            note TEXT
        );
        INSERT INTO tasks (id, start_agent, objective, status, created_at)
        VALUES (1, 'browser', 'mission email', 'running',
                '2026-01-01T00:00:00+00:00');
        INSERT INTO operator_asks
            (id, task_id, agent, question, options, status, created_at)
        VALUES ('legacy-ask', 1, 'browser', 'question ?', '[]', 'pending',
                '2026-01-01T00:00:00+00:00');
        INSERT INTO email_waits
            (task_id, agent, from_address, status, created_at)
        VALUES (1, 'browser', 'person@example.org', 'pending',
                '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()


def test_old_email_schema_migrates_additively_and_reopens_idempotently(tmp_path):
    path = tmp_path / "old-email.db"
    _old_email_database(path)

    db = Database(path)
    try:
        tables = {
            row["name"]
            for row in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"email_sends", "email_deliveries", "email_waits", "operator_asks"} <= tables

        send_cols = {
            row["name"] for row in db._conn.execute("PRAGMA table_info(email_sends)")
        }
        for column in (
            "id",
            "task_id",
            "agent",
            "account",
            "to_addresses",
            "cc_addresses",
            "subject",
            "body",
            "message_hash",
            "status",
            "approval_ask_id",
            "approved_at",
            "approved_hash",
            "send_started_at",
            "message_id",
            "sent_at",
            "bounce_at",
            "bounce_info",
            "created_at",
            "updated_at",
        ):
            assert column in send_cols, column

        wait_cols = {
            row["name"] for row in db._conn.execute("PRAGMA table_info(email_waits)")
        }
        for column in (
            "send_id",
            "account",
            "scan_since",
            "last_checked_uid",
            "matched_uidvalidity",
            "matched_uid",
            "matched_message_id",
            "matched_at",
            "closed_by",
            "timeout_at",
        ):
            assert column in wait_cols, column

        ask_cols = {
            row["name"] for row in db._conn.execute("PRAGMA table_info(operator_asks)")
        }
        for column in (
            "kind",
            "ref_type",
            "ref_id",
            "expected_hash",
            "closed_at",
            "close_reason",
        ):
            assert column in ask_cols, column

        # legacy rows are preserved and get safe defaults
        ask = dict(db._conn.execute("SELECT * FROM operator_asks").fetchone())
        assert ask["id"] == "legacy-ask"
        assert ask["kind"] == "question"
        assert ask["ref_type"] is None and ask["expected_hash"] is None
        wait = dict(db._conn.execute("SELECT * FROM email_waits").fetchone())
        assert wait["from_address"] == "person@example.org"
        assert wait["last_checked_uid"] == 0
        assert wait["send_id"] is None and wait["scan_since"] is None

        # partial unique indexes exist (one active send per task; one delivery per uid/message)
        send_indexes = {
            row["name"]: row["sql"]
            for row in db._conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'email_sends'"
            )
            if row["sql"]
        }
        active_idx = send_indexes["idx_email_sends_active_unique"]
        assert "UNIQUE" in active_idx.upper()
        assert "WHERE" in active_idx.upper()
        assert "task_id" in active_idx

        delivery_cols = {
            row["name"]: row
            for row in db._conn.execute("PRAGMA table_info(email_deliveries)")
        }
        assert delivery_cols["wait_id"]["notnull"] == 1
        assert delivery_cols["uidvalidity"]["notnull"] == 1
        assert delivery_cols["uid"]["notnull"] == 1

        delivery_indexes = {
            row["name"]: row["sql"]
            for row in db._conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'email_deliveries'"
            )
            if row["sql"]
        }
        assert any(
            "wait_id" in sql and "uidvalidity" in sql and "uid" in sql
            for sql in delivery_indexes.values()
        )
        msg_idx = [
            sql
            for sql in delivery_indexes.values()
            if "message_id" in sql and "WHERE" in sql.upper()
        ]
        assert msg_idx

        snapshot = {
            table: [
                tuple(row)
                for row in db._conn.execute(f"SELECT * FROM {table} ORDER BY 1")
            ]
            for table in ("operator_asks", "email_waits")
        }
    finally:
        db.close()

    reopened = Database(path)
    try:
        for table in ("operator_asks", "email_waits"):
            rows = [
                tuple(row)
                for row in reopened._conn.execute(f"SELECT * FROM {table} ORDER BY 1")
            ]
            assert rows == snapshot[table]
        # the partial active index is enforced on the migrated database
        reopened._conn.execute(
            """INSERT INTO email_sends
               (task_id, agent, account, to_addresses, cc_addresses, subject,
                body, message_hash, status, created_at, updated_at)
               VALUES (1, 'browser', 'agent@example.org', '["a@b.org"]', '[]',
                       's', 'b', 'h', 'draft', 'now', 'now')"""
        )
        with pytest.raises(sqlite3.IntegrityError):
            reopened._conn.execute(
                """INSERT INTO email_sends
                   (task_id, agent, account, to_addresses, cc_addresses, subject,
                    body, message_hash, status, created_at, updated_at)
                   VALUES (1, 'browser', 'agent@example.org', '["a@b.org"]', '[]',
                           's', 'b', 'h', 'pending_approval', 'now', 'now')"""
            )
        reopened._conn.rollback()
    finally:
        reopened.close()


def test_early_nullable_email_deliveries_is_rebuilt_not_null_idempotently(tmp_path):
    path = tmp_path / "early-deliveries.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE email_deliveries (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            wait_id      INTEGER NOT NULL,
            uidvalidity  TEXT,
            uid          TEXT,
            message_id   TEXT,
            delivered_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX idx_email_deliveries_uid_unique
            ON email_deliveries(wait_id, uidvalidity, uid);
        CREATE UNIQUE INDEX idx_email_deliveries_message_unique
            ON email_deliveries(wait_id, message_id)
            WHERE message_id IS NOT NULL;
        INSERT INTO email_deliveries
            (wait_id, uidvalidity, uid, message_id, delivered_at)
        VALUES (4, NULL, '42', '<legacy@example.org>',
                '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db = Database(path)
    try:
        cols = {
            row["name"]: row
            for row in db._conn.execute("PRAGMA table_info(email_deliveries)")
        }
        assert cols["uidvalidity"]["notnull"] == 1
        assert cols["uid"]["notnull"] == 1
        row = db._conn.execute(
            "SELECT * FROM email_deliveries WHERE wait_id = 4"
        ).fetchone()
        assert row["uidvalidity"] == "legacy"
        assert row["uid"] == "42"
        assert row["message_id"] == "<legacy@example.org>"

        insert = (
            "INSERT INTO email_deliveries "
            "(wait_id, uidvalidity, uid, message_id, delivered_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00+00:00')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (4, None, "43", None))
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (4, "legacy", "42", "<second@example.org>"))
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(insert, (4, "u", "43", "<legacy@example.org>"))
        db._conn.rollback()
    finally:
        db.close()

    # Reopening is a no-op (table already has NOT NULL keys).
    reopened = Database(path)
    try:
        cols = {
            row["name"]: row
            for row in reopened._conn.execute("PRAGMA table_info(email_deliveries)")
        }
        assert cols["uidvalidity"]["notnull"] == 1
        assert cols["uid"]["notnull"] == 1
        row = reopened._conn.execute(
            "SELECT * FROM email_deliveries WHERE wait_id = 4"
        ).fetchone()
        assert row["uidvalidity"] == "legacy"
        indexes = {
            r["name"]
            for r in reopened._conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'email_deliveries'"
            )
        }
        assert {
            "idx_email_deliveries_uid_unique",
            "idx_email_deliveries_message_unique",
        } <= indexes
    finally:
        reopened.close()
