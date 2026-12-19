"""Temporary source flags kept OUTSIDE the repository.

A flag disables a source for searches without editing its YAML descriptor. The
file lives in ``~/.config/mnemosyne/source-flags.json`` (or
``MNEMOSYNE_SOURCE_FLAGS``) and is mounted read-only into the containers. Flags
are temporary by construction: ``disabled_until`` makes them expire; an entry
without a date must be removed manually.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_FLAGS_PATH = Path.home() / ".config" / "mnemosyne" / "source-flags.json"


def flags_path() -> Path:
    override = os.environ.get("MNEMOSYNE_SOURCE_FLAGS")
    return Path(override).expanduser() if override else DEFAULT_FLAGS_PATH


def _load() -> dict[str, dict[str, Any]]:
    path = flags_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(source_id): value
        for source_id, value in data.items()
        if isinstance(value, dict)
    }


def _until(flag: dict[str, Any]) -> datetime | None:
    raw = flag.get("disabled_until")
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def active_flags(now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """Flags that disable a source now (expired entries are ignored)."""
    current = now or datetime.now(UTC)
    active: dict[str, dict[str, Any]] = {}
    for source_id, flag in _load().items():
        until = _until(flag)
        if until is not None and until <= current:
            continue
        active[source_id] = flag
    return active


def active_source_ids(now: datetime | None = None) -> set[str]:
    return set(active_flags(now))


def flag_summary(source_id: str, flag: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "reason": str(flag.get("reason") or "désactivation temporaire"),
        "until": flag.get("disabled_until"),
        "temporary": bool(flag.get("temporary", True)),
    }
