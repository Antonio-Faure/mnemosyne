"""Temporary source flags live outside the repo and expire."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from mnemosyne.db import Database
from mnemosyne.observatory.board import build_board
from mnemosyne.source_flags import active_flags, active_source_ids, flag_summary


def _write(tmp_path, monkeypatch, data):
    path = tmp_path / "source-flags.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(path))
    return path


def test_active_flag_is_kept_and_expired_flag_is_ignored(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    _write(
        tmp_path,
        monkeypatch,
        {
            "active": {
                "reason": "Cloudflare 403",
                "disabled_until": (now + timedelta(days=2)).isoformat(),
            },
            "expired": {
                "reason": "old",
                "disabled_until": (now - timedelta(days=1)).isoformat(),
            },
        },
    )
    assert active_source_ids(now) == {"active"}
    assert active_flags(now)["active"]["reason"] == "Cloudflare 403"


def test_flag_without_expiry_is_active_until_removed(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"manual": {"reason": "maintenance"}})
    assert active_source_ids() == {"manual"}


def test_broken_or_missing_flag_file_is_ignored(tmp_path, monkeypatch):
    path = tmp_path / "missing.json"
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(path))
    assert active_flags() == {}
    path.write_text("{not json", encoding="utf-8")
    assert active_flags() == {}


def test_flag_summary_is_serialisable(tmp_path, monkeypatch):
    _write(
        tmp_path,
        monkeypatch,
        {"gallica": {"temporary": True, "reason": "WAF", "disabled_until": "2030-01-01"}},
    )
    summary = flag_summary("gallica", active_flags()["gallica"])
    assert summary["source_id"] == "gallica"
    assert summary["temporary"] is True
    assert summary["reason"] == "WAF"


def test_board_exposes_the_temporary_flags(config, tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"gallica": {"reason": "Cloudflare 403"}})
    db = Database(config.db_file())
    try:
        board = build_board(db, "resolver")
        assert board["temporary_flags"][0]["source_id"] == "gallica"
    finally:
        db.close()
