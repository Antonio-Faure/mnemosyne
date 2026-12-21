"""SQLite persistence (WAL) for the catalog, asset store and durable job queue."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mnemosyne.models import Job, JobState, SourceState
from mnemosyne.util import ensure_dir, utcnow_iso

#: Identifies THIS process incarnation in leases and job claims. Docker gives
#: every container generation a new hostname AND the host/container share the
#: kernel, so neither hostname nor pid can tell a live holder from a dead one
#: across pid namespaces — only the holder's own renewals can.
_INSTANCE = uuid.uuid4().hex

#: Lease TTL: renewed by the holder every minute while it works (see
#: `renew_own`), so a crashed generation frees the driver after a few minutes.
LEASE_TTL_S = 300.0

#: the note stored on a message/task row (a WeTransfer link must fit)
NOTE_MAX_CHARS = 1000

#: task statuses that close a session
TASK_TERMINAL = ("done", "failed", "review", "cancelled", "archived")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id            TEXT PRIMARY KEY,
    descriptor    TEXT NOT NULL,
    state         TEXT NOT NULL,
    last_error    TEXT,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_ok_at    TEXT,
    last_checked_at TEXT,
    updated_at    TEXT NOT NULL
);

-- Durable access blockers (anti-bot challenge unresolved after the local Chrome
-- fallback). The operator/agent unblock workflow reads and resolves these rows;
-- notification throttling is derived from notified_at, never from a dict TTL.
CREATE TABLE IF NOT EXISTS access_incidents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    host         TEXT NOT NULL,
    url          TEXT NOT NULL,
    reason       TEXT NOT NULL,
    status_code  INTEGER,
    source_id    TEXT,
    task_id      INTEGER,
    status       TEXT NOT NULL DEFAULT 'open',
    attempts     INTEGER NOT NULL DEFAULT 1,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    notified_at  TEXT,
    resolved_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_access_incidents_host_url
    ON access_incidents(host, url);
CREATE INDEX IF NOT EXISTS idx_access_incidents_status
    ON access_incidents(status);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    payload      TEXT NOT NULL,
    state        TEXT NOT NULL,
    priority     INTEGER NOT NULL DEFAULT 100,
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    run_at       TEXT NOT NULL,
    locked_at    TEXT,
    locked_by    TEXT,
    last_error   TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(state, run_at, priority);

CREATE TABLE IF NOT EXISTS counters (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discoveries (
    id          TEXT PRIMARY KEY,
    host        TEXT NOT NULL,
    data        TEXT NOT NULL,
    source      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER,
    sender      TEXT NOT NULL,
    recipient   TEXT NOT NULL,
    body        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    created_at  TEXT NOT NULL,
    handled_at  TEXT,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status, recipient);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    start_agent  TEXT NOT NULL,
    objective    TEXT NOT NULL,
    turn_cap     INTEGER,
    payload      TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    created_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    note         TEXT,
    source_id    TEXT,
    outcome      TEXT,
    pr_url       TEXT,
    ready_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, id);

CREATE TABLE IF NOT EXISTS operator_asks (
    id            TEXT PRIMARY KEY,
    task_id       INTEGER NOT NULL,
    agent         TEXT NOT NULL,
    question      TEXT NOT NULL,
    options       TEXT NOT NULL,
    image_url     TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    answer        TEXT,
    message_id    INTEGER,
    tg_chat_id    TEXT,
    tg_message_id INTEGER,
    tg_prompt_id  INTEGER,
    delivery_attempts INTEGER NOT NULL DEFAULT 0,
    delivery_error TEXT,
    delivery_next_at TEXT,
    kind          TEXT NOT NULL DEFAULT 'question',
    ref_type      TEXT,
    ref_id        TEXT,
    expected_hash TEXT,
    closed_at     TEXT,
    close_reason  TEXT,
    closed_by     TEXT,
    created_at    TEXT NOT NULL,
    answered_at   TEXT
);

-- Agent parked until a matching email arrives (IMAP watcher).
CREATE TABLE IF NOT EXISTS email_waits (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           INTEGER NOT NULL,
    agent             TEXT NOT NULL,
    from_address      TEXT,
    subject_contains  TEXT,
    in_reply_to       TEXT,
    timeout_s         INTEGER NOT NULL DEFAULT 0,
    reason            TEXT,
    marker_message_id INTEGER,
    status            TEXT NOT NULL DEFAULT 'pending',
    send_id           INTEGER,
    account           TEXT,
    scan_since        TEXT,
    last_checked_uid  INTEGER NOT NULL DEFAULT 0,
    matched_uidvalidity TEXT,
    matched_uid       TEXT,
    matched_from      TEXT,
    matched_subject   TEXT,
    matched_message_id TEXT,
    matched_at        TEXT,
    timeout_at        TEXT,
    closed_by         TEXT,
    closed_at         TEXT,
    close_reason      TEXT,
    note              TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_email_waits_status
    ON email_waits(status, task_id);

-- Durable outgoing email draft: one active send per task (partial unique index).
CREATE TABLE IF NOT EXISTS email_sends (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           INTEGER NOT NULL,
    agent             TEXT NOT NULL,
    account           TEXT NOT NULL,
    to_addresses      TEXT NOT NULL,
    cc_addresses      TEXT NOT NULL DEFAULT '[]',
    subject           TEXT NOT NULL,
    body              TEXT NOT NULL,
    message_hash      TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'draft',
    approval_ask_id   TEXT,
    approved_at       TEXT,
    approved_hash     TEXT,
    send_started_at   TEXT,
    message_id        TEXT,
    sent_at           TEXT,
    bounce_at         TEXT,
    bounce_info       TEXT,
    failure_reason    TEXT,
    closed_at         TEXT,
    closed_by         TEXT,
    close_reason      TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_email_sends_task
    ON email_sends(task_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_email_sends_active_unique
    ON email_sends(task_id)
    WHERE status IN ('draft', 'pending_approval', 'approved', 'sending');

-- Idempotence keys for email wait delivery: one row per (wait, UIDVALIDITY, UID)
-- and one per (wait, Message-ID) when known.
CREATE TABLE IF NOT EXISTS email_deliveries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    wait_id      INTEGER NOT NULL,
    uidvalidity  TEXT NOT NULL,
    uid          TEXT NOT NULL,
    message_id   TEXT,
    delivered_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_email_deliveries_uid_unique
    ON email_deliveries(wait_id, uidvalidity, uid);
CREATE UNIQUE INDEX IF NOT EXISTS idx_email_deliveries_message_unique
    ON email_deliveries(wait_id, message_id)
    WHERE message_id IS NOT NULL;

-- Observatory: the sidebar lists sessions (one queue task OR one job run);
-- agent activations/handoffs are EVENTS inside a session, never sessions.
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,          -- 'task:<id>' | 'job:<id>'
    family     TEXT NOT NULL,             -- task | job
    type       TEXT NOT NULL,             -- warmup, connexion, connect, verify, agency…
    title      TEXT NOT NULL,
    agent      TEXT,                      -- starting agent (tasks) / null (jobs)
    status     TEXT NOT NULL,
    notable    INTEGER NOT NULL DEFAULT 1, -- 0 = silent run (hidden unless asked)
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    updated_at TEXT NOT NULL,
    meta       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_notable ON sessions(notable, started_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    actor      TEXT,
    payload    TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);

-- Resolver: labeled golden sentences for the adversarial phrase -> image system.
CREATE TABLE IF NOT EXISTS resolver_golden (
    segment_id TEXT PRIMARY KEY,
    video_id   TEXT NOT NULL,
    status     TEXT NOT NULL,
    payload    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resolver_golden_status
    ON resolver_golden(status, segment_id);

-- Resolver corpus: sentences to process (no gold label required). The golden
-- table stays the *evaluated* benchmark; the corpus is the work stream.
CREATE TABLE IF NOT EXISTS resolver_corpus (
    segment_id TEXT PRIMARY KEY,
    video_id   TEXT NOT NULL,
    text       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resolver_corpus_video
    ON resolver_corpus(video_id);

-- Global video context: one summary/outline per video, generated once. It gives
-- the resolver the narrative context a single sentence cannot carry.
CREATE TABLE IF NOT EXISTS video_contexts (
    video_id   TEXT PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT '',
    duration_s REAL,
    summary    TEXT NOT NULL,
    outline    TEXT NOT NULL DEFAULT '[]',
    meta       TEXT NOT NULL DEFAULT '{}',
    model      TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Resolver -> agent source dependencies: one row per source request.
CREATE TABLE IF NOT EXISTS resolver_requests (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    resolver_task_id  INTEGER NOT NULL,
    sentence_id       TEXT,
    source_id         TEXT,
    source_name       TEXT,
    agent_task_id     INTEGER,
    status            TEXT NOT NULL DEFAULT 'pending',
    created_at        TEXT NOT NULL,
    completed_at      TEXT,
    note              TEXT,
    requested_source_id TEXT,
    profile_of        TEXT,
    api_url           TEXT,
    verification_query TEXT,
    pr_url            TEXT,
    pr_state          TEXT,
    evidence          TEXT,
    closed_by         TEXT
);
CREATE INDEX IF NOT EXISTS idx_resolver_requests_resolver
    ON resolver_requests(resolver_task_id, status);
CREATE INDEX IF NOT EXISTS idx_resolver_requests_agent_task
    ON resolver_requests(agent_task_id, status);

CREATE TABLE IF NOT EXISTS resolver_results (
    resolver_task_id INTEGER PRIMARY KEY,
    segment_id       TEXT,
    status           TEXT NOT NULL,
    asset_id         TEXT,
    evidence         TEXT,
    updated_at       TEXT NOT NULL
);

-- Human verdict on a provisional illustration, kept apart from the final
-- result so a `match` cannot be mistaken for an operator-validated match.
CREATE TABLE IF NOT EXISTS resolver_reviews (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    resolver_task_id INTEGER NOT NULL,
    ask_id           TEXT,
    decision         TEXT NOT NULL,
    asset_id         TEXT,
    image_url        TEXT,
    notes            TEXT,
    reviewed_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resolver_reviews_task
    ON resolver_reviews(resolver_task_id);

-- Keyword-presence judge results, kept for calibration and audit.
CREATE TABLE IF NOT EXISTS resolver_judgements (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    resolver_task_id INTEGER NOT NULL,
    asset_id         TEXT NOT NULL,
    model            TEXT,
    total            REAL NOT NULL,
    max_total        REAL NOT NULL,
    keywords         TEXT NOT NULL,
    date_label       TEXT,
    date_probability REAL,
    uncertain        INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resolver_judgements_task
    ON resolver_judgements(resolver_task_id, created_at);

-- The chosen illustration of one resolution. One image per resolution, and
-- one resolution per image: this is what prevents every sentence of a video
-- from being illustrated by the same photograph.
CREATE TABLE IF NOT EXISTS resolver_illustrations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    resolver_task_id INTEGER NOT NULL UNIQUE,
    segment_id       TEXT,
    sentence         TEXT NOT NULL,
    context          TEXT NOT NULL,
    image_url        TEXT NOT NULL UNIQUE,
    image_context    TEXT NOT NULL,
    source_key       TEXT,
    source_kind      TEXT,
    asset_id         TEXT UNIQUE,
    page_url         TEXT,
    source_id        TEXT,
    content_type     TEXT,
    image_format     TEXT,
    width            INTEGER,
    height           INTEGER,
    image_bytes      INTEGER,
    image_hash       TEXT,
    quality          TEXT,
    evidence         TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resolver_illustrations_source
    ON resolver_illustrations(source_key);
CREATE INDEX IF NOT EXISTS idx_resolver_illustrations_asset
    ON resolver_illustrations(asset_id);

"""


#: per-attempt resolver counters reset when a resolution is woken again.
_RESOLVER_BUDGET_KEYS = (
    "_search_calls",
    "_source_search_calls",
    "_source_probe_calls",
    "_web_research_calls",
    "_preview_calls",
)


def _reset_resolver_budget_payload(payload: dict) -> dict:
    """Reset only the per-attempt counters, keeping provenance and scope."""
    for key in _RESOLVER_BUDGET_KEYS:
        payload[key] = 0
    payload["_previewed_assets"] = []
    return payload


def _like_escape(value: str) -> str:
    """Escape a value for a LIKE pattern (source ids carry ``_``/``%``)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _proc_start_time(pid: int | None = None) -> int | None:
    """Start time of a process (/proc field 22): identifies an incarnation.

    In a container every `mnemosyne run` is pid 1, so the pid alone cannot tell
    "the current holder" from "a previous generation that died".
    """
    target = pid if pid is not None else os.getpid()
    try:
        with open(f"/proc/{target}/stat", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    try:
        fields = raw[raw.rindex(b")") + 2 :].split()
        return int(fields[19])
    except (ValueError, IndexError):
        return None


def _holder_is_gone(payload: dict) -> bool:
    """True when a lease/claim holder cannot be alive for us.

    Only a holder we can actually probe (same hostname = same pid namespace) is
    ever declared gone: a foreign hostname is the host while we run in the
    container (or an older container generation) and its liveness cannot be
    probed from here. Those holders are reclaimed by EXPIRY instead — and the
    holder keeps its expiry fresh by renewing (`renew_own`), so a dead
    generation frees the lease in minutes while a live one never loses it.
    """
    host = payload.get("host")
    if host is None:  # legacy payload: cannot attribute, respect it until expiry
        return False
    if host != socket.gethostname():
        return False
    return _process_gone(payload.get("pid"), payload.get("started"))


def _process_gone(pid: object, started: object) -> bool:
    """True when `pid` is dead, or alive but a different process incarnation."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    if isinstance(started, int) and started > 0:
        current = _proc_start_time(pid)
        if current is not None and current != started:
            return True  # pid reused by a newer process
    return False


def _claim_owner(who: str) -> str:
    """Identify the claimer (kind, pid, host, instance) so a dead one is detectable."""
    return json.dumps(
        {
            "who": who,
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "started": _proc_start_time(),
            "instance": _INSTANCE,
        }
    )


def _owner_is_dead(raw: str | None) -> bool:
    """True when the claimer of a message cannot be alive for us (see
    `_holder_is_gone`: foreign container, dead pid, or a reused pid)."""
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict):
        # legacy owner format: "heartbeat:1234" / "cli:1234"
        try:
            data = {"pid": int(str(raw).rsplit(":", 1)[-1])}
        except (TypeError, ValueError):
            return False
    return _holder_is_gone(data)


