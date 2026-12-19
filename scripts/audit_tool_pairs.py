#!/usr/bin/env python3
"""Reconstruct tool call/result pairs from the observatory event log.

The observatory stores every tool call (`tool.call`) and its result
(`tool.result`) as separate events. This script pairs them per session, joins
the task/session metadata, classifies the outcome, and writes:

* ``tool-pairs.jsonl`` — one object per pair, with the exact args and result;
* ``tool-pairs-summary.md`` — per-tool counts, failure reasons and examples.

The pairing is FIFO per session and per tool name. Parallel calls of the same
tool are therefore paired in call order; the result event also carries a
``call_id`` when available, which is kept for traceability.

Usage:
    PYTHONPATH=src python scripts/audit_tool_pairs.py
    python scripts/audit_tool_pairs.py --since 2026-11-25 --out-dir /tmp/audit
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# event loading / pairing
# ---------------------------------------------------------------------------


def _json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _readable(text: str) -> str:
    """Decode the double-escaped unicode sequences stored in some previews."""
    def decode(match: re.Match[str]) -> str:
        code = int(match.group(1), 16)
        # Keep surrogate halves escaped: writing lone surrogates to UTF-8 fails.
        if 0xD800 <= code <= 0xDFFF:
            return match.group(0)
        return chr(code)

    return _UNICODE_ESCAPE.sub(decode, text)


def _blocks_text(value: Any) -> str:
    """Flatten a tool result (string or list of content blocks) to text."""
    value = _json(value)
    if isinstance(value, str):
        return _readable(value)
    if isinstance(value, list):
        return "\n".join(_blocks_text(item) for item in value)
    if isinstance(value, dict):
        if "text" in value:
            return _readable(str(value["text"]))
        return json.dumps(value, ensure_ascii=False)
    return _readable(str(value or ""))


def load_events(db_path: Path, since: str | None) -> list[sqlite3.Row]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    query = (
        "SELECT id, session_id, ts, kind, actor, payload FROM events "
        "WHERE kind IN ('tool.call', 'tool.result')"
    )
    params: list[Any] = []
    if since:
        query += " AND ts >= ?"
        params.append(since)
    query += " ORDER BY id"
    rows = list(con.execute(query, params))
    con.close()
    return rows


def pair_events(rows: list[sqlite3.Row]) -> tuple[list[dict], list[dict]]:
    pending: dict[str, list[dict]] = defaultdict(list)
    pairs: list[dict] = []
    orphans: list[dict] = []

    for row in rows:
        payload = _json(row["payload"]) or {}
        if not isinstance(payload, dict):
            continue
        name = str(payload.get("name") or "")
        session = str(row["session_id"] or "")
        if row["kind"] == "tool.call":
            pending[session].append(
                {
                    "session_id": session,
                    "agent": row["actor"],
                    "tool": name,
                    "args": payload.get("args"),
                    "call_event_id": row["id"],
                    "call_ts": row["ts"],
                }
            )
            continue

        queue = pending[session]
        index = next(
            (i for i, call in enumerate(queue) if call["tool"] == name), None
        )
        mismatch = False
        if index is None and queue:
            index = 0
            mismatch = True
        if index is None:
            orphans.append(
                {
                    "session_id": session,
                    "agent": row["actor"],
                    "tool": name,
                    "result_event_id": row["id"],
                    "result_ts": row["ts"],
                    "result": _blocks_text(payload.get("preview")),
                    "call_id": payload.get("call_id"),
                }
            )
            continue

        call = queue.pop(index)
        pairs.append(
            {
                **call,
                "result_event_id": row["id"],
                "result_ts": row["ts"],
                "result": _blocks_text(payload.get("preview")),
                "call_id": payload.get("call_id"),
                "name_mismatch": mismatch,
            }
        )

    # A successful `finish` ends the session before a result event is written.
    for queue in pending.values():
        for call in queue:
            pairs.append(
                {
                    **call,
                    "result_event_id": None,
                    "result_ts": None,
                    "result": "",
                    "call_id": None,
                    "name_mismatch": False,
                    "unfinished": True,
                }
            )
    return pairs, orphans


# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------

_EMPTY = "empty"
_ERROR = "error"
_REJECTED = "rejected"
_TERMINAL = "terminal"
_NO_RESULT = "no_result"
_OK = "ok"


def _count_results(text: str) -> int | None:
    match = re.search(r"(\d+)\s+r[ée]sultat", text, re.IGNORECASE)
    return int(match.group(1)) if match else None


def classify(tool: str, text: str, *, unfinished: bool) -> str:
    low = text.casefold()
    if unfinished:
        return _TERMINAL if tool == "finish" else _NO_RESULT
    if tool == "finish":
        return _ERROR if "not valid" in low else _OK
    if tool == "catalog_search":
        if (
            "budget de" in low
            or "périmètre de recherche vide" in low
            or "recherche impossible" in low
        ):
            return _ERROR
        count = _count_results(text)
        return _EMPTY if count == 0 else _OK
    if tool == "record_illustration":
        return _OK if "succès" in low and "illustration enregistrée" in low else _ERROR
    if tool == "record_result":
        return _OK if "résultat enregistré" in low else _ERROR
    if tool == "ask_operator":
        if "question non enregistrée" in low:
            return _ERROR
        if "déjà une question" in low or "une question est déjà" in low:
            return _REJECTED
        if "réponse de l'opérateur" in low or "posée à l'opérateur" in low:
            return _OK
        return _ERROR
    if tool == "request_source":
        if "déjà au catalogue" in low or "déjà demandée" in low:
            return _REJECTED
        if "inconnue" in low or "impossible" in low or "refus" in low:
            return _ERROR
        return _OK
    if tool == "source_search":
        if "budget de" in low or "impossible" in low:
            return _ERROR
        return _OK if "piste(s) de sources" in low or "source" in low else _ERROR
    if tool == "catalog_toggle":
        if "inconnue" in low or "impossible" in low or "temporairement désactivée" in low:
            return _ERROR
        return _OK
    if tool == "catalog_inventory":
        return _OK if "source(s)" in low else _ERROR
    if tool == "web_research":
        if "budget de" in low or "impossible" in low:
            return _ERROR
        return _OK if "contexte externe" in low else _ERROR
    if tool == "web_search":
        return _ERROR  # this tool does not exist in the resolver
    if tool == "wait_for_email":
        return _ERROR if "désactivée" in low or "incomplète" in low else _OK
    if tool == "wait_for_sources":
        return _OK if "en attente" in low else _EMPTY
    if tool == "fetch_url":
        return _ERROR if "fetch failed" in low or "traceback" in low else _OK
    if tool in ("read_file", "read_helper"):
        prefix = low.lstrip()[:120]
        return _ERROR if prefix.startswith(
            ("error", "file not found", "no such file", "not found", "invalid path")
        ) else _OK
    if tool in ("grep",):
        if "invalid path" in low[:120]:
            return _ERROR
        return _EMPTY if "(no match)" in low else _OK
    if tool == "list_files":
        return _ERROR if "invalid path" in low[:120] else _OK
    if tool in ("run_tests", "run_lint"):
        if "exit 0" in low:
            return _OK
        return _ERROR if "exit" in low or "failed" in low or "error" in low else _OK
    if tool in (
        "commit",
        "push",
        "open_pr",
        "start_branch",
        "write_file",
        "write_helper",
        "send_message",
        "publish_helpers",
    ):
        return _ERROR if "failed" in low or "error" in low or "traceback" in low else _OK
    if tool == "browser":
        return _ERROR if "traceback" in low or "error:" in low or "failed" in low else _OK
    if tool in ("video_context", "search_transcript", "read_transcript"):
        return _ERROR if "indisponible" in low or "aucune" in low else _OK
    if tool in ("list_files", "list_helpers", "git_status"):
        return _OK
    return _ERROR if "traceback" in low or "failed" in low else _OK


def _args_dict(raw: Any) -> dict:
    value = _json(raw)
    return value if isinstance(value, dict) else {}


def _query_of(tool: str, args: dict) -> str:
    if tool in ("catalog_search", "source_search", "web_research", "search_transcript"):
        return str(args.get("query") or "")
    if tool == "request_source":
        return str(args.get("source_name") or args.get("source_id") or "")
    return ""


def _short(text: str, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit]


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def build_report(
    pairs: list[dict], orphans: list[dict], *, db_path: Path, since: str | None
) -> str:
    by_tool: dict[str, list[dict]] = defaultdict(list)
    for pair in pairs:
        by_tool[pair["tool"]].append(pair)

    lines = [
        "# Audit des paires tool.call / tool.result",
        "",
        f"- Base : `{db_path}`",
        f"- Généré : {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"- Filtre : {f'`ts >= {since}`' if since else 'tout l’historique'}",
        f"- Paires : **{len(pairs)}** · résultats orphelins : **{len(orphans)}**",
        "",
        "## Vue d’ensemble",
        "",
        "| outil | agents | appels | résultats | ok | erreurs | vides | rejetés | sans résultat |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for tool in sorted(by_tool, key=lambda name: (-len(by_tool[name]), name)):
        items = by_tool[tool]
        statuses = Counter(item["status"] for item in items)
        agents = sorted({item["agent"] for item in items if item.get("agent")})
        lines.append(
            f"| `{tool}` | {', '.join(agents) or '—'} | {len(items)} | "
            f"{sum(1 for i in items if i.get('result_event_id'))} | "
            f"{statuses[_OK]} | {statuses[_ERROR]} | {statuses[_EMPTY]} | "
            f"{statuses[_REJECTED]} | {statuses[_NO_RESULT] + statuses[_TERMINAL]} |"
        )

    lines += ["", "## Problèmes repérés", ""]
    findings: list[str] = []

    invalid = by_tool.get("web_search", [])
    if invalid:
        findings.append(
            f"- **`web_search`** : {len(invalid)} appel(s) — outil inexistant ; "
            "le résolveur doit utiliser `web_research` (texte) ou `source_search` (sources)."
        )

    wait_email = by_tool.get("wait_for_email", [])
    blocked_email = [p for p in wait_email if p["status"] == _ERROR]
    if blocked_email:
        findings.append(
            f"- **`wait_for_email`** : {len(blocked_email)} appel(s) refusé(s) — "
            "veille IMAP désactivée/incomplète ; le navigateur ne doit pas garer une "
            "tâche sur ce canal tant que la config n’est pas active."
        )

    requests = by_tool.get("request_source", [])
    rejected = [p for p in requests if p["status"] == _REJECTED]
    if rejected:
        findings.append(
            f"- **`request_source`** : {len(rejected)} rejet(s) — source déjà au "
            "catalogue ou déjà demandée ; vérifier `catalog_inventory` avant de demander."
        )

    records = by_tool.get("record_illustration", [])
    record_errors = [p for p in records if p["status"] == _ERROR]
    if record_errors:
        reasons = Counter()
        for item in record_errors:
            text = item["result"].casefold()
            if "déjà utilisée" in text:
                reasons["image déjà utilisée"] += 1
            elif "ne correspond pas" in text:
                reasons["URL ≠ asset"] += 1
            elif "403" in text:
                reasons["403"] += 1
            elif "trop petite" in text:
                reasons["trop petite"] += 1
            elif "pas une image" in text:
                reasons["pas une image"] += 1
            else:
                reasons["autre"] += 1
        detail = ", ".join(f"{name} ×{count}" for name, count in reasons.most_common())
        findings.append(
            f"- **`record_illustration`** : {len(record_errors)} échec(s) — {detail}."
        )

    catalogs = by_tool.get("catalog_search", [])
    source_like = []
    for item in catalogs:
        query = _query_of("catalog_search", _args_dict(item["args"]))
        if not query:
            continue
        low = query.casefold()
        visual = any(
            word in low
            for word in (
                "portrait",
                "photographie",
                "photo",
                "affiche",
                "usine",
                "scène",
                "scene",
                "rue",
                "voiture",
                "bâtiment",
                "batiment",
                "façade",
                "facade",
                "carte",
                "dessin",
                "tableau",
                "objet",
                "machine",
                "atelier",
                "siège",
                "siege",
                "banque",
                "illumin",
                "ciel",
                "fum",
                "avion",
                "salon",
                "exposition",
                "record",
                "montlh",
                "quai",
                "javel",
                "tour",
                "pont",
                "gare",
                "course",
                "essai",
                "visite",
                "inaugur",
                "panorama",
                "camion",
                "autobus",
                "taxi",
                "gravure",
                "lithographie",
                "peinture",
                "sculpture",
                "monument",
                "boulevard",
                "véhicule",
                "vehicule",
                "carrosserie",
                "publicit",
                "écriture",
                "ecriture",
                "aérienne",
                "aerienne",
                "skywriting",
                "enseigne",
                "smoke",
                "letters",
                "logo",
                "automobile",
            )
        )
        if not visual:
            source_like.append((item, query))
    if source_like:
        samples = "; ".join(
            f"« {_query_of('catalog_search', _args_dict(item['args']))} »"
            for item, _ in source_like[:5]
        )
        findings.append(
            f"- **`catalog_search` sans terme visuel** : {len(source_like)} requête(s) "
            f"(ex. {samples}). Une requête doit décrire ce que l’image **montre**, pas "
            "seulement un nom de source/personne."
        )

    empty = [p for p in catalogs if p["status"] == _EMPTY]
    if empty:
        findings.append(
            f"- **`catalog_search`** : {len(empty)} recherche(s) sans résultat — "
            "vérifier le périmètre ou passer à `source_search`/`request_source`."
        )

    if not findings:
        findings.append("- Aucun problème majeur détecté.")
    lines += findings

    if catalogs:
        grouped: dict[str, dict[str, Any]] = {}
        for item in catalogs:
            query = _query_of("catalog_search", _args_dict(item["args"]))
            if not query:
                continue
            entry = grouped.setdefault(query, {"calls": 0, "hits": [], "empty": 0, "error": 0})
            entry["calls"] += 1
            count = _count_results(item.get("result") or "")
            if count is not None:
                entry["hits"].append(count)
                if count == 0:
                    entry["empty"] += 1
            if item["status"] == _ERROR:
                entry["error"] += 1
        top = sorted(
            grouped.items(), key=lambda item: (-item[1]["calls"], item[0])
        )[:15]
        lines += [
            "",
            "## Requêtes `catalog_search` les plus utilisées",
            "",
            "| requête | appels | résultats (moy.) | vides | erreurs |",
            "|---|---:|---:|---:|---:|",
        ]
        for query, entry in top:
            hits = entry["hits"]
            average = f"{sum(hits) / len(hits):.1f}" if hits else "—"
            lines.append(
                f"| « {_short(query, 110)} » | {entry['calls']} | {average} | "
                f"{entry['empty']} | {entry['error']} |"
            )
        lines.append("")

    lines += ["", "## Exemples par outil", ""]
    for tool in sorted(by_tool, key=lambda name: (-len(by_tool[name]), name)):
        items = by_tool[tool]
        examples = [item for item in items if item["status"] in (_ERROR, _REJECTED)][:2]
        if len(examples) < 2:
            examples += [item for item in items if item not in examples][: 2 - len(examples)]
        lines.append(f"### `{tool}` ({len(items)} appels)")
        for item in examples:
            args = _args_dict(item["args"])
            query = _query_of(tool, args)
            label = (
                f"« {_short(query, 120)} »"
                if query
                else _short(json.dumps(args, ensure_ascii=False), 140)
            )
            result = _short(item.get("result") or "(pas de résultat — fin de session)", 260)
            lines.append(f"- **{label}** → `{item['status']}` — {result}")
        lines.append("")

    if orphans:
        lines += ["## Résultats orphelins", ""]
        for item in orphans[:10]:
            lines.append(
                f"- `{item['tool']}` ({item['agent']}, `{item['session_id']}`) — "
                f"{_short(item.get('result') or '', 180)}"
            )
        lines.append("")

    lines += [
        "## Fichiers",
        "",
        "- `tool-pairs.jsonl` : toutes les paires, avec `args`, `result`, statut, "
        "timestamps et ids d’événements.",
        "- `tool-pairs-summary.md` : ce rapport.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="data/mnemosyne.db")
    parser.add_argument("--out-dir", default="data/outbox")
    parser.add_argument("--since", default=None)
    args = parser.parse_args()

    db_path = Path(args.db)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = load_events(db_path, args.since)
    pairs, orphans = pair_events(rows)
    for pair in pairs:
        pair["status"] = classify(
            pair["tool"], pair.get("result") or "", unfinished=bool(pair.get("unfinished"))
        )

    jsonl = out_dir / "tool-pairs.jsonl"
    with jsonl.open("w", encoding="utf-8") as handle:
        for pair in pairs:
            handle.write(json.dumps(pair, ensure_ascii=False) + "\n")

    report = build_report(pairs, orphans, db_path=db_path, since=args.since)
    summary = out_dir / "tool-pairs-summary.md"
    summary.write_text(report, encoding="utf-8")

    print(f"pairs={len(pairs)} orphans={len(orphans)}")
    print(jsonl)
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