def _read_lease(raw: str) -> dict | None:
    """Parse a lease value: JSON object, JSON number, or a plain float expiry."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        try:
            return {"expires": float(raw)}
        except (TypeError, ValueError):
            return None
    if isinstance(data, dict):
        return data
    if isinstance(data, (int, float)):  # legacy: the bare expiry was valid JSON
        return {"expires": float(data)}
    return None


def _lease_is_stale(held: dict, now: float) -> bool:
    """True when a lease may be taken: expired, or its holder process is gone."""
    if float(held.get("expires", 0)) <= now:
        return True
    return _holder_is_gone(held)


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        ensure_dir(self.path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._migrate_legacy_names()
            self._conn.executescript(SCHEMA)
            try:
                self._migrate()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _migrate_legacy_names(self) -> None:
        """Rename columns/indexes that predate the Archivist naming (idempotent)."""
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resolver_requests'"
        ).fetchone()
        if not exists:
            return
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(resolver_requests)")
        }
        if "biagent_task_id" in cols and "agent_task_id" not in cols:
            try:
                self._conn.execute(
                    "ALTER TABLE resolver_requests "
                    "RENAME COLUMN biagent_task_id TO agent_task_id"
                )
            except sqlite3.OperationalError:
                # two processes may initialise the same file at once: the loser
                # of the race finds the column already renamed
                cols = {
                    row["name"]
                    for row in self._conn.execute("PRAGMA table_info(resolver_requests)")
                }
                if "agent_task_id" not in cols:
                    raise
        self._conn.execute("DROP INDEX IF EXISTS idx_resolver_requests_biagent")

    def _migrate(self) -> None:
        """Add columns introduced after the first schema version (idempotent)."""
        migrations: dict[str, dict[str, str]] = {
            "messages": {
                "task_id": "INTEGER",
                "handled_at": "TEXT",
                "note": "TEXT",
            },
            "jobs": {"locked_by": "TEXT"},
            "tasks": {
                "last_activation_at": "TEXT",
                "source_id": "TEXT",
                "outcome": "TEXT",
                "pr_url": "TEXT",
                "ready_at": "TEXT",
            },
            "operator_asks": {
                "image_url": "TEXT",
                "delivery_attempts": "INTEGER NOT NULL DEFAULT 0",
                "delivery_error": "TEXT",
                "delivery_next_at": "TEXT",
                "kind": "TEXT NOT NULL DEFAULT 'question'",
                "ref_type": "TEXT",
                "ref_id": "TEXT",
                "expected_hash": "TEXT",
                "closed_at": "TEXT",
                "close_reason": "TEXT",
                "closed_by": "TEXT",
            },
            "email_waits": {
                "send_id": "INTEGER",
                "account": "TEXT",
                "scan_since": "TEXT",
                "last_checked_uid": "INTEGER NOT NULL DEFAULT 0",
                "matched_uidvalidity": "TEXT",
                "timeout_at": "TEXT",
                "closed_by": "TEXT",
                "closed_at": "TEXT",
                "close_reason": "TEXT",
            },
            "resolver_reviews": {"asset_id": "TEXT", "image_url": "TEXT"},
            "resolver_illustrations": {"image_hash": "TEXT"},
            "sources": {
                "failure_count": "INTEGER NOT NULL DEFAULT 0",
                "last_ok_at": "TEXT",
                "last_checked_at": "TEXT",
            },
            "resolver_requests": {
                "requested_source_id": "TEXT",
                "profile_of": "TEXT",
                "api_url": "TEXT",
                "verification_query": "TEXT",
                "pr_url": "TEXT",
                "pr_state": "TEXT",
                "evidence": "TEXT",
                "closed_by": "TEXT",
            },
        }
        for table, columns in migrations.items():
            cols = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in cols:
                    try:
                        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                    except sqlite3.OperationalError as exc:
                        # two processes may initialise the same file at once: the
                        # loser of the race finds the column already added
                        if "duplicate column name" not in str(exc):
                            raise
        # the per-task mailbox index needs the migrated column, so it lives here
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id, recipient)"
        )
        marker = self._conn.execute(
            "SELECT value FROM kv WHERE key = 'source_requests_v2'"
        ).fetchone()
        if marker is None:
            self._migrate_source_requests_v2()
        # anti-duplicate constraints for the structured lifecycle (partial, so
        # legacy rows and closed requests never conflict)
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_resolver_requests_active_unique "
            "ON resolver_requests(resolver_task_id, source_id) "
            "WHERE status IN ('open', 'pr_open') AND source_id IS NOT NULL"
        )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_active_source_unique "
            "ON tasks(source_id) "
            "WHERE source_id IS NOT NULL AND status IN ('pending', 'running')"
        )
        # email waits / operator asks indexes depend on migrated columns
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_waits_send ON email_waits(send_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_operator_asks_task "
            "ON operator_asks(task_id, status)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_operator_asks_ref "
            "ON operator_asks(kind, ref_type, ref_id)"
        )
        self._migrate_email_deliveries_not_null()
        self._migrate_task_children_v1()
        self._migrate_email_wait_legacy_v1()
        # messages rebuilt by the task model: the old claim columns are dropped
        # from the schema; leave them in place (SQLite cannot easily drop), they
        # are simply never written again.

    def _migrate_email_deliveries_not_null(self) -> None:
        """Rebuild an early email_deliveries table with nullable idempotence keys.

        The table was introduced with this email model; an early build created
        ``uidvalidity``/``uid`` nullable, which lets NULL rows bypass the unique
        ``(wait_id, uidvalidity, uid)`` index.  New tables already carry NOT
        NULL; this rebuild is only for databases that opened with that early
        draft and preserves any rows with placeholder keys.
        """
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'email_deliveries'"
        ).fetchone()
        if exists is None:
            return
        cols = {
            row["name"]: row
            for row in self._conn.execute("PRAGMA table_info(email_deliveries)")
        }
        if "uidvalidity" not in cols or "uid" not in cols:
            raise RuntimeError(
                "migration email_deliveries : colonnes uidvalidity/uid absentes"
            )
        if cols["uidvalidity"]["notnull"] and cols["uid"]["notnull"]:
            return
        own_tx = not self._conn.in_transaction
        if own_tx:
            self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "ALTER TABLE email_deliveries RENAME TO email_deliveries_legacy"
            )
            self._conn.execute("DROP INDEX IF EXISTS idx_email_deliveries_uid_unique")
            self._conn.execute(
                "DROP INDEX IF EXISTS idx_email_deliveries_message_unique"
            )
            self._conn.execute(
                """CREATE TABLE email_deliveries (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    wait_id      INTEGER NOT NULL,
                    uidvalidity  TEXT NOT NULL,
                    uid          TEXT NOT NULL,
                    message_id   TEXT,
                    delivered_at TEXT NOT NULL
                )"""
            )
            self._conn.execute(
                """INSERT INTO email_deliveries
                   (id, wait_id, uidvalidity, uid, message_id, delivered_at)
                   SELECT id, wait_id,
                          COALESCE(uidvalidity, 'legacy'),
                          COALESCE(uid, 'legacy-' || id),
                          message_id, delivered_at
                   FROM email_deliveries_legacy"""
            )
            self._conn.execute("DROP TABLE email_deliveries_legacy")
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_email_deliveries_uid_unique "
                "ON email_deliveries(wait_id, uidvalidity, uid)"
            )
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_email_deliveries_message_unique "
                "ON email_deliveries(wait_id, message_id) "
                "WHERE message_id IS NOT NULL"
            )
        except Exception:
            if own_tx:
                self._conn.rollback()
            raise
        else:
            if own_tx:
                self._conn.commit()

    def _migrate_task_children_v1(self) -> None:
        """Close orphan/terminal task children once (marker ``task_children_v1``).

        Questions, email waits and active sends whose task is missing or
        terminal are closed with proof and their markers handled.  Children of
        a running/pending task stay untouched, as do already-closed rows.
        """
        marker = self._conn.execute(
            "SELECT value FROM kv WHERE key = 'task_children_v1'"
        ).fetchone()
        if marker is not None:
            return
        now = utcnow_iso()
        placeholders = ",".join("?" for _ in TASK_TERMINAL)
        task_ids: set[int] = set()
        queries = (
            """SELECT DISTINCT a.task_id FROM operator_asks a
               LEFT JOIN tasks t ON t.id = a.task_id
               WHERE a.status = 'pending'
                 AND (t.id IS NULL OR t.status IN ({ph}))""",
            """SELECT DISTINCT w.task_id FROM email_waits w
               LEFT JOIN tasks t ON t.id = w.task_id
               WHERE w.status = 'pending'
                 AND (t.id IS NULL OR t.status IN ({ph}))""",
            """SELECT DISTINCT s.task_id FROM email_sends s
               LEFT JOIN tasks t ON t.id = s.task_id
               WHERE s.status IN
                     ('draft', 'pending_approval', 'approved', 'sending')
                 AND (t.id IS NULL OR t.status IN ({ph}))""",
        )
        for query in queries:
            rows = self._conn.execute(
                query.format(ph=placeholders), tuple(TASK_TERMINAL)
            ).fetchall()
            task_ids.update(int(row["task_id"]) for row in rows)
        reason = "migration task_children_v1 : tâche terminale ou absente"
        for task_id in sorted(task_ids):
            self._close_children_locked(
                task_id,
                reason=reason,
                kinds=("ask", "wait", "send"),
                closed_by="task",
                now=now,
            )
        self._conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('task_children_v1', ?)",
            (json.dumps(now),),
        )

    def _migrate_email_wait_legacy_v1(self) -> None:
        """Normalize pending legacy waits with a bare-substring sender once.

        Old waits could store a sender substring (no ``@``) that no longer
        matches anything.  When another usable criterion (``in_reply_to`` or
        ``send_id``) exists, clear only the invalid ``from_address``.  Otherwise
        cancel the wait with proof, mark its marker handled and post a system
        wake message so the task cannot stay parked forever.  Marker
        ``email_wait_legacy_v1`` in ``kv`` makes this idempotent.
        """
        marker = self._conn.execute(
            "SELECT value FROM kv WHERE key = 'email_wait_legacy_v1'"
        ).fetchone()
        if marker is not None:
            return
        rows = self._conn.execute(
            """SELECT * FROM email_waits
               WHERE status = 'pending'
                 AND from_address IS NOT NULL
                 AND TRIM(from_address) != ''
               ORDER BY id ASC"""
        ).fetchall()
        from mnemosyne.mailwatch import _valid_from_criterion

        now = utcnow_iso()
        cleared_note = (
            "migration email_wait_legacy_v1 : critère from_address legacy "
            "effacé (adresse sans @)"
        )
        cancelled_reason = (
            "migration email_wait_legacy_v1 : critère expéditeur legacy "
            "invalide (sans @) et aucun autre critère valide"
        )
        for row in rows:
            from_text = str(row["from_address"] or "").strip()
            if _valid_from_criterion(from_text):
                continue
            task = self._conn.execute(
                "SELECT status FROM tasks WHERE id = ?", (int(row["task_id"]),)
            ).fetchone()
            active_task = task is not None and str(task["status"]) not in TASK_TERMINAL
            send_valid = False
            if row["send_id"] is not None:
                send_row = self._conn.execute(
                    "SELECT task_id, status FROM email_sends WHERE id = ?",
                    (int(row["send_id"]),),
                ).fetchone()
                send_valid = (
                    send_row is not None
                    and int(send_row["task_id"]) == int(row["task_id"])
                    and str(send_row["status"]) == "sent"
                )
            other_valid = bool(str(row["in_reply_to"] or "").strip()) or send_valid
            if other_valid and active_task:
                note = (
                    f"{row['note']} — {cleared_note}"
                    if row["note"]
                    else cleared_note
                )
                self._conn.execute(
                    """UPDATE email_waits
                       SET from_address = NULL, note = ?
                       WHERE id = ? AND status = 'pending'""",
                    (note, int(row["id"])),
                )
                continue
            self._conn.execute(
                """UPDATE email_waits
                   SET status = 'cancelled', closed_by = 'mailwatch',
                       closed_at = ?, close_reason = ?, note = ?
                   WHERE id = ? AND status = 'pending'""",
                (
                    now,
                    cancelled_reason,
                    f"{row['from_address']!r} : {cancelled_reason}",
                    int(row["id"]),
                ),
            )
            if row["marker_message_id"] is not None:
                self._conn.execute(
                    """UPDATE messages
                       SET status = 'handled', handled_at = ?, note = ?
                       WHERE id = ? AND status = 'pending'""",
                    (
                        now,
                        "attente e-mail fermée — migration email_wait_legacy_v1",
                        int(row["marker_message_id"]),
                    ),
                )
            if active_task:
                self._conn.execute(
                    """INSERT INTO messages
                       (task_id, sender, recipient, body, status, created_at)
                       VALUES (?, 'system', ?, ?, 'pending', ?)""",
                    (
                        int(row["task_id"]),
                        str(row["agent"]),
                        (
                            f"[EMAIL WAIT #{int(row['id'])} CLOSED]\n"
                            "L'attente e-mail legacy a été fermée par migration : "
                            f"critère expéditeur invalide ({row['from_address']!r}, "
                            "adresse complète ou @domaine requis) et aucun autre "
                            "critère valide (ni send_id ni in_reply_to).\n"
                            "La tâche est réactivée : relance wait_for_email avec "
                            "un critère valide ou poursuis sans attendre."
                        ),
                        now,
                    ),
                )
        self._conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('email_wait_legacy_v1', ?)",
            (json.dumps(now),),
        )

    def _close_children_locked(
        self,
        task_id: int,
        *,
        reason: str,
        kinds: tuple[str, ...],
        closed_by: str,
        now: str,
        include_sending: bool = True,
    ) -> tuple[dict[str, int], list[dict[str, Any]]]:
        """Close task children inside the caller's transaction (lock held).

        ``include_sending`` is True for terminal-task closure/migration (the
        task can never verify Gmail Sent again; the row is closed with proof and
        unblocks `begin_send`) and False for `close_wait_children` on a running
        task (the agent must check Gmail ``Envoyés`` before any resend).
        """
        counts = {"asks": 0, "waits": 0, "sends": 0, "markers": 0}
        closed_asks: list[dict[str, Any]] = []
        cleaned_reason = str(reason or "").strip() or "fermeture tâche"
        if "ask" in kinds:
            rows = self._conn.execute(
                """SELECT id, agent, kind, ref_type, ref_id, message_id
                   FROM operator_asks
                   WHERE task_id = ? AND status = 'pending'
                   ORDER BY created_at ASC, id ASC""",
                (int(task_id),),
            ).fetchall()
            for row in rows:
                cur = self._conn.execute(
                    """UPDATE operator_asks
                       SET status = 'cancelled', closed_at = ?, closed_by = ?,
                           close_reason = ?
                       WHERE id = ? AND status = 'pending'""",
                    (now, closed_by, cleaned_reason, row["id"]),
                )
                if cur.rowcount:
                    counts["asks"] += 1
                    closed_asks.append(dict(row))
                marker_id = row["message_id"]
                if marker_id is not None:
                    mark = self._conn.execute(
                        """UPDATE messages
                           SET status = 'handled', handled_at = ?, note = ?
                           WHERE id = ? AND status = 'pending'""",
                        (
                            now,
                            f"question fermée — {cleaned_reason}",
                            int(marker_id),
                        ),
                    )
                    counts["markers"] += int(mark.rowcount or 0)
        if "wait" in kinds:
            rows = self._conn.execute(
                """SELECT id, marker_message_id FROM email_waits
                   WHERE task_id = ? AND status = 'pending' ORDER BY id ASC""",
                (int(task_id),),
            ).fetchall()
            for row in rows:
                cur = self._conn.execute(
                    """UPDATE email_waits
                       SET status = 'cancelled', closed_by = ?, closed_at = ?,
                           close_reason = ?, note = COALESCE(note, ?)
                       WHERE id = ? AND status = 'pending'""",
                    (
                        closed_by,
                        now,
                        cleaned_reason,
                        cleaned_reason,
                        int(row["id"]),
                    ),
                )
                if cur.rowcount:
                    counts["waits"] += 1
                marker_id = row["marker_message_id"]
                if marker_id is not None:
                    mark = self._conn.execute(
                        """UPDATE messages
                           SET status = 'handled', handled_at = ?, note = ?
                           WHERE id = ? AND status = 'pending'""",
                        (
                            now,
                            f"attente e-mail fermée — {cleaned_reason}",
                            int(marker_id),
                        ),
                    )
                    counts["markers"] += int(mark.rowcount or 0)
        if "send" in kinds:
            statuses = ["draft", "pending_approval", "approved"]
            if include_sending:
                statuses.append("sending")
            placeholders = ",".join("?" for _ in statuses)
            cur = self._conn.execute(
                f"""UPDATE email_sends
                    SET status = 'cancelled', closed_at = ?, closed_by = ?,
                        close_reason = ?, updated_at = ?
                    WHERE task_id = ? AND status IN ({placeholders})
                      AND status != 'sending'""",
                (now, closed_by, cleaned_reason, now, int(task_id), *statuses),
            )
            counts["sends"] += int(cur.rowcount or 0)
            if include_sending:
                # A terminal/missing task can never check Gmail Sent again:
                # close the row with explicit proof so it cannot block every
                # future `begin_send` system-wide, while preserving evidence
                # that Gmail Sent must be checked before any resend.
                sending_reason = (
                    f"{cleaned_reason} — envoi en cours interrompu : vérifier "
                    "Gmail « Envoyés » avant tout nouvel envoi"
                )
                cur = self._conn.execute(
                    """UPDATE email_sends
                       SET status = 'cancelled', closed_at = ?, closed_by = ?,
                           close_reason = ?, updated_at = ?
                       WHERE task_id = ? AND status = 'sending'""",
                    (now, closed_by, sending_reason, now, int(task_id)),
                )
                counts["sends"] += int(cur.rowcount or 0)
        return counts, closed_asks

    def _emit_ask_closed(
        self, task_id: int, closed_asks: list[dict[str, Any]], *, reason: str, via: str
    ) -> None:
        if not closed_asks:
            return
        from mnemosyne.observatory import events

        for ask in closed_asks:
            events.record_for(
                self,
                f"task:{int(task_id)}",
                "ask.closed",
                {
                    "ask_id": ask["id"],
                    "task_id": int(task_id),
                    "agent": ask.get("agent"),
                    "kind": ask.get("kind"),
                    "status": "cancelled",
                    "reason": reason,
                    "closed_by": via,
                    "ref_type": ask.get("ref_type"),
                    "ref_id": ask.get("ref_id"),
                },
                actor=via,
            )

    def _catalog_available_sources(self) -> set[str]:
        """Ids/aliases available in the persisted catalog (enabled, unflagged)."""
        from mnemosyne.models import SourceDescriptor
        from mnemosyne.source_flags import active_flags

        try:
            flags = {str(source_id).strip().lower() for source_id in active_flags()}
        except Exception:  # noqa: BLE001 - a broken flag file must not break opening
            flags = set()
        available: set[str] = set()
        for row in self._conn.execute("SELECT descriptor FROM sources"):
            try:
                descriptor = SourceDescriptor(**json.loads(row["descriptor"] or "{}"))
            except Exception:  # noqa: BLE001 - ignore malformed persisted descriptors
                continue
            if not descriptor.enabled:
                continue
            canonical = str(descriptor.id).strip().lower()
            if not canonical or canonical in flags:
                continue
            available.add(canonical)
            for alias in descriptor.aliases:
                normalized = str(alias or "").strip().lower()
                if normalized and normalized not in flags:
                    available.add(normalized)
        return available

    def _arm_resolver_after_migration(self, resolver_task_id: int, now: str) -> None:
        """Arm a resolution left without active requests by the migration."""
        active = self._conn.execute(
            "SELECT 1 FROM resolver_requests WHERE resolver_task_id = ? "
            "AND status IN ('open', 'pr_open') LIMIT 1",
            (resolver_task_id,),
        ).fetchone()
        if active is not None:
            return
        task = self._conn.execute(
            "SELECT id, payload, ready_at FROM tasks WHERE id = ?",
            (resolver_task_id,),
        ).fetchone()
        if task is None or task["ready_at"] is not None:
            return
        try:
            payload = json.loads(task["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        _reset_resolver_budget_payload(payload)
        self._conn.execute(
            "UPDATE tasks SET payload = ?, ready_at = ? WHERE id = ?",
            (json.dumps(payload), now, resolver_task_id),
        )

    def _cancel_legacy_mission_in_migration(
        self, task_id: int, proof: str, now: str
    ) -> None:
        """Close a legacy Atelier mission whose legacy request is cancelled.

        Mirrors ``set_task_status`` (terminal task status, session closure and
        event) inside the migration transaction so the supervisor never picks
        the orphaned mission again.
        """
        task = self._conn.execute(
            "SELECT id, status, note FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task is None or task["status"] not in ("pending", "running"):
            return
        previous = str(task["status"])
        existing = str(task["note"] or "").strip()
        note = proof if not existing or proof in existing else f"{proof} — {existing}"
        note = note[:NOTE_MAX_CHARS]
        self._conn.execute(
            "UPDATE tasks SET status = 'cancelled', outcome = 'cancelled', "
            "finished_at = COALESCE(finished_at, ?), ready_at = NULL, note = ? "
            "WHERE id = ? AND status IN ('pending', 'running')",
            (now, note, task_id),
        )
        session_id = f"task:{task_id}"
        session = self._conn.execute(
            "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if session is not None:
            self._conn.execute(
                "UPDATE sessions SET status = 'cancelled', updated_at = ?, "
                "ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                (now, now, session_id),
            )
            self._conn.execute(
                "INSERT INTO events (session_id, ts, kind, actor, payload) "
                "VALUES (?, ?, 'task.status', 'orchestrator', ?)",
                (
                    session_id,
                    now,
                    json.dumps(
                        {
                            "from": previous,
                            "to": "cancelled",
                            "note": note[:280],
                            "migration": True,
                        }
                    ),
                ),
            )

    def _migrate_source_requests_v2(self) -> None:
        """Map legacy resolver_requests statuses to the finite-state lifecycle.

        Runs once inside one transaction, marked by ``kv/source_requests_v2``.
        Historical source ids are preserved; only status/evidence/closure change.
        Linked Atelier mission tasks still pending/running are cancelled with
        the requests so they cannot later finish ``added`` without a PR link.
        """
        now = utcnow_iso()
        available = self._catalog_available_sources()
        rows = self._conn.execute(
            "SELECT id, resolver_task_id, source_id, status, note, agent_task_id "
            "FROM resolver_requests "
            "WHERE status IN ('pending', 'running', 'review', 'done') "
            "ORDER BY id ASC"
        ).fetchall()
        affected: set[int] = set()
        cancelled_missions: set[int] = set()
        for row in rows:
            legacy = str(row["status"])
            source_id = str(row["source_id"] or "").strip().lower()
            if legacy in ("pending", "running", "review"):
                new_status = "cancelled"
                if legacy == "review":
                    proof = (
                        "migration v2 : ancienne demande review sans source "
                        "exploitable"
                    )
                else:
                    proof = "migration v2 : contrat legacy sans verification_query"
            else:  # legacy done
                if source_id in available:
                    new_status = "added"
                    proof = "migration v2 : source disponible au catalogue"
                else:
                    new_status = "abandoned"
                    proof = "migration v2 : source absente du catalogue"
            note = str(row["note"] or "").strip()
            evidence = {
                "summary": f"migration legacy {legacy} → {new_status}",
                "evidence": proof + (f" — {note}" if note else ""),
                "verification": None,
                "canonical_source_id": source_id if new_status == "added" else None,
                "pr_url": None,
                "legacy_status": legacy,
            }
            self._conn.execute(
                "UPDATE resolver_requests SET status = ?, "
                "completed_at = COALESCE(completed_at, ?), evidence = ?, "
                "closed_by = COALESCE(closed_by, 'migration') WHERE id = ?",
                (
                    new_status,
                    now,
                    json.dumps(evidence, ensure_ascii=False),
                    int(row["id"]),
                ),
            )
            affected.add(int(row["resolver_task_id"]))
            agent_task_id = row["agent_task_id"]
            if (
                new_status == "cancelled"
                and agent_task_id is not None
                and int(agent_task_id) not in cancelled_missions
            ):
                cancelled_missions.add(int(agent_task_id))
                mission_proof = (
                    f"migration v2 : mission de source #{int(agent_task_id)} "
                    f"annulée (demande legacy {legacy} → cancelled)"
                )
                self._cancel_legacy_mission_in_migration(
                    int(agent_task_id), mission_proof, now
                )
        for resolver_task_id in sorted(affected):
            self._arm_resolver_after_migration(resolver_task_id, now)
        self._conn.execute(
            "INSERT OR REPLACE INTO kv (key, value) VALUES ('source_requests_v2', ?)",
            (now,),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── sources ──────────────────────────────────────────────────────────
    def upsert_source(self, source_id: str, descriptor: dict, state: SourceState) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO sources (id, descriptor, state, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       descriptor = excluded.descriptor,
                       updated_at = excluded.updated_at""",
                (source_id, json.dumps(descriptor), state.value, utcnow_iso()),
            )
            self._conn.commit()

    def set_source_state(
        self, source_id: str, state: SourceState, last_error: str | None = None
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sources SET state = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (state.value, last_error, utcnow_iso(), source_id),
            )
            self._conn.commit()

    def record_source_success(self, source_id: str) -> None:
        """A real successful call: clear the failure streak and recover the state."""
        now = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """UPDATE sources
                   SET state = 'connected', last_error = NULL,
                       failure_count = 0, last_ok_at = ?,
                       last_checked_at = ?, updated_at = ?
                   WHERE id = ?""",
                (now, now, now, source_id),
            )
            self._conn.commit()

    def record_source_failure(
        self,
        source_id: str,
        error: str,
        *,
        threshold: int = 2,
    ) -> bool:
        """Register one failure, returning True only once the source is degraded.

        A single 403/429/timeout must not flip a healthy source to degraded: the
        state changes only after `threshold` consecutive failures. A successful
        call resets the streak via :meth:`record_source_success`.
        """
        now = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """UPDATE sources
                   SET failure_count = COALESCE(failure_count, 0) + 1,
                       last_error = ?,
                       last_checked_at = ?,
                       updated_at = ?,
                       state = CASE
                           WHEN COALESCE(failure_count, 0) + 1 >= ?
                           THEN 'degraded' ELSE state END
                   WHERE id = ?""",
                (error[:2000], now, now, max(1, int(threshold)), source_id),
            )
            row = self._conn.execute(
                "SELECT state, failure_count FROM sources WHERE id = ?",
                (source_id,),
            ).fetchone()
            self._conn.commit()
        return bool(row and row["state"] == SourceState.DEGRADED.value)

    # ── access incidents (harness blockers) ──────────────────────────────
    @staticmethod
    def _iso_age_seconds(value: str | None, now: str) -> float | None:
        if not value:
            return None
        try:
            then = datetime.fromisoformat(value)
            current = datetime.fromisoformat(now)
        except ValueError:
            return None
        if then.tzinfo is None:
            then = then.replace(tzinfo=UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        return (current - then).total_seconds()

    def record_access_incident(
        self,
        *,
        host: str,
        url: str,
        reason: str,
        status_code: int | None = None,
        source_id: str | None = None,
        task_id: int | None = None,
        notify_ttl_s: float = 3600.0,
        now: str | None = None,
    ) -> tuple[dict, bool]:
        """Upsert an access blocker and decide whether to notify the operator.

        The row is the durable source of truth: attempts, first/last seen,
        source/task context and notification time survive restarts.
        """
        now = now or utcnow_iso()
        host = (host or "").strip().lower()
        url = (url or "").strip()
        reason = (reason or "")[:2000]
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM access_incidents WHERE host = ? AND url = ?",
                (host, url),
            ).fetchone()
            if row is None:
                cur = self._conn.execute(
                    """INSERT INTO access_incidents
                       (host, url, reason, status_code, source_id, task_id,
                        status, attempts, first_seen, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, 'open', 1, ?, ?)""",
                    (host, url, reason, status_code, source_id, task_id, now, now),
                )
                incident_id = int(cur.lastrowid)
                should_notify = True
            else:
                incident_id = int(row["id"])
                age = self._iso_age_seconds(row["notified_at"], now)
                expired = age is None or age >= max(0.0, float(notify_ttl_s))
                was_resolved = str(row["status"] or "") == "resolved"
                should_notify = expired or was_resolved
                status = "open" if (should_notify or was_resolved) else str(row["status"])
                self._conn.execute(
                    """UPDATE access_incidents
                       SET reason = ?, status_code = ?,
                           source_id = COALESCE(?, source_id),
                           task_id = COALESCE(?, task_id),
                           status = ?, resolved_at = NULL, attempts = attempts + 1,
                           last_seen = ?
                       WHERE id = ?""",
                    (
                        reason,
                        status_code,
                        source_id,
                        task_id,
                        status,
                        now,
                        incident_id,
                    ),
                )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM access_incidents WHERE id = ?", (incident_id,)
            ).fetchone()
        return dict(updated), should_notify

    def get_access_incident(self, incident_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM access_incidents WHERE id = ?", (int(incident_id),)
            ).fetchone()
        return dict(row) if row else None

    def mark_access_incident_notified(self, incident_id: int, sent: bool) -> None:
        now = utcnow_iso()
        status = "notified" if sent else "open"
        with self._lock:
            self._conn.execute(
                """UPDATE access_incidents
                   SET notified_at = ?, status = ? WHERE id = ?""",
                (now, status, int(incident_id)),
            )
            self._conn.commit()

    def resolve_access_incident(self, incident_id: int) -> bool:
        now = utcnow_iso()
        with self._lock:
            cur = self._conn.execute(
                """UPDATE access_incidents
                   SET status = 'resolved', resolved_at = ?
                   WHERE id = ? AND status != 'resolved'""",
                (now, int(incident_id)),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def resolve_access_incident_url(self, host: str, url: str) -> bool:
        now = utcnow_iso()
        with self._lock:
            cur = self._conn.execute(
                """UPDATE access_incidents
                   SET status = 'resolved', resolved_at = ?
                   WHERE host = ? AND url = ? AND status != 'resolved'""",
                (now, (host or "").strip().lower(), (url or "").strip()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_access_incidents(self, *, status: str | None = None) -> list[dict]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM access_incidents WHERE status = ? ORDER BY last_seen DESC",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM access_incidents ORDER BY last_seen DESC"
                ).fetchall()
        return [dict(row) for row in rows]

    def get_source(self, source_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "descriptor": json.loads(row["descriptor"]),
            "state": row["state"],
            "last_error": row["last_error"],
            "failure_count": int(row["failure_count"] or 0),
            "last_ok_at": row["last_ok_at"],
            "last_checked_at": row["last_checked_at"],
            "updated_at": row["updated_at"],
        }

    def list_sources(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM sources ORDER BY id").fetchall()
        return [s for sid in (r["id"] for r in rows) if (s := self.get_source(sid))]

    # ── resolver golden dataset ───────────────────────────────────────────
    def upsert_resolver_golden(self, labels: list[Any]) -> int:
        """Insert/replace validated GoldenSentence labels (returns the count)."""
        written = 0
        with self._lock:
            for label in labels:
                payload = (
                    label.model_dump()
                    if hasattr(label, "model_dump")
                    else dict(label)
                )
                segment_id = str(payload.get("id") or "")
                video = payload.get("video") or {}
                gold = payload.get("gold") or {}
                if not segment_id:
                    continue
                self._conn.execute(
                    """INSERT INTO resolver_golden
                       (segment_id, video_id, status, payload, updated_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(segment_id) DO UPDATE SET
                           video_id = excluded.video_id,
                           status = excluded.status,
                           payload = excluded.payload,
                           updated_at = excluded.updated_at""",
                    (
                        segment_id,
                        str(video.get("id") or ""),
                        str(gold.get("status") or ""),
                        json.dumps(payload, ensure_ascii=False),
                        utcnow_iso(),
                    ),
                )
                written += 1
            self._conn.commit()
        return written

    def resolver_golden_stats(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM resolver_golden GROUP BY status"
            ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}

    def resolver_golden_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM resolver_golden").fetchone()
        return int(row["n"]) if row else 0

    def list_resolver_golden(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM resolver_golden ORDER BY segment_id LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    # ── resolver source requests (resolver -> agent dependencies) ───────
    def resolver_requests(self, resolver_task_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_requests WHERE resolver_task_id = ? "
                "ORDER BY id ASC",
                (resolver_task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def has_pr_open_requests(self) -> bool:
        """True when at least one source request waits on an open PR."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM resolver_requests WHERE status = 'pr_open' LIMIT 1"
            ).fetchone()
        return row is not None

    def pr_open_requests(self) -> list[dict]:
        """Every source request waiting on a PR merge (oldest first)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_requests WHERE status = 'pr_open' "
                "ORDER BY id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def all_resolver_requests(self) -> list[dict]:
        """Every resolver→agent dependency, for the Atelier board."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_requests ORDER BY id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_resolver_requests(self, resolver_task_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_requests WHERE resolver_task_id = ? "
                "AND status IN ('open', 'pr_open') "
                "ORDER BY id ASC",
                (resolver_task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def task_waiting_on_sources(self, resolver_task_id: int) -> bool:
        return bool(self.pending_resolver_requests(resolver_task_id))

    def delete_task_resolver_requests(self, task_id: int) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM resolver_requests WHERE resolver_task_id = ?", (task_id,)
            )
            self._conn.commit()
            return cur.rowcount

    def get_resolver_golden(self, segment_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM resolver_golden WHERE segment_id = ?",
                (segment_id,),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    # ── resolver corpus (sentences to process, no gold label required) ────
    def upsert_resolver_corpus(self, entries: list[dict]) -> int:
        written = 0
        with self._lock:
            for entry in entries:
                segment_id = str(entry.get("id") or "").strip()
                if not segment_id:
                    continue
                video = entry.get("video") or {}
                self._conn.execute(
                    """INSERT INTO resolver_corpus
                       (segment_id, video_id, text, payload, updated_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(segment_id) DO UPDATE SET
                           video_id = excluded.video_id,
                           text = excluded.text,
                           payload = excluded.payload,
                           updated_at = excluded.updated_at""",
                    (
                        segment_id,
                        str(video.get("id") or ""),
                        str(entry.get("text") or ""),
                        json.dumps(entry, ensure_ascii=False),
                        utcnow_iso(),
                    ),
                )
                written += 1
            self._conn.commit()
        return written

    def get_resolver_corpus(self, segment_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM resolver_corpus WHERE segment_id = ?",
                (segment_id,),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def resolver_corpus_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM resolver_corpus").fetchone()
        return int(row["n"]) if row else 0

    def list_resolver_corpus(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM resolver_corpus ORDER BY segment_id LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def list_resolver_video_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT video_id FROM resolver_corpus "
                "WHERE video_id <> '' ORDER BY video_id"
            ).fetchall()
        return [str(row["video_id"]) for row in rows]

    def list_resolver_corpus_for_video(self, video_id: str) -> list[dict]:
        """Every corpus segment of one video, ordered by its start time."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM resolver_corpus WHERE video_id = ?",
                (video_id,),
            ).fetchall()
        payloads = []
        for row in rows:
            try:
                payloads.append(json.loads(row["payload"]))
            except ValueError:
                continue
        return sorted(
            payloads,
            key=lambda payload: (
                float(payload.get("start_s") or 0.0),
                str(payload.get("id") or ""),
            ),
        )

    def resolver_corpus_window(
        self, video_id: str, *, start_s: float, end_s: float, limit: int = 20
    ) -> list[dict]:
        """Segments overlapping [start_s, end_s], capped and ordered."""
        segments = self.list_resolver_corpus_for_video(video_id)
        selected = [
            segment
            for segment in segments
            if float(segment.get("end_s") or 0.0) >= start_s
            and float(segment.get("start_s") or 0.0) <= end_s
        ]
        return selected[: max(1, int(limit))]

    def search_resolver_corpus(
        self, video_id: str, query: str, *, limit: int = 8
    ) -> list[dict]:
        """Simple, accent-tolerant-enough transcript search (casefold + tokens)."""
        needle = query.strip().casefold()
        if not needle:
            return []
        tokens = [token for token in needle.split() if len(token) >= 3]
        segments = self.list_resolver_corpus_for_video(video_id)
        scored: list[tuple[int, dict]] = []
        for segment in segments:
            text = str(segment.get("text") or "").casefold()
            if needle in text:
                score = 100
            elif tokens and all(token in text for token in tokens):
                score = 50 + len(tokens)
            elif tokens and any(token in text for token in tokens):
                score = 10 + sum(1 for token in tokens if token in text)
            else:
                continue
            scored.append((score, segment))
        scored.sort(
            key=lambda item: (
                -item[0],
                float(item[1].get("start_s") or 0.0),
            )
        )
        return [segment for _score, segment in scored[: max(1, int(limit))]]

    def get_video_context(self, video_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM video_contexts WHERE video_id = ?", (video_id,)
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            data["outline"] = json.loads(data.get("outline") or "[]")
        except ValueError:
            data["outline"] = []
        try:
            data["meta"] = json.loads(data.get("meta") or "{}")
        except ValueError:
            data["meta"] = {}
        return data

    def upsert_video_context(
        self,
        video_id: str,
        *,
        title: str,
        duration_s: float | None,
        summary: str,
        outline: list[dict] | None = None,
        meta: dict | None = None,
        model: str | None = None,
    ) -> None:
        now = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """INSERT INTO video_contexts
                   (video_id, title, duration_s, summary, outline, meta, model,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(video_id) DO UPDATE SET
                       title = excluded.title,
                       duration_s = excluded.duration_s,
                       summary = excluded.summary,
                       outline = excluded.outline,
                       meta = excluded.meta,
                       model = excluded.model,
                       updated_at = excluded.updated_at""",
                (
                    video_id,
                    title,
                    duration_s,
                    summary,
                    json.dumps(outline or [], ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    model,
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def open_resolver_task(self, segment_id: str) -> int | None:
        """Id of a pending/running resolver task for this sentence, if any."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT id, payload FROM tasks
                   WHERE start_agent = 'resolver' AND status IN ('pending', 'running')"""
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                continue
            if payload.get("segment_id") == segment_id:
                return int(row["id"])
        return None

    def next_corpus_sentence(self) -> dict | None:
        """First corpus sentence that never got a resolver task (feeder)."""
        with self._lock:
            used: set[str] = set()
            for row in self._conn.execute(
                "SELECT payload FROM tasks WHERE start_agent = 'resolver'"
            ):
                try:
                    payload = json.loads(row["payload"] or "{}")
                except ValueError:
                    continue
                segment_id = payload.get("segment_id")
                if segment_id:
                    used.add(str(segment_id))
            rows = self._conn.execute(
                "SELECT segment_id, payload FROM resolver_corpus ORDER BY segment_id"
            ).fetchall()
        for row in rows:
            if row["segment_id"] in used:
                continue
            try:
                return json.loads(row["payload"])
            except ValueError:
                continue
        return None

    def record_resolver_result(
        self,
        resolver_task_id: int,
        *,
        segment_id: str | None,
        status: str,
        asset_id: str | None = None,
        evidence: str | None = None,
    ) -> None:
        if status not in ("match", "partial", "no_match", "ambiguous"):
            raise ValueError("invalid resolver result status")
        with self._lock:
            self._conn.execute(
                """INSERT INTO resolver_results
                   (resolver_task_id, segment_id, status, asset_id, evidence, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(resolver_task_id) DO UPDATE SET
                       segment_id = excluded.segment_id,
                       status = excluded.status,
                       asset_id = excluded.asset_id,
                       evidence = excluded.evidence,
                       updated_at = excluded.updated_at""",
                (resolver_task_id, segment_id, status, asset_id, evidence, utcnow_iso()),
            )
            self._conn.commit()

    def get_resolver_result(self, resolver_task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resolver_results WHERE resolver_task_id = ?",
                (resolver_task_id,),
            ).fetchone()
        return dict(row) if row else None

    # ── operator review (provisional illustration -> human verdict) ───────
    def record_resolver_review(
        self,
        resolver_task_id: int,
        *,
        ask_id: str | None,
        decision: str,
        asset_id: str | None = None,
        image_url: str | None = None,
        notes: str | None = None,
    ) -> int:
        if decision not in ("valide", "refuse", "ambigu"):
            raise ValueError("invalid resolver review decision")
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO resolver_reviews
                   (resolver_task_id, ask_id, decision, asset_id, image_url,
                    notes, reviewed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    resolver_task_id,
                    ask_id,
                    decision,
                    asset_id,
                    image_url,
                    notes,
                    utcnow_iso(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_resolver_reviews(self, resolver_task_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_reviews WHERE resolver_task_id = ? "
                "ORDER BY reviewed_at ASC, id ASC",
                (resolver_task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_resolver_review(self, resolver_task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resolver_reviews WHERE resolver_task_id = ? "
                "ORDER BY reviewed_at DESC, id DESC LIMIT 1",
                (resolver_task_id,),
            ).fetchone()
        return dict(row) if row else None

    # ── keyword judge results (calibration / audit) ──────────────────────
    def record_resolver_judgements(
        self, resolver_task_id: int, judgements: list[dict]
    ) -> int:
        if not judgements:
            return 0
        now = utcnow_iso()
        with self._lock:
            self._conn.executemany(
                """INSERT INTO resolver_judgements
                   (resolver_task_id, asset_id, model, total, max_total,
                    keywords, date_label, date_probability, uncertain, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        resolver_task_id,
                        str(item.get("asset_id") or ""),
                        item.get("model"),
                        float(item.get("total") or 0),
                        float(item.get("max_total") or 0),
                        json.dumps(item.get("keywords") or [], ensure_ascii=False),
                        item.get("date_label"),
                        item.get("date_probability"),
                        1 if item.get("uncertain") else 0,
                        now,
                    )
                    for item in judgements
                ],
            )
            self._conn.commit()
        return len(judgements)

    def list_resolver_judgements(self, resolver_task_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_judgements WHERE resolver_task_id = ? "
                "ORDER BY created_at DESC, id DESC",
                (resolver_task_id,),
            ).fetchall()
        return [dict(row) for row in rows]


    # ── chosen illustration (one image per resolution, one use per image) ──
    def _illustration_row(self, row: Any) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        try:
            data["quality"] = json.loads(data.get("quality") or "[]")
        except ValueError:
            data["quality"] = []
        return data

    def get_resolver_illustration_by_url(self, image_url: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resolver_illustrations WHERE image_url = ?",
                (image_url,),
            ).fetchone()
        return self._illustration_row(row)

    def get_resolver_illustration_by_asset(self, asset_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resolver_illustrations WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
        return self._illustration_row(row)

    def get_resolver_illustration_for_task(self, resolver_task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM resolver_illustrations WHERE resolver_task_id = ?",
                (resolver_task_id,),
            ).fetchone()
        return self._illustration_row(row)

    def delete_resolver_illustration_for_task(self, resolver_task_id: int) -> None:
        """Drop a provisional illustration when the final verdict is no_match/ambiguous."""
        with self._lock:
            self._conn.execute(
                "DELETE FROM resolver_illustrations WHERE resolver_task_id = ?",
                (resolver_task_id,),
            )
            self._conn.commit()

    def list_resolver_illustrations(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM resolver_illustrations ORDER BY id DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [self._illustration_row(row) for row in rows]  # type: ignore[misc]

    def list_resolver_results_overview(self) -> list[dict]:
        """Resolver verdicts + chosen image + latest operator review.

        One row per resolver task, including no_match results without an image.
        The observatory uses this for the read-only « Résultats » gallery.
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT
                       r.resolver_task_id,
                       r.segment_id AS result_segment_id,
                       r.status,
                       r.asset_id AS result_asset_id,
                       r.evidence AS result_evidence,
                       r.updated_at AS result_updated_at,
                       i.segment_id AS illustration_segment_id,
                       i.sentence,
                       i.context,
                       i.image_url,
                       i.image_context,
                       i.page_url,
                       i.source_id,
                       i.content_type,
                       i.image_format,
                       i.width,
                       i.height,
                       i.image_bytes,
                       i.image_hash,
                       i.quality,
                       i.evidence AS illustration_evidence,
                       i.created_at AS illustration_created_at,
                       i.updated_at AS illustration_updated_at,
                       rv.decision AS review_decision,
                       rv.notes AS review_notes,
                       rv.reviewed_at AS review_at
                   FROM resolver_results r
                   LEFT JOIN resolver_illustrations i
                     ON i.resolver_task_id = r.resolver_task_id
                   LEFT JOIN resolver_reviews rv
                     ON rv.id = (
                       SELECT id FROM resolver_reviews x
                       WHERE x.resolver_task_id = r.resolver_task_id
                       ORDER BY x.reviewed_at DESC, x.id DESC LIMIT 1
                     )
                   ORDER BY COALESCE(i.updated_at, r.updated_at) DESC,
                            r.resolver_task_id DESC"""
            ).fetchall()
        out: list[dict] = []
        for row in rows:
            data = dict(row)
            try:
                data["quality"] = json.loads(data.get("quality") or "[]")
            except ValueError:
                data["quality"] = []
            out.append(data)
        return out

    def resolver_illustration_hashes(
        self, exclude_task_id: int | None = None
    ) -> list[dict]:
        """Hashes of recorded images, for near-duplicate checks."""
        with self._lock:
            if exclude_task_id is None:
                rows = self._conn.execute(
                    "SELECT resolver_task_id, segment_id, sentence, image_url, "
                    "source_key, image_hash FROM resolver_illustrations "
                    "WHERE image_hash IS NOT NULL"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT resolver_task_id, segment_id, sentence, image_url, "
                    "source_key, image_hash FROM resolver_illustrations "
                    "WHERE image_hash IS NOT NULL AND resolver_task_id != ?",
                    (exclude_task_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def upsert_resolver_illustration(
        self,
        resolver_task_id: int,
        *,
        segment_id: str | None,
        sentence: str,
        context: str,
        image_url: str,
        image_context: str,
        source_key: str | None = None,
        source_kind: str | None = None,
        asset_id: str | None = None,
        page_url: str | None = None,
        source_id: str | None = None,
        content_type: str | None = None,
        image_format: str | None = None,
        width: int | None = None,
        height: int | None = None,
        image_bytes: int | None = None,
        image_hash: str | None = None,
        quality: list[dict] | None = None,
        evidence: str | None = None,
    ) -> int:
        now = utcnow_iso()
        try:
            with self._lock:
                self._conn.execute(
                    """INSERT INTO resolver_illustrations
                       (resolver_task_id, segment_id, sentence, context, image_url,
                        image_context, source_key, source_kind, asset_id, page_url,
                        source_id, content_type, image_format, width, height,
                        image_bytes, image_hash, quality, evidence, created_at,
                        updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(resolver_task_id) DO UPDATE SET
                           segment_id = excluded.segment_id,
                           sentence = excluded.sentence,
                           context = excluded.context,
                           image_url = excluded.image_url,
                           image_context = excluded.image_context,
                           source_key = excluded.source_key,
                           source_kind = excluded.source_kind,
                           asset_id = excluded.asset_id,
                           page_url = excluded.page_url,
                           source_id = excluded.source_id,
                           content_type = excluded.content_type,
                           image_format = excluded.image_format,
                           width = excluded.width,
                           height = excluded.height,
                           image_bytes = excluded.image_bytes,
                           image_hash = excluded.image_hash,
                           quality = excluded.quality,
                           evidence = excluded.evidence,
                           updated_at = excluded.updated_at""",
                    (
                        resolver_task_id,
                        segment_id,
                        sentence,
                        context,
                        image_url,
                        image_context,
                        source_key,
                        source_kind,
                        asset_id or None,
                        page_url or None,
                        source_id or None,
                        content_type,
                        image_format,
                        width,
                        height,
                        image_bytes,
                        image_hash,
                        json.dumps(quality or [], ensure_ascii=False),
                        evidence,
                        now,
                        now,
                    ),
                )
                self._conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                "cette image est déjà utilisée par une autre résolution"
            ) from exc
        row = self.get_resolver_illustration_for_task(resolver_task_id)
        if row is None:  # pragma: no cover - defensive
            raise RuntimeError("illustration non enregistrée")
        return int(row["id"])

    # ── jobs ─────────────────────────────────────────────────────────────
    def enqueue(self, job: Job) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO jobs (kind, payload, state, priority, attempts, max_attempts, run_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    job.kind,
                    json.dumps(job.payload),
                    JobState.PENDING.value,
                    job.priority,
                    job.attempts,
                    job.max_attempts,
                    job.run_at,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_job(self, job_id: int) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def claim_due_jobs(self, now: str, limit: int) -> list[Job]:
        """Atomically claim up to `limit` due jobs, marking them RUNNING."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM jobs
                   WHERE state = ? AND run_at <= ?
                   ORDER BY priority ASC, id ASC
                   LIMIT ?""",
                (JobState.PENDING.value, now, limit),
            ).fetchall()
            claimed: list[Job] = []
            for row in rows:
                cur = self._conn.execute(
                    """UPDATE jobs SET state = ?, locked_at = ?, locked_by = ?
                       WHERE id = ? AND state = ?""",
                    (
                        JobState.RUNNING.value,
                        now,
                        _claim_owner(f"job:{row['kind']}"),
                        row["id"],
                        JobState.PENDING.value,
                    ),
                )
                if cur.rowcount:
                    claimed.append(_row_to_job(row))
            self._conn.commit()
        return claimed

    def complete_job(self, job_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET state = ?, locked_at = NULL WHERE id = ?",
                (JobState.DONE.value, job_id),
            )
            self._conn.commit()

    def reschedule_job(self, job_id: int, run_at: str, error: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE jobs SET state = ?, run_at = ?, attempts = attempts + 1,
                       last_error = ?, locked_at = NULL WHERE id = ?""",
                (JobState.PENDING.value, run_at, error, job_id),
            )
            self._conn.commit()

    def fail_job(self, job_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET state = ?, last_error = ?, locked_at = NULL WHERE id = ?",
                (JobState.FAILED.value, error, job_id),
            )
            self._conn.commit()

    def recover_stale_jobs(self, cutoff: str) -> int:
        """Return stuck RUNNING jobs to PENDING (crash recovery).

        A job is stuck when it has been RUNNING longer than `cutoff`, or when the
        process that claimed it no longer exists (killed session / dead container
        process) — the second case is what makes recovery immediate instead of
        waiting for the whole stale window.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, locked_at, locked_by FROM jobs WHERE state = ?",
                (JobState.RUNNING.value,),
            ).fetchall()
            recovered = 0
            for row in rows:
                if (
                    row["locked_at"] is None
                    or row["locked_at"] < cutoff
                    or _owner_is_dead(row["locked_by"])
                ):
                    cur = self._conn.execute(
                        """UPDATE jobs SET state = ?, locked_at = NULL, locked_by = NULL
                           WHERE id = ? AND state = ?""",
                        (JobState.PENDING.value, row["id"], JobState.RUNNING.value),
                    )
                    recovered += cur.rowcount
            self._conn.commit()
            return recovered

    def accelerate_pending_job(self, kind: str, run_at: str | None = None) -> bool:
        """Bring the oldest pending job of `kind` forward; False if none."""
        when = run_at or utcnow_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM jobs WHERE kind = ? AND state = ? "
                "ORDER BY run_at ASC, id ASC LIMIT 1",
                (kind, JobState.PENDING.value),
            ).fetchone()
            if row is None:
                return False
            cur = self._conn.execute(
                "UPDATE jobs SET run_at = ? WHERE id = ? AND state = ?",
                (when, int(row["id"]), JobState.PENDING.value),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_pending_jobs(self, kind: str) -> int:
        """Delete pending jobs of `kind` (disabled feature cleanup)."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM jobs WHERE kind = ? AND state = ?",
                (kind, JobState.PENDING.value),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def has_open_job(self, kind: str, source_id: str | None = None) -> bool:
        """True if a pending/running job of `kind` exists.

        With `source_id`, match that source; without it (singleton recurring jobs
        like `journal`/`warmup`), match any open job of the kind.
        """
        with self._lock:
            if source_id is not None:
                pattern = f'%"source_id": "{_like_escape(source_id)}"%'
                row = self._conn.execute(
                    """SELECT 1 FROM jobs
                       WHERE kind = ? AND state IN (?, ?) AND payload LIKE ? ESCAPE '\\'
                       LIMIT 1""",
                    (kind, JobState.PENDING.value, JobState.RUNNING.value, pattern),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """SELECT 1 FROM jobs
                       WHERE kind = ? AND state IN (?, ?) LIMIT 1""",
                    (kind, JobState.PENDING.value, JobState.RUNNING.value),
                ).fetchone()
        return row is not None

    def prune_duplicate_jobs(self) -> int:
        """Delete duplicate PENDING jobs sharing (kind, payload), keeping the oldest."""
        pending = JobState.PENDING.value
        with self._lock:
            cur = self._conn.execute(
                """DELETE FROM jobs
                   WHERE state = ? AND id NOT IN (
                       SELECT MIN(id) FROM jobs WHERE state = ? GROUP BY kind, payload
                   )""",
                (pending, pending),
            )
            self._conn.commit()
            return cur.rowcount

    def prune_done_jobs(self, before_iso: str) -> int:
        """Delete finished jobs **and their job sessions/events**.

        Keeping the job rows small is not enough: the observatory sessions and
        their events are the real weight (20 MB of events on 2026-11-25).
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE state = ? AND run_at < ?",
                (JobState.DONE.value, before_iso),
            ).fetchall()
            job_ids = [int(row["id"]) for row in rows]
            self._delete_job_sessions(job_ids)
            cur = self._conn.execute(
                "DELETE FROM jobs WHERE state = ? AND run_at < ?",
                (JobState.DONE.value, before_iso),
            )
            self._conn.commit()
            self._prune_orphan_job_sessions_locked()
            return cur.rowcount

    def _delete_job_sessions(self, job_ids: list[int]) -> None:
        """Delete job sessions/events for the given job ids (lock held)."""
        if not job_ids:
            return
        session_ids = [f"job:{job_id}" for job_id in job_ids]
        placeholders = ",".join("?" for _ in session_ids)
        self._conn.execute(
            f"DELETE FROM events WHERE session_id IN ({placeholders})", session_ids
        )
        self._conn.execute(
            f"DELETE FROM sessions WHERE id IN ({placeholders})", session_ids
        )

    def _prune_orphan_job_sessions_locked(self) -> int:
        """Delete job sessions whose job row no longer exists (lock held)."""
        rows = self._conn.execute(
            "SELECT id FROM sessions WHERE family = 'job' AND id LIKE 'job:%' "
            "AND CAST(SUBSTR(id, 5) AS INTEGER) NOT IN (SELECT id FROM jobs)"
        ).fetchall()
        session_ids = [str(row["id"]) for row in rows]
        if not session_ids:
            return 0
        placeholders = ",".join("?" for _ in session_ids)
        self._conn.execute(
            f"DELETE FROM events WHERE session_id IN ({placeholders})", session_ids
        )
        self._conn.execute(
            f"DELETE FROM sessions WHERE id IN ({placeholders})", session_ids
        )
        self._conn.commit()
        return len(session_ids)

    def count_jobs(self, state: JobState | None = None) -> int:
        with self._lock:
            if state:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM jobs WHERE state = ?", (state.value,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()
        return int(row["n"]) if row else 0

    # ── counters / kv ────────────────────────────────────────────────────
    def incr_counter(self, key: str, amount: int = 1) -> int:
        with self._lock:
            self._conn.execute(
                """INSERT INTO counters (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = value + ?""",
                (key, amount, amount),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT value FROM counters WHERE key = ?", (key,)
            ).fetchone()
        return int(row["value"]) if row else 0

    def get_counter(self, key: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM counters WHERE key = ?", (key,)
            ).fetchone()
        return int(row["value"]) if row else 0

    # ── discoveries (candidate providers, P3) ────────────────────────────
    def save_discoveries(self, records: list) -> int:
        """Insert candidate providers, ignoring already-known ones. Returns new count."""
        new = 0
        with self._lock:
            for record in records:
                cur = self._conn.execute(
                    """INSERT INTO discoveries (id, host, data, source, created_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(id) DO NOTHING""",
                    (
                        record.id,
                        record.host,
                        record.model_dump_json(),
                        record.source,
                        utcnow_iso(),
                    ),
                )
                new += cur.rowcount
            self._conn.commit()
        return new

    def list_discoveries(self, status: str | None = None) -> list:
        from mnemosyne.discovery.models import DiscoveryRecord

        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM discoveries ORDER BY created_at DESC"
            ).fetchall()
        records = [DiscoveryRecord.model_validate_json(r["data"]) for r in rows]
        if status is not None:
            records = [r for r in records if r.status == status]
        return records

    def set_discovery_status(self, discovery_id: str, status: str) -> None:
        from mnemosyne.discovery.models import DiscoveryRecord

        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM discoveries WHERE id = ?", (discovery_id,)
            ).fetchone()
            if not row:
                return
            record = DiscoveryRecord.model_validate_json(row["data"])
            record.status = status
            self._conn.execute(
                "UPDATE discoveries SET data = ? WHERE id = ?",
                (record.model_dump_json(), discovery_id),
            )
            self._conn.commit()

    def count_discoveries(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM discoveries").fetchone()
        return int(row["n"]) if row else 0

    # ── task queue (agents) ─────────────────────────────────────────────
    def enqueue_task(
        self, start_agent: str, objective: str, turn_cap: int | None = None,
        payload: dict | None = None,
    ) -> int:
        """Create a queue entry (and its observatory session)."""
        now = utcnow_iso()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO tasks (start_agent, objective, turn_cap, payload, status, created_at)
                   VALUES (?, ?, ?, ?, 'pending', ?)""",
                (start_agent, objective, turn_cap,
                 json.dumps(payload) if payload else None, now),
            )
            task_id = int(cur.lastrowid)
            self._open_task_session(task_id, start_agent, objective, turn_cap, payload, now)
            self._conn.commit()
            return task_id

    def _open_task_session(
        self, task_id: int, start_agent: str, objective: str,
        turn_cap: int | None, payload: dict | None, created_at: str,
    ) -> str:
        """Materialize a task as a session + its first event (lock held)."""
        session_id = f"task:{task_id}"
        kind = (payload or {}).get("kind")
        session_type = str(kind) if kind else start_agent
        title = (objective.strip().splitlines() or ["(sans objectif)"])[0][:300]
        self._conn.execute(
            """INSERT OR IGNORE INTO sessions
                   (id, family, type, title, agent, status, notable, started_at,
                    updated_at, meta)
               VALUES (?, 'task', ?, ?, ?, 'pending', 1, ?, ?, ?)""",
            (
                session_id, session_type, title, start_agent, created_at, created_at,
                json.dumps(
                    {
                        "task_id": task_id,
                        "turn_cap": turn_cap,
                        "payload": payload or {},
                        "objective": objective[:4000],
                    }
                ),
            ),
        )
        self._conn.execute(
            "INSERT INTO events (session_id, ts, kind, actor, payload) "
            "VALUES (?, ?, 'session.created', 'orchestrator', ?)",
            (
                session_id, created_at,
                json.dumps(
                    {"family": "task", "type": session_type, "agent": start_agent,
                     "title": title}
                ),
            ),
        )
        return session_id

    def next_task(
        self,
        agents: tuple[str, ...] | None = None,
        *,
        warmup: bool | None = None,
        exclude_ids: set[int] | None = None,
    ) -> dict | None:
        """The task to work on.

        Priority: the task worked on most recently continues (its session is
        warm); then running tasks with a pending answer/agent-message (oldest
        activation first); then new pending tasks (FIFO). Tasks waiting on the
        operator, an email or resolver source-requests are SKIPPED — a parked
        task costs nothing and never blocks the queue; its answer wakes it back
        into the running set.

        ``agents`` restricts the selection to a family (e.g. the agency job
        passes coder/browser, the resolver job passes resolver). ``warmup``
        restricts to warmup tasks (True) or excludes them (False).
        """
        parked = (
            "(EXISTS (SELECT 1 FROM messages m WHERE m.task_id = t.id "
            "AND m.status = 'pending' AND m.recipient = 'operator') "
            "OR ((EXISTS (SELECT 1 FROM email_waits w WHERE w.task_id = t.id "
            "AND w.status = 'pending') "
            "OR EXISTS (SELECT 1 FROM resolver_requests r "
            "WHERE r.resolver_task_id = t.id "
            "AND r.status IN ('open', 'pr_open'))) "
            "AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.task_id = t.id "
            "AND m.status = 'pending' "
            "AND m.recipient IN ('coder', 'browser', 'resolver'))))"
        )
        agent_clause = ""
        params: list[object] = []
        if agents:
            placeholders = ",".join("?" for _ in agents)
            agent_clause = f"AND t.start_agent IN ({placeholders})"
            params = list(agents)
        exclude_clause = ""
        if exclude_ids:
            excluded = sorted(int(task_id) for task_id in exclude_ids)
            placeholders = ",".join("?" for _ in excluded)
            exclude_clause = f"AND t.id NOT IN ({placeholders})"
            params.extend(excluded)
        warmup_clause = ""
        if warmup is True:
            warmup_clause = (
                "AND (t.payload LIKE '%\"kind\": \"warmup\"%' "
                "OR t.payload LIKE '%\"kind\":\"warmup\"%')"
            )
        elif warmup is False:
            warmup_clause = (
                "AND COALESCE(t.payload, '') NOT LIKE '%\"kind\": \"warmup\"%' "
                "AND COALESCE(t.payload, '') NOT LIKE '%\"kind\":\"warmup\"%'"
            )
        with self._lock:
            row = self._conn.execute(
                f"""SELECT * FROM tasks t WHERE t.status = 'running'
                    AND NOT ({parked})
                    {agent_clause}
                    {warmup_clause}
                    {exclude_clause}
                    ORDER BY COALESCE(t.last_activation_at, t.created_at) DESC,
                             t.id ASC
                    LIMIT 1""",
                params,
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    f"""SELECT * FROM tasks t WHERE t.status = 'pending'
                        {agent_clause}
                        {warmup_clause}
                        {exclude_clause}
                        ORDER BY t.id ASC LIMIT 1""",
                    params,
                ).fetchone()
        return dict(row) if row else None

    def get_task(self, task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def update_task_payload(self, task_id: int, payload: dict) -> None:
        """Replace a task payload (resolver progress survives activations)."""
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET payload = ? WHERE id = ?",
                (json.dumps(payload), task_id),
            )
            self._conn.commit()

    # ── resolver progressive wake-up ─────────────────────────────────────
    def reset_resolver_budgets(self, task_id: int) -> bool:
        """Give a resolution a fresh per-attempt budget, keeping its assets.

        Called when a new source is ready and when a crash/restart resumes a
        resolver task with no incoming message. The provenance cache and the
        source perimeter survive; only the counters reset.
        """
        task = self.get_task(task_id)
        if task is None:
            return False
        try:
            payload = json.loads(task.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        _reset_resolver_budget_payload(payload)
        self.update_task_payload(task_id, payload)
        return True

    def set_resolver_ready(self, task_id: int) -> None:
        """Mark a parked resolution as ready to be woken on the next tick."""
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET ready_at = COALESCE(ready_at, ?) WHERE id = ?",
                (utcnow_iso(), task_id),
            )
            self._conn.commit()

    def next_ready_resolver(self) -> dict | None:
        """Oldest resolution ready to wake; one per resolver tick."""
        with self._lock:
            # A ready flag is stale as soon as the resolution has a new active
            # request again (e.g. linked mission or new request_source): never
            # wake it while a source request is still open.
            self._conn.execute(
                "UPDATE tasks SET ready_at = NULL "
                "WHERE ready_at IS NOT NULL AND start_agent = 'resolver' "
                "AND EXISTS (SELECT 1 FROM resolver_requests r "
                "WHERE r.resolver_task_id = tasks.id "
                "AND r.status IN ('open', 'pr_open'))"
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE start_agent = 'resolver' "
                "AND status = 'running' AND ready_at IS NOT NULL "
                "ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        task = dict(row)
        try:
            task["payload"] = json.loads(task.get("payload") or "{}")
        except (TypeError, ValueError):
            task["payload"] = {}
        return task

    def clear_resolver_ready(self, task_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET ready_at = NULL WHERE id = ?", (task_id,)
            )
            self._conn.commit()

    def mark_resolver_ready_if_idle(self, resolver_task_id: int) -> bool:
        """Arm a resolution once it has no active source request left.

        Resets its per-attempt budgets only when ready_at is newly set, so a
        repeated call never resets them twice. Returns True when idle.
        """
        with self._lock:
            active = self._conn.execute(
                "SELECT 1 FROM resolver_requests WHERE resolver_task_id = ? "
                "AND status IN ('open', 'pr_open') LIMIT 1",
                (resolver_task_id,),
            ).fetchone()
            if active is not None:
                # A stale ready flag must not survive a new active request.
                cur = self._conn.execute(
                    "UPDATE tasks SET ready_at = NULL "
                    "WHERE id = ? AND ready_at IS NOT NULL",
                    (resolver_task_id,),
                )
                if cur.rowcount:
                    self._conn.commit()
                return False
            task = self._conn.execute(
                "SELECT id, payload, ready_at FROM tasks WHERE id = ?",
                (resolver_task_id,),
            ).fetchone()
            if task is None:
                return False
            if task["ready_at"] is None:
                try:
                    payload = json.loads(task["payload"] or "{}")
                except (TypeError, ValueError):
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                _reset_resolver_budget_payload(payload)
                self._conn.execute(
                    "UPDATE tasks SET payload = ?, ready_at = ? WHERE id = ?",
                    (json.dumps(payload), utcnow_iso(), resolver_task_id),
                )
                self._conn.commit()
            return True


    def set_task_status(
        self,
        task_id: int,
        status: str,
        note: str | None = None,
        agent: str | None = None,
    ) -> None:
        """Set task state (and mirror it on the observatory session).

        ``agent`` is carried in the ``task.status`` payload when the caller knows
        which agent holds the task, so the observatory can light the right
        orchestrator link (never both).
        """
        now = utcnow_iso()
        closed_asks: list[dict[str, Any]] = []
        close_reason = f"tâche {status}"
        if note:
            detail = " ".join(str(note).split())[:300]
            if detail:
                close_reason = f"{close_reason} : {detail}"
        with self._lock:
            row = self._conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
            previous = row["status"] if row else None
            updates = ["status = ?"]
            params: list[Any] = [status]
            if status == "running" and (row is None or row["status"] != "running"):
                updates.append("started_at = ?")
                params.append(now)
            if status in TASK_TERMINAL:
                updates.append("finished_at = ?")
                params.append(now)
            if note is not None:
                updates.append("note = ?")
                params.append(note[:NOTE_MAX_CHARS])
            params.append(task_id)
            self._conn.execute(
                f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params
            )
            if status in TASK_TERMINAL:
                _, closed_asks = self._close_children_locked(
                    task_id,
                    reason=close_reason,
                    kinds=("ask", "wait", "send"),
                    closed_by="task",
                    now=now,
                )
            if previous is not None and previous != status:
                session_id = f"task:{task_id}"
                fields = ["status = ?", "updated_at = ?"]
                session_params: list[Any] = [status, now]
                if status in TASK_TERMINAL:
                    fields.append("ended_at = ?")
                    session_params.append(now)
                session_params.append(session_id)
                self._conn.execute(
                    f"UPDATE sessions SET {', '.join(fields)} WHERE id = ?",
                    session_params,
                )
                self._conn.execute(
                    "INSERT INTO events (session_id, ts, kind, actor, payload) "
                    "VALUES (?, ?, 'task.status', 'orchestrator', ?)",
                    (
                        session_id, now,
                        json.dumps(
                            {
                                "from": previous,
                                "to": status,
                                "note": (note or "")[:280],
                                **({"agent": agent} if agent else {}),
                            }
                        ),
                    ),
                )
            self._conn.commit()
        if closed_asks:
            self._emit_ask_closed(
                task_id, closed_asks, reason=close_reason, via="task"
            )

    def close_task_children(
        self,
        task_id: int,
        *,
        reason: str,
        kinds: tuple[str, ...] = ("ask", "wait", "send"),
        closed_by: str = "task",
    ) -> dict[str, int]:
        """Close a task's pending questions, waits and active sends in one tx.

        Proof rows are kept (status/reason/closed_by/closing date) and marker
        messages are marked handled; already sent/failed history is untouched.
        Terminal closure also closes a `sending` send (with proof that Gmail
        ``Envoyés`` must be checked before any resend) so an orphan cannot block
        `begin_send` system-wide.
        """
        valid = {"ask", "wait", "send"}
        unknown = set(kinds) - valid
        if unknown:
            raise ValueError(f"types d'enfants inconnus : {sorted(unknown)}")
        now = utcnow_iso()
        cleaned_reason = str(reason or "").strip() or "fermeture tâche"
        with self._lock:
            try:
                counts, closed_asks = self._close_children_locked(
                    int(task_id),
                    reason=cleaned_reason,
                    kinds=tuple(kinds),
                    closed_by=str(closed_by or "task"),
                    now=now,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._emit_ask_closed(
            task_id, closed_asks, reason=cleaned_reason, via=str(closed_by or "task")
        )
        return counts

    def close_wait_children(
        self,
        task_id: int,
        *,
        reason: str,
        via: str = "operator",
    ) -> dict[str, Any]:
        """Cancel a running task's questions/waits/sends and wake it with a system message."""
        now = utcnow_iso()
        cleaned_reason = str(reason or "").strip() or "annulé par l'opérateur"
        actor = str(via or "operator")
        with self._lock:
            task = self._conn.execute(
                "SELECT id, start_agent, status FROM tasks WHERE id = ?",
                (int(task_id),),
            ).fetchone()
            if task is None:
                raise ValueError(f"tâche #{task_id} introuvable")
            if task["status"] != "running":
                raise ValueError(
                    f"tâche #{task_id} non active (statut {task['status']})"
                )
            try:
                counts, closed_asks = self._close_children_locked(
                    int(task_id),
                    reason=cleaned_reason,
                    kinds=("ask", "wait", "send"),
                    closed_by=actor,
                    now=now,
                    include_sending=False,
                )
                agent = str(task["start_agent"] or "")
                activation = self._conn.execute(
                    """SELECT payload FROM events
                       WHERE session_id = ? AND kind = 'activation.start'
                       ORDER BY id DESC LIMIT 1""",
                    (f"task:{int(task_id)}",),
                ).fetchone()
                if activation is not None:
                    try:
                        payload = json.loads(activation["payload"] or "{}")
                    except (TypeError, ValueError):
                        payload = {}
                    if isinstance(payload, dict) and payload.get("agent"):
                        agent = str(payload["agent"])
                if not agent and closed_asks:
                    agent = str(closed_asks[0].get("agent") or "")
                message_id = self._conn.execute(
                    """INSERT INTO messages
                       (task_id, sender, recipient, body, status, created_at)
                       VALUES (?, 'system', ?, ?, 'pending', ?)""",
                    (
                        int(task_id),
                        agent,
                        (
                            f"[ATTENTES ANNULÉES]\n"
                            f"L'opérateur a annulé les questions/attentes de la "
                            f"tâche #{int(task_id)} : {cleaned_reason}.\n"
                            "La tâche reprend : poursuis sans attendre ces réponses."
                        ),
                        now,
                    ),
                )
                message_id = int(message_id.lastrowid)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._emit_ask_closed(
            task_id, closed_asks, reason=cleaned_reason, via=actor
        )
        return {**counts, "agent": agent, "message_id": message_id}

    def touch_task_activation(self, task_id: int) -> None:
        """Stamp when the task was last worked on (the watchdog reads it)."""
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET last_activation_at = ? WHERE id = ?",
                (utcnow_iso(), task_id),
            )
            self._conn.commit()

    # ── observatory: sessions / events ───────────────────────────────────
    def upsert_session(
        self,
        session_id: str,
        *,
        family: str,
        type: str,
        title: str,
        agent: str | None = None,
        status: str = "pending",
        notable: bool = True,
        started_at: str | None = None,
        ended_at: str | None = None,
        meta: dict | None = None,
    ) -> None:
        """Create or refresh a session (title/status may change over time)."""
        now = utcnow_iso()
        with self._lock:
            self._conn.execute(
                """INSERT INTO sessions
                       (id, family, type, title, agent, status, notable,
                        started_at, ended_at, updated_at, meta)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       type = excluded.type,
                       title = excluded.title,
                       agent = excluded.agent,
                       status = excluded.status,
                       notable = excluded.notable,
                       ended_at = excluded.ended_at,
                       updated_at = excluded.updated_at,
                       meta = excluded.meta""",
                (
                    session_id, family, type, title[:300], agent, status,
                    1 if notable else 0, started_at or now, ended_at, now,
                    json.dumps(meta, default=str) if meta else None,
                ),
            )
            self._conn.commit()

    def update_session(
        self,
        session_id: str,
        *,
        status: str | None = None,
        ended_at: str | None = None,
        notable: bool | None = None,
        title: str | None = None,
        meta: dict | None = None,
    ) -> None:
        fields = ["updated_at = ?"]
        params: list[Any] = [utcnow_iso()]
        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if ended_at is not None:
            fields.append("ended_at = ?")
            params.append(ended_at)
        if notable is not None:
            fields.append("notable = ?")
            params.append(1 if notable else 0)
        if title is not None:
            fields.append("title = ?")
            params.append(title[:300])
        if meta is not None:
            fields.append("meta = ?")
            params.append(json.dumps(meta, default=str))
        params.append(session_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE sessions SET {', '.join(fields)} WHERE id = ?", params
            )
            self._conn.commit()

    def add_event(
        self,
        session_id: str,
        kind: str,
        actor: str | None = None,
        payload: dict | None = None,
        ts: str | None = None,
    ) -> int:
        """Append one observatory event (an explicit `ts` is used by backfills).

        `tool.result` events carry the provider's tool_call_id: a resumed
        activation replays the whole conversation, so the same result would be
        emitted again — dedupe on (session, call_id) before inserting.
        """
        now = ts or utcnow_iso()
        with self._lock:
            if kind == "tool.result" and payload and payload.get("call_id"):
                key = f'%"call_id": "{_like_escape(str(payload["call_id"]))}"%'
                existing = self._conn.execute(
                    "SELECT 1 FROM events WHERE session_id = ? AND kind = 'tool.result' "
                    "AND payload LIKE ? ESCAPE '\\' LIMIT 1",
                    (session_id, key),
                ).fetchone()
                if existing:
                    return 0
            cur = self._conn.execute(
                "INSERT INTO events (session_id, ts, kind, actor, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    session_id, now, kind, actor,
                    json.dumps(payload, default=str) if payload else None,
                ),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_sessions(
        self,
        limit: int = 60,
        *,
        before: str | None = None,
        include_silent: bool = False,
        family: str | None = None,
    ) -> list[dict]:
        sql = (
            "SELECT s.*, (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id) "
            "AS event_count FROM sessions s WHERE 1 = 1"
        )
        params: list[Any] = []
        if not include_silent:
            sql += " AND s.notable = 1"
        if family:
            sql += " AND s.family = ?"
            params.append(family)
        if before:
            sql += " AND s.started_at < ?"
            params.append(before)
        sql += " ORDER BY s.started_at DESC, s.id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def count_sessions(
        self, *, family: str | None = None, notable: bool | None = None
    ) -> int:
        sql = "SELECT COUNT(*) AS n FROM sessions WHERE 1 = 1"
        params: list[Any] = []
        if family:
            sql += " AND family = ?"
            params.append(family)
        if notable is not None:
            sql += " AND notable = ?"
            params.append(1 if notable else 0)
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return int(row["n"])

    def get_session(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM events e WHERE e.session_id = s.id) "
                "AS event_count FROM sessions s WHERE s.id = ?",
                (session_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_events(
        self,
        session_id: str,
        *,
        after: int | None = None,
        upto: int | None = None,
        limit: int = 5000,
    ) -> list[dict]:
        sql = "SELECT * FROM events WHERE session_id = ?"
        params: list[Any] = [session_id]
        if after is not None:
            sql += " AND id > ?"
            params.append(after)
        if upto is not None:
            sql += " AND id <= ?"
            params.append(upto)
        sql += " ORDER BY id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def events_after(
        self, after_id: int, *, session_id: str | None = None, limit: int = 300
    ) -> list[dict]:
        sql = "SELECT * FROM events WHERE id > ?"
        params: list[Any] = [after_id]
        if session_id:
            sql += " AND session_id = ?"
            params.append(session_id)
        sql += " ORDER BY id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def max_event_id(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS n FROM events"
            ).fetchone()
        return int(row["n"])

    def open_job_session(
        self,
        job_id: int,
        kind: str,
        *,
        title: str | None = None,
        payload: dict | None = None,
    ) -> str:
        """One job RUN = one session (the job row is unique per execution)."""
        session_id = f"job:{job_id}"
        now = utcnow_iso()
        self.upsert_session(
            session_id,
            family="job",
            type=kind,
            title=title or kind,
            status="running",
            notable=False,
            started_at=now,
            meta={"job_id": job_id, "kind": kind, "payload": payload or {}},
        )
        self.add_event(
            session_id,
            "job.start",
            "orchestrator",
            {"kind": kind, "payload": payload or {}},
        )
        return session_id

    def close_job_session(
        self,
        job_id: int,
        *,
        status: str = "done",
        activity: str | None = None,
        error: str | None = None,
        extra: dict | None = None,
        notable: bool | None = None,
    ) -> None:
        """Close a job run. ``notable`` forces silence for wrapper jobs (agency,
        warmup) whose real trace lives in the task session."""
        session_id = f"job:{job_id}"
        self.update_session(
            session_id,
            status=status,
            ended_at=utcnow_iso(),
            notable=bool(activity) if notable is None else notable,
            title=activity or None,
        )
        payload = {"status": status, "activity": activity, "error": (error or "")[:400] or None}
        if extra:
            payload.update(extra)
        self.add_event(session_id, "job.end", "orchestrator", payload)

    def has_open_task(
        self, kind: str | None = None, source_id: str | None = None
    ) -> bool:
        """True if a pending/running task exists (optionally of a given kind/source)."""
        with self._lock:
            if kind or source_id:
                conditions, params = [], []
                if kind:
                    conditions.append("payload LIKE ? ESCAPE '\\'")
                    params.append(f'%"kind": "{_like_escape(kind)}"%')
                if source_id:
                    conditions.append("payload LIKE ? ESCAPE '\\'")
                    params.append(f'%"source_id": "{_like_escape(source_id)}"%')
                row = self._conn.execute(
                    f"""SELECT 1 FROM tasks
                        WHERE status IN ('pending', 'running') AND {' AND '.join(conditions)}
                        LIMIT 1""",
                    params,
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT 1 FROM tasks WHERE status IN ('pending', 'running') LIMIT 1"
                ).fetchone()
        return row is not None

    def count_tasks(self, status: str | None = None) -> int:
        with self._lock:
            if status:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM tasks WHERE status = ?", (status,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()
        return int(row["n"]) if row else 0

    def list_tasks(self, status: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    # ── operator asks (question -> answer, over Telegram or CLI) ─────────
    def create_ask(
        self, ask_id: str, task_id: int, agent: str, question: str,
        options: list[dict], message_id: int | None = None,
        image_url: str | None = None,
        *,
        kind: str = "question",
        ref_type: str | None = None,
        ref_id: str | None = None,
        expected_hash: str | None = None,
        commit: bool = True,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO operator_asks
                   (id, task_id, agent, question, options, image_url, status,
                    message_id, kind, ref_type, ref_id, expected_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)""",
                (
                    ask_id,
                    task_id,
                    agent,
                    question,
                    json.dumps(options),
                    image_url,
                    message_id,
                    kind,
                    ref_type,
                    ref_id,
                    expected_hash,
                    utcnow_iso(),
                ),
            )
            if commit:
                self._conn.commit()

    def get_ask(self, ask_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM operator_asks WHERE id = ?", (ask_id,)
            ).fetchone()
        return dict(row) if row else None

    def set_ask_telegram(self, ask_id: str, chat_id: str, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE operator_asks
                   SET tg_chat_id = ?, tg_message_id = ?,
                       delivery_attempts = 0, delivery_error = NULL,
                       delivery_next_at = NULL
                   WHERE id = ?""",
                (chat_id, message_id, ask_id),
            )
            self._conn.commit()

    def record_ask_delivery_failure(
        self, ask_id: str, error: str, next_at: str
    ) -> int:
        """Record one failed Telegram delivery and return the attempt count."""
        with self._lock:
            self._conn.execute(
                """UPDATE operator_asks
                   SET delivery_attempts = COALESCE(delivery_attempts, 0) + 1,
                       delivery_error = ?, delivery_next_at = ?
                   WHERE id = ?""",
                (error[:1000], next_at, ask_id),
            )
            row = self._conn.execute(
                "SELECT delivery_attempts FROM operator_asks WHERE id = ?", (ask_id,)
            ).fetchone()
            self._conn.commit()
        return int(row["delivery_attempts"]) if row else 0

    def mark_ask_delivery_failed(self, ask_id: str, error: str) -> None:
        """Stop retrying an undeliverable question and wake its parked task.

        The agent -> operator mailbox message is closed (so `next_task` no
        longer skips the task) and a system notice is posted to the agent so
        it can shorten/retry the question or continue without it. If the ask
        was an e-mail approval, its send is rolled back from
        ``pending_approval`` to ``draft`` (with the failure as proof) so the
        agent can edit or re-ask instead of being stuck on an unresolvable
        approval. One transaction keeps the ask, send and mailbox consistent.
        """
        event_payload: dict[str, Any] | None = None
        with self._lock:
            row = self._conn.execute(
                """SELECT task_id, agent, message_id, status, kind,
                          ref_type, ref_id
                   FROM operator_asks WHERE id = ?""",
                (ask_id,),
            ).fetchone()
            now = utcnow_iso()
            self._conn.execute(
                """UPDATE operator_asks
                   SET status = 'delivery_failed', delivery_error = ?,
                       delivery_next_at = NULL, closed_at = ?, closed_by = 'task',
                       close_reason = ?
                   WHERE id = ? AND status = 'pending'""",
                (error[:1000], now, error[:1000], ask_id),
            )
            if row is not None and row["status"] == "pending":
                send_id: int | None = None
                if row["kind"] == "email_approval" and row["ref_type"] == "email_send":
                    try:
                        candidate = int(str(row["ref_id"] or "").strip())
                    except ValueError:
                        candidate = None
                    if candidate is not None:
                        reason = (
                            "approbation non délivrée à l'opérateur : "
                            f"{error[:300]}"
                        )
                        cur = self._conn.execute(
                            """UPDATE email_sends
                               SET status = 'draft', approval_ask_id = NULL,
                                   approved_at = NULL, approved_hash = NULL,
                                   send_started_at = NULL, failure_reason = ?,
                                   closed_at = NULL, closed_by = NULL,
                                   close_reason = NULL, updated_at = ?
                               WHERE id = ? AND task_id = ?
                                 AND status = 'pending_approval'""",
                            (
                                reason,
                                now,
                                candidate,
                                int(row["task_id"]),
                            ),
                        )
                        if cur.rowcount == 1:
                            send_id = candidate
                if row["message_id"] is not None:
                    self._conn.execute(
                        """UPDATE messages SET status = 'handled', handled_at = ?,
                                  note = ? WHERE id = ?""",
                        (
                            now,
                            "question non délivrable à l'opérateur — tâche réveillée",
                            int(row["message_id"]),
                        ),
                    )
                draft_hint = (
                    f" Le brouillon e-mail #{send_id} revient en 'draft' "
                    "(aucun envoi) : corrige-le ou redemande l'approbation."
                    if send_id is not None
                    else ""
                )
                notice = (
                    f"La question #{ask_id} n'a pas pu être délivrée à "
                    f"l'opérateur après plusieurs tentatives ({error[:300]}). "
                    "La tâche est réveillée : reformule-la plus courte (sans "
                    "image si besoin) ou poursuis sans cette question."
                    f"{draft_hint}"
                )
                self._conn.execute(
                    """INSERT INTO messages
                       (task_id, sender, recipient, body, status, created_at)
                       VALUES (?, 'system', ?, ?, 'pending', ?)""",
                    (
                        int(row["task_id"]),
                        str(row["agent"]),
                        notice,
                        now,
                    ),
                )
                event_payload = {
                    "ask_id": ask_id,
                    "task_id": int(row["task_id"]),
                    "agent": row["agent"],
                    "kind": row["kind"],
                    "status": "delivery_failed",
                    "error": error[:300],
                }
                if send_id is not None:
                    event_payload["send_id"] = send_id
                    event_payload["send_status"] = "draft"
            self._conn.commit()
        if event_payload is not None:
            from mnemosyne.observatory import events

            events.record_for(
                self,
                f"task:{event_payload['task_id']}",
                "ask.delivery_failed",
                event_payload,
                actor="system",
            )

    def set_ask_prompt(self, ask_id: str, prompt_id: int) -> None:
        """Remember the ForceReply prompt so the free-text answer can be matched."""
        with self._lock:
            self._conn.execute(
                "UPDATE operator_asks SET tg_prompt_id = ? WHERE id = ?", (prompt_id, ask_id)
            )
            self._conn.commit()

    def answer_ask(self, ask_id: str, answer: str) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE operator_asks SET status = 'answered', answer = ?, answered_at = ?
                   WHERE id = ?""",
                (answer, utcnow_iso(), ask_id),
            )
            self._conn.commit()

    def list_asks(self, status: str | None = None) -> list[dict]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM operator_asks WHERE status = ? ORDER BY created_at ASC",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM operator_asks ORDER BY created_at ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def pending_asks_for(self, task_id: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM operator_asks
                   WHERE task_id = ? AND status = 'pending' ORDER BY created_at""",
                (task_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def task_waiting_on_operator(self, task_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                """SELECT 1 FROM messages
                   WHERE task_id = ? AND status = 'pending' AND recipient = 'operator'
                   LIMIT 1""",
                (task_id,),
            ).fetchone()
        return row is not None

    # ── email waits (agent parked until an IMAP message arrives) ──────────
    def create_email_wait(
        self,
        task_id: int,
        agent: str,
        *,
        from_address: str | None = None,
        subject_contains: str | None = None,
        in_reply_to: str | None = None,
        timeout_s: int = 0,
        reason: str | None = None,
        marker_message_id: int | None = None,
        send_id: int | None = None,
        account: str | None = None,
        scan_since: str | None = None,
        last_checked_uid: int = 0,
        commit: bool = True,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO email_waits
                   (task_id, agent, from_address, subject_contains, in_reply_to,
                    timeout_s, reason, marker_message_id, status, send_id,
                    account, scan_since, last_checked_uid, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    agent,
                    (from_address or "").strip() or None,
                    (subject_contains or "").strip() or None,
                    (in_reply_to or "").strip() or None,
                    int(timeout_s or 0),
                    (reason or "").strip() or None,
                    marker_message_id,
                    int(send_id) if send_id is not None else None,
                    (account or "").strip().lower() or None,
                    (scan_since or "").strip() or None,
                    int(last_checked_uid or 0),
                    utcnow_iso(),
                ),
            )
            if commit:
                self._conn.commit()
            return int(cur.lastrowid)

    def create_email_wait_with_marker(
        self,
        task_id: int,
        agent: str,
        *,
        marker_body: str,
        from_address: str | None = None,
        subject_contains: str | None = None,
        in_reply_to: str | None = None,
        timeout_s: int = 0,
        reason: str | None = None,
        send_id: int | None = None,
        account: str | None = None,
        scan_since: str | None = None,
    ) -> tuple[int, int]:
        """Create the marker message and the pending wait in one transaction."""
        with self._lock:
            try:
                task_row = self._conn.execute(
                    "SELECT status FROM tasks WHERE id = ?", (int(task_id),)
                ).fetchone()
                if task_row is None or str(task_row["status"]) in TASK_TERMINAL:
                    raise ValueError(
                        f"tâche #{task_id} terminale ou absente : attente refusée"
                    )
                pending = self._conn.execute(
                    "SELECT 1 FROM email_waits WHERE task_id = ? AND status = 'pending' "
                    "LIMIT 1",
                    (int(task_id),),
                ).fetchone()
                if pending is not None:
                    raise ValueError(
                        "une attente email est déjà en cours pour cette tâche"
                    )
                marker_id = self.post_message(
                    str(agent), "email", marker_body, int(task_id), commit=False
                )
                wait_id = self.create_email_wait(
                    int(task_id),
                    str(agent),
                    from_address=from_address,
                    subject_contains=subject_contains,
                    in_reply_to=in_reply_to,
                    timeout_s=timeout_s,
                    reason=reason,
                    marker_message_id=marker_id,
                    send_id=send_id,
                    account=account,
                    scan_since=scan_since,
                    last_checked_uid=0,
                    commit=False,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return wait_id, marker_id

    def pending_email_waits(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM email_waits WHERE status = 'pending' "
                "ORDER BY created_at ASC, id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def task_email_wait(self, task_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM email_waits WHERE task_id = ? AND status = 'pending' "
                "ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return dict(row) if row else None

    def email_wait_for_send(self, send_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM email_waits
                   WHERE send_id = ? AND status IN ('pending', 'matched')
                   ORDER BY id ASC LIMIT 1""",
                (int(send_id),),
            ).fetchone()
        return dict(row) if row else None

    def task_activation_agents(self, task_id: int) -> list[str]:
        """Distinct agents that worked on a task, in activation order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM events "
                "WHERE session_id = ? AND kind = 'activation.start' ORDER BY id",
                (f"task:{task_id}",),
            ).fetchall()
        agents: list[str] = []
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                continue
            agent = str(payload.get("agent") or "")
            if agent and agent not in agents:
                agents.append(agent)
        return agents

    def task_waiting_on_email(self, task_id: int) -> bool:
        return self.task_email_wait(task_id) is not None

    def advance_email_wait_cursor(self, wait_id: int, uid: int) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE email_waits
                   SET last_checked_uid = CASE
                       WHEN last_checked_uid < ? THEN ? ELSE last_checked_uid END
                   WHERE id = ? AND status = 'pending'""",
                (int(uid), int(uid), int(wait_id)),
            )
            self._conn.commit()

    def reset_pending_email_wait_cursors(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE email_waits SET last_checked_uid = 0 "
                "WHERE status = 'pending' AND last_checked_uid != 0"
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def deliver_email_wait(
        self,
        wait_id: int,
        *,
        uidvalidity: str,
        uid: str,
        from_address: str | None = None,
        subject: str | None = None,
        message_id: str | None = None,
        body: str,
        note: str | None = None,
    ) -> bool:
        """Atomically prove delivery, wake the agent and close the wait matched."""
        now = utcnow_iso()
        uid_text = str(uid)
        validity = str(uidvalidity)
        mid = (str(message_id).strip() or None) if message_id is not None else None
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT * FROM email_waits WHERE id = ?", (int(wait_id),)
                ).fetchone()
                if row is None or str(row["status"]) != "pending":
                    return False
                existing = self._conn.execute(
                    """SELECT 1 FROM email_deliveries
                       WHERE wait_id = ?
                         AND ((uidvalidity = ? AND uid = ?)
                              OR (? IS NOT NULL AND message_id = ?))
                       LIMIT 1""",
                    (int(wait_id), validity, uid_text, mid, mid),
                ).fetchone()
                if existing is not None:
                    return False
                try:
                    self._conn.execute(
                        """INSERT INTO email_deliveries
                           (wait_id, uidvalidity, uid, message_id, delivered_at)
                           VALUES (?, ?, ?, ?, ?)""",
                        (int(wait_id), validity, uid_text, mid, now),
                    )
                except sqlite3.IntegrityError:
                    self._conn.rollback()
                    return False
                message_row_id = self.post_message(
                    "email",
                    str(row["agent"]),
                    body,
                    int(row["task_id"]),
                    commit=False,
                )
                if row["marker_message_id"] is not None:
                    self._conn.execute(
                        """UPDATE messages
                           SET status = 'handled', handled_at = ?, note = ?
                           WHERE id = ? AND status = 'pending'""",
                        (now, "email reçu", int(row["marker_message_id"])),
                    )
                uid_int: int | None = None
                try:
                    uid_int = int(uid_text)
                except ValueError:
                    uid_int = None
                self._conn.execute(
                    """UPDATE email_waits
                       SET status = 'matched', matched_at = ?,
                           matched_uidvalidity = ?, matched_uid = ?,
                           matched_from = ?, matched_subject = ?,
                           matched_message_id = ?, note = ?,
                           last_checked_uid = CASE
                               WHEN ? IS NOT NULL AND ? > last_checked_uid
                               THEN ? ELSE last_checked_uid END
                       WHERE id = ? AND status = 'pending'""",
                    (
                        now,
                        validity,
                        uid_text,
                        from_address,
                        subject,
                        message_id,
                        note,
                        uid_int,
                        uid_int,
                        uid_int,
                        int(wait_id),
                    ),
                )
                self._conn.commit()
                return message_row_id > 0
            except Exception:
                self._conn.rollback()
                raise

    def timeout_email_wait(self, wait_id: int, note: str | None = None) -> bool:
        """Atomically post the timeout notice, mark the marker handled and close."""
        now = utcnow_iso()
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT * FROM email_waits WHERE id = ?", (int(wait_id),)
                ).fetchone()
                if row is None or str(row["status"]) != "pending":
                    return False
                timeout_s = int(row["timeout_s"] or 0)
                self.post_message(
                    "system",
                    str(row["agent"]),
                    (
                        f"[EMAIL WAIT #{int(wait_id)} TIMEOUT]\n"
                        f"Aucun email correspondant reçu après {timeout_s} s.\n"
                        "La session est réactivée pour décider de la suite."
                    ),
                    int(row["task_id"]),
                    commit=False,
                )
                if row["marker_message_id"] is not None:
                    self._conn.execute(
                        """UPDATE messages
                           SET status = 'handled', handled_at = ?, note = ?
                           WHERE id = ? AND status = 'pending'""",
                        (now, "délai email expiré", int(row["marker_message_id"])),
                    )
                cur = self._conn.execute(
                    """UPDATE email_waits
                       SET status = 'timed_out', timeout_at = ?, note = ?
                       WHERE id = ? AND status = 'pending'""",
                    (
                        now,
                        note if note is not None else row["note"],
                        int(wait_id),
                    ),
                )
                if cur.rowcount != 1:
                    self._conn.rollback()
                    return False
                self._conn.commit()
                return True
            except Exception:
                self._conn.rollback()
                raise

    def deliver_email_bounce(
        self,
        wait_id: int,
        send_id: int,
        *,
        info: Any = None,
        uidvalidity: str | None = None,
        uid: str | None = None,
        message_id: str | None = None,
        note: str | None = None,
    ) -> bool:
        """Atomically mark a linked send bounced, close wait failed and notify."""
        if info is None:
            info_text = None
        elif isinstance(info, str):
            info_text = info.strip()[:2000] or None
        else:
            info_text = json.dumps(
                info, ensure_ascii=False, sort_keys=True, default=str
            )[:2000]
        now = utcnow_iso()
        from mnemosyne import email_store

        with self._lock:
            try:
                wait = self._conn.execute(
                    "SELECT * FROM email_waits WHERE id = ?", (int(wait_id),)
                ).fetchone()
                if wait is None or str(wait["status"]) != "pending":
                    return False
                if wait["send_id"] is None or int(wait["send_id"]) != int(send_id):
                    return False
                send = self._conn.execute(
                    "SELECT * FROM email_sends WHERE id = ?", (int(send_id),)
                ).fetchone()
                if send is None or str(send["status"]) != "sent":
                    return False
                if int(send["task_id"]) != int(wait["task_id"]):
                    return False
                if not email_store.mark_send_bounced(
                    self, int(send_id), info=info_text, commit=False
                ):
                    self._conn.rollback()
                    return False
                note_text = (str(note).strip() if note is not None else "")
                detail = (
                    (info_text or note_text or "").strip().replace("\n", " ")[:300]
                )
                body = (
                    "[EMAIL BOUNCE]\n"
                    f"L'envoi e-mail #{int(send_id)} a rebondi "
                    "(Notification de non-remise).\n"
                    f"Attente e-mail #{int(wait_id)} fermée en échec.\n"
                    "Vérifie l'onglet Gmail « Envoyés » avant toute nouvelle "
                    "tentative d'envoi."
                )
                if detail:
                    body += f"\nDétail : {detail}"
                self.post_message(
                    "system",
                    str(wait["agent"]),
                    body,
                    int(wait["task_id"]),
                    commit=False,
                )
                if wait["marker_message_id"] is not None:
                    self._conn.execute(
                        """UPDATE messages
                           SET status = 'handled', handled_at = ?, note = ?
                           WHERE id = ? AND status = 'pending'""",
                        (now, "rebond e-mail", int(wait["marker_message_id"])),
                    )
                cur = self._conn.execute(
                    """UPDATE email_waits
                       SET status = 'failed', closed_by = 'mailwatch',
                           closed_at = ?, close_reason = 'bounce',
                           matched_at = ?, matched_uidvalidity = ?,
                           matched_uid = ?, matched_message_id = ?, note = ?
                       WHERE id = ? AND status = 'pending'""",
                    (
                        now,
                        now,
                        str(uidvalidity).strip() if uidvalidity is not None else None,
                        str(uid).strip() if uid is not None else None,
                        (str(message_id).strip() or None)
                        if message_id is not None
                        else None,
                        note_text or detail or "rebond e-mail",
                        int(wait_id),
                    ),
                )
                if cur.rowcount != 1:
                    self._conn.rollback()
                    return False
                self._conn.commit()
                return True
            except Exception:
                self._conn.rollback()
                raise

    def delete_task_email_waits(self, task_id: int) -> int:
        """Explicit retention cleanup; task closure keeps proof rows instead."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM email_waits WHERE task_id = ?", (task_id,))
            self._conn.commit()
            return cur.rowcount

    # ── per-task temporary mailbox ───────────────────────────────────────
    def post_message(
        self, sender: str, recipient: str, body: str, task_id: int, *, commit: bool = True
    ) -> int:
        """A message lives INSIDE one task's mailbox (never taskless)."""
        if task_id is None:
            raise ValueError("a message must belong to a task")
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO messages (task_id, sender, recipient, body, status, created_at)
                   VALUES (?, ?, ?, ?, 'pending', ?)""",
                (task_id, sender, recipient, body.strip(), utcnow_iso()),
            )
            if commit:
                self._conn.commit()
            return int(cur.lastrowid)

    def pending_task_recipients(self, task_id: int) -> list[str]:
        """Recipients with unconsumed messages in this task's mailbox."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT recipient FROM messages
                   WHERE task_id = ? AND status = 'pending' ORDER BY recipient""",
                (task_id,),
            ).fetchall()
        return [r["recipient"] for r in rows]

    def task_has_agent_message(self, task_id: int) -> bool:
        """True when a pending mailbox message awaits an agent (not a marker).

        Operator questions (`recipient = operator`) and e-mail wait markers
        (`recipient = email`) are parked states of their own, not a resume
        message.
        """
        return any(
            recipient not in ("operator", "email")
            for recipient in self.pending_task_recipients(task_id)
        )

    def pending_task_messages(self, task_id: int, recipient: str) -> list[dict]:
        """Unconsumed messages of the task addressed to one agent (id order)."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM messages
                   WHERE task_id = ? AND recipient = ? AND status = 'pending'
                   ORDER BY id ASC""",
                (task_id, recipient),
            ).fetchall()
        return [dict(r) for r in rows]

    def task_message_count(self, task_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE task_id = ? AND status = 'pending'",
                (task_id,),
            ).fetchone()
        return int(row["n"]) if row else 0

    def delete_task_messages(self, task_id: int) -> int:
        """Explicit retention cleanup; terminal closure keeps mailbox proof."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM messages WHERE task_id = ?", (task_id,))
            self._conn.commit()
            return cur.rowcount

    # ── cross-process leases (single browser driver) ─────────────────────
    def try_lease(self, name: str, ttl_s: float, owner: str = "") -> bool:
        """Acquire `name` for `ttl_s` seconds. False if someone alive holds it.

        Leases are intentional and coarse: only one process may drive Chrome at
        a time (agent browser turn, warmup mission, picture/video work).
        A lease whose holder died (kill, crash) is reclaimed immediately instead
        of blocking the driver for the whole TTL.
        """
        key = f"lease:{name}"
        now = time.time()
        payload = json.dumps(
            {
                "owner": owner,
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "started": _proc_start_time(),
                "instance": _INSTANCE,
                "expires": now + ttl_s,
            }
        )
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT value FROM kv WHERE key = ?", (key,)
                ).fetchone()
                if row is not None:
                    held = _read_lease(row["value"])
                    if held and not _lease_is_stale(held, now):
                        self._conn.commit()
                        return False
                self._conn.execute(
                    """INSERT INTO kv (key, value) VALUES (?, ?)
                       ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                    (key, payload),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return True

    def release_legacy_leases(self) -> int:
        """Drop lease rows written before process-incarnation tracking.

        Called once at heartbeat start: a row without a process incarnation
        cannot be attributed, and no live holder can be one of ours right after
        boot, so keeping it would only block the driver.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM kv WHERE key LIKE 'lease:%'"
            ).fetchall()
            dropped = 0
            for row in rows:
                if "started" not in (row["value"] or ""):
                    self._conn.execute("DELETE FROM kv WHERE key = ?", (row["key"],))
                    dropped += 1
            self._conn.commit()
            return dropped

    def release_lease(self, name: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM kv WHERE key = ?", (f"lease:{name}",))
            self._conn.commit()

    def release_own_lease(self, name: str) -> bool:
        """Delete the lease only when WE hold it (never a foreign pilot's)."""
        key = f"lease:{name}"
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            if row is None:
                return False
            held = _read_lease(row["value"])
            if not held or held.get("instance") != _INSTANCE:
                return False
            self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            self._conn.commit()
        return True

    def renew_own_lease(self, name: str, ttl_s: float = LEASE_TTL_S) -> bool:
        """Push OUR lease's expiry forward; never touches a foreign holder."""
        key = f"lease:{name}"
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
            if row is None:
                return False
            held = _read_lease(row["value"])
            if not held or held.get("instance") != _INSTANCE:
                return False
            held["expires"] = time.time() + ttl_s
            self._conn.execute(
                "UPDATE kv SET value = ? WHERE key = ?", (json.dumps(held), key)
            )
            self._conn.commit()
        return True

    def renew_own_jobs(self) -> int:
        """Refresh `locked_at` of the RUNNING jobs claimed by this incarnation."""
        pattern = f'%"instance": "{_INSTANCE}"%'
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET locked_at = ? WHERE state = ? AND locked_by LIKE ?",
                (utcnow_iso(), JobState.RUNNING.value, pattern),
            )
            self._conn.commit()
            return cur.rowcount

    def renew_own(self) -> None:
        """One renewal pass for this incarnation (leases + job claims)."""
        self.renew_own_jobs()
        for name in ("agency", "browser", "coder", "warmup", "resolver"):
            self.renew_own_lease(name)

    def requeue_own_jobs(self) -> int:
        """Hand OUR running jobs back to the queue (graceful shutdown).

        A SIGTERM'd container that left its jobs RUNNING made the next one wait
        for the stale-lock window (~10 min) before the agent loop and the resolver
        could run again. Requeueing keeps the loops immediate across restarts.
        """
        pattern = f'%"instance": "{_INSTANCE}"%'
        with self._lock:
            cur = self._conn.execute(
                """UPDATE jobs SET state = ?, locked_at = NULL, locked_by = NULL,
                       run_at = ?
                   WHERE state = ? AND locked_by LIKE ?""",
                (JobState.PENDING.value, utcnow_iso(), JobState.RUNNING.value, pattern),
            )
            self._conn.commit()
            return cur.rowcount

    def list_messages(self, status: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE status = ? ORDER BY id ASC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM messages ORDER BY id ASC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def mark_message(
        self, message_id: int, status: str = "handled", note: str | None = None
    ) -> None:
        """Set a message state. `handled_at` is only stamped on terminal states."""
        terminal = status in ("handled", "failed", "review", "archived")
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET status = ?, handled_at = ?, note = ? WHERE id = ?",
                (status, utcnow_iso() if terminal else None, note, message_id),
            )
            self._conn.commit()

    def set_kv(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO kv (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def delete_kv(self, key: str) -> None:
        """Remove a key (no row left behind, unlike set_kv(None))."""
        with self._lock:
            self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            self._conn.commit()

    # ── watchdog reads (mnemosyne.monitor) ───────────────────────────────
    def running_jobs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, kind, locked_at FROM jobs WHERE state = 'running'"
            ).fetchall()
        return [dict(r) for r in rows]

    def lease_exists(self, name: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM kv WHERE key = ?", (f"lease:{name}",)
            ).fetchone()
        return row is not None

    def lease_holder_dead_pid(self, name: str) -> int | None:
        """Pid of a lease holder that cannot be alive for us (same definition
        as reclaim: foreign container, dead pid, or a reused pid — never a bare
        `os.kill` probe). An expired lease is reclaimable, not an alert."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM kv WHERE key = ?", (f"lease:{name}",)
            ).fetchone()
        if row is None:
            return None
        held = _read_lease(row["value"])
        if not held or float(held.get("expires", 0)) <= time.time():
            return None
        if not _holder_is_gone(held):
            return None
        pid = held.get("pid")
        return pid if isinstance(pid, int) and pid > 0 else None

    def get_kv(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        kind=row["kind"],
        payload=json.loads(row["payload"]),
        state=JobState(row["state"]),
        priority=row["priority"],
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        run_at=row["run_at"],
        locked_at=row["locked_at"],
        last_error=row["last_error"],
    )
