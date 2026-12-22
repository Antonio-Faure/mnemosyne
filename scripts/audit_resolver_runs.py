#!/usr/bin/env python3
"""Audit technique systématique des résolutions du Résolveur.

Relit la base runtime (tâches, résultats, illustrations, validations, événements
outil) et vérifie pour chaque tâche du Résolveur les invariants qui ne doivent
jamais être cassés :

* une tâche terminée a un `resolver_results` cohérent avec son segment ;
* `match`/`partial` a une illustration, un asset cohérent et une validation
  opérateur `valide` liée au même asset et à la même URL ;
* `no_match`/`ambiguous` ne laisse pas d'illustration résiduelle ;
* aucun asset/image n'est réutilisé entre deux résolutions ;
* le nombre de `catalog_search` réussis respecte le budget configuré ;
* les garde-fous (plan, rejets sans consommation de budget, aperçu avant
  enregistrement, `record_result`, `finish`) ont été exécutés ;
* les sources en erreur/timeout et les indisponibilités du juge sont listées
  comme avertissements techniques.

Usage :
    python scripts/audit_resolver_runs.py
    python scripts/audit_resolver_runs.py --since 2026-12-22T10:00:00+00:00
    python scripts/audit_resolver_runs.py --task 708 --verbose
    python scripts/audit_resolver_runs.py --json-out /tmp/resolver-audit.json
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

DEFAULT_DB = Path("data/mnemosyne.db")
DEFAULT_MAX_SEARCHES = 8
SEARCH_RE = re.compile(r"recherche\s+(\d+)/(\d+)\s+—")
LEGACY_SEARCH_RE = re.compile(r"^\s*\d+\s+résultat\(s\)\s+—")
TERMINAL_OK = {"match", "partial", "no_match", "ambiguous"}
SOURCE_PROBLEM_RE = re.compile(
    r"^- ([a-zA-Z0-9_]+): (error|blocked|timeout|skipped)\b", re.MULTILINE
)
REJECTED_SEARCH_MARKERS = (
    "budget de",
    "requête trop longue",
    "plan de recherche manquant",
    "fenêtre de dates hors plan",
    "ne contient aucun acteur candidat",
    "ne contient aucun terme d'action",
)


def _json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _readable(text: str) -> str:
    """Decode escaped sequences left in previews truncated before valid JSON."""
    def decode(match: re.Match[str]) -> str:
        code = int(match.group(1), 16)
        # Keep surrogate halves escaped: they cannot be written to UTF-8.
        if 0xD800 <= code <= 0xDFFF:
            return match.group(0)
        return chr(code)

    text = _UNICODE_ESCAPE.sub(decode, text)
    return text.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")


def _blocks_text(value: Any) -> str:
    """Flatten a stored tool result preview (string, blocks list or dict)."""
    parsed = _json(value)
    if isinstance(parsed, str):
        return _readable(parsed)
    if isinstance(parsed, list):
        return "\n".join(_blocks_text(item) for item in parsed)
    if isinstance(parsed, dict):
        if "text" in parsed:
            return _readable(str(parsed["text"]))
        return json.dumps(parsed, ensure_ascii=False)
    return _readable(str(parsed or ""))


def _load_pairs(con: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
    """Pair tool.call/tool.result events per resolver task (FIFO per tool)."""
    task_ids = {
        int(row["id"])
        for row in con.execute(
            "SELECT id FROM tasks WHERE start_agent = 'resolver'"
        ).fetchall()
    }
    session_to_task = {f"task:{task_id}": task_id for task_id in task_ids}
    pending: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    pairs: dict[int, list[dict[str, Any]]] = defaultdict(list)
    rows = con.execute(
        "SELECT session_id, ts, kind, payload FROM events "
        "WHERE kind IN ('tool.call', 'tool.result') AND session_id LIKE 'task:%' "
        "ORDER BY id"
    )
    for row in rows:
        task_id = session_to_task.get(str(row["session_id"]))
        if task_id is None:
            continue
        payload = _json(row["payload"]) or {}
        if not isinstance(payload, dict):
            continue
        name = str(payload.get("name") or "")
        if not name:
            continue
        if row["kind"] == "tool.call":
            pending[(task_id, name)].append(
                {
                    "name": name,
                    "args": _json(payload.get("args")) or {},
                    "ts": row["ts"],
                    "result": "",
                    "result_ts": None,
                }
            )
        else:
            queue = pending[(task_id, name)]
            pair = queue.pop(0) if queue else {
                "name": name,
                "args": {},
                "ts": None,
            }
            pair["result"] = _blocks_text(payload.get("preview"))
            pair["result_ts"] = row["ts"]
            pairs[task_id].append(pair)
    for (task_id, _name), leftovers in pending.items():
        pairs[task_id].extend(leftovers)
    for task_id in pairs:
        pairs[task_id].sort(key=lambda pair: (pair.get("ts") or "", pair["name"]))
    return pairs


def _same_url(left: str | None, right: str | None) -> bool:
    return (left or "").strip().rstrip("/") == (right or "").strip().rstrip("/")


def _max_per_activation(
    pairs: list[dict[str, Any]], starts: list[str]
) -> int:
    if not starts:
        return len(pairs)
    counts = [0] * len(starts)
    for pair in pairs:
        ts = str(pair.get("ts") or "")
        index = 0
        for position, start in enumerate(starts):
            if start <= ts:
                index = position
            else:
                break
        counts[index] += 1
    return max(counts, default=0)


def audit_task(
    task: dict[str, Any],
    result: dict[str, Any] | None,
    illustration: dict[str, Any] | None,
    reviews: list[dict[str, Any]],
    pairs: list[dict[str, Any]],
    *,
    max_searches: int = DEFAULT_MAX_SEARCHES,
    activation_starts: list[str] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}
    payload = _json(task.get("payload")) or {}
    if not isinstance(payload, dict):
        payload = {}
    segment_id = payload.get("segment_id")
    status = str(task.get("status") or "")
    metrics["segment_id"] = segment_id
    metrics["task_status"] = status

    by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pair in pairs:
        by_name[pair["name"]].append(pair)

    if status in {"pending", "running"}:
        metrics["in_progress"] = True
        metrics["searches_total"] = len(by_name.get("catalog_search", []))
        metrics["searches_ok"] = sum(
            1
            for pair in by_name.get("catalog_search", [])
            if SEARCH_RE.search(str(pair.get("result") or ""))
            or LEGACY_SEARCH_RE.search(str(pair.get("result") or ""))
        )
        metrics["asks"] = len(by_name.get("ask_operator", []))
        metrics["has_plan"] = isinstance(payload.get("_search_plan"), dict) and bool(
            payload.get("_search_plan")
        )
        if status == "running" and not pairs:
            warnings.append("tâche running sans événement outil dans la session")
        return {
            "task": task,
            "result": result,
            "illustration": illustration,
            "errors": errors,
            "warnings": warnings,
            "metrics": metrics,
        }

    if status != "done":
        # Cancelled tasks are intentional operator actions; other non-done
        # statuses (failed/review) still deserve a look.
        if status not in {"cancelled", "archived"}:
            warnings.append(f"statut terminal non audité : {status}")
        metrics["task_status"] = status
        return {
            "task": task,
            "result": result,
            "illustration": illustration,
            "errors": errors,
            "warnings": warnings,
            "metrics": metrics,
        }

    # ── DB invariants ──────────────────────────────────────────────────
    if result is None:
        errors.append("tâche done sans ligne resolver_results")
    else:
        result_status = str(result.get("status") or "")
        metrics["result_status"] = result_status
        metrics["asset_id"] = result.get("asset_id")
        if result_status not in TERMINAL_OK:
            errors.append(f"statut de résultat inconnu : {result_status!r}")
        if result.get("segment_id") != segment_id:
            errors.append(
                f"segment incohérent : tâche {segment_id!r} ≠ résultat "
                f"{result.get('segment_id')!r}"
            )
        evidence = str(result.get("evidence") or "").strip()
        if len(evidence) < 30:
            errors.append("evidence absente ou trop courte")
        elif len(evidence) < 80:
            warnings.append("evidence très courte")

        if result_status in {"match", "partial"}:
            if illustration is None:
                errors.append("match/partial sans illustration")
            else:
                metrics["illustration_asset"] = illustration.get("asset_id")
                if str(illustration.get("asset_id") or "") != str(
                    result.get("asset_id") or ""
                ):
                    errors.append(
                        "asset_id de l'illustration ≠ asset_id du résultat"
                    )
                for field in ("image_url", "page_url", "source_id"):
                    if not str(illustration.get(field) or "").strip():
                        errors.append(f"illustration sans {field}")
                width = int(illustration.get("width") or 0)
                height = int(illustration.get("height") or 0)
                if width < 240 or height < 240:
                    warnings.append(f"image petite : {width}×{height}")
                quality = _json(illustration.get("quality")) or []
                if isinstance(quality, list) and quality:
                    warnings.append(
                        f"avertissements qualité image : {len(quality)}"
                    )
            latest = reviews[-1] if reviews else None
            if latest is None or latest.get("decision") != "valide":
                errors.append("match/partial sans validation opérateur valide")
            else:
                review_asset = str(latest.get("asset_id") or "")
                if review_asset and review_asset != str(result.get("asset_id") or ""):
                    errors.append("validation opérateur sur un autre asset")
                if illustration is not None and not _same_url(
                    str(latest.get("image_url") or ""),
                    str(illustration.get("image_url") or ""),
                ):
                    errors.append("validation opérateur sur une autre image")
                reviewed_at = str(latest.get("reviewed_at") or "")
                result_at = str(result.get("updated_at") or "")
                if reviewed_at and result_at and reviewed_at > result_at:
                    warnings.append(
                        "validation opérateur postérieure au résultat enregistré"
                    )
        elif result_status in {"no_match", "ambiguous"}:
            if illustration is not None:
                errors.append(
                    f"{result_status} avec une illustration résiduelle en base"
                )

    if status == "done" and not str(task.get("note") or "").strip():
        warnings.append("tâche done sans note de finish")

    # ── tool events ───────────────────────────────────────────────────
    # Calls left without a result event were interrupted mid-flight (process
    # restart): they are not completed searches and carry no budget evidence.
    search_pairs = [
        pair
        for pair in by_name.get("catalog_search", [])
        if pair.get("result_ts")
    ]
    successful_searches: list[dict[str, Any]] = []
    rejected_searches: list[dict[str, Any]] = []
    source_problems: list[str] = []
    judge_warnings = 0
    for pair in search_pairs:
        text = str(pair.get("result") or "")
        if SEARCH_RE.search(text) or LEGACY_SEARCH_RE.search(text):
            successful_searches.append(pair)
            if "juge indisponible" in text:
                judge_warnings += 1
            for match in SOURCE_PROBLEM_RE.finditer(text):
                source_problems.append(f"{match.group(1)}={match.group(2)}")
        elif any(marker in text for marker in REJECTED_SEARCH_MARKERS):
            rejected_searches.append(pair)
        else:
            warnings.append("catalog_search sans résultat identifiable")
    metrics["searches_total"] = len(search_pairs)
    metrics["searches_ok"] = len(successful_searches)
    metrics["searches_rejected"] = len(rejected_searches)
    metrics["judge_warnings"] = judge_warnings
    metrics["source_problems"] = sorted(set(source_problems))

    starts = list(activation_starts or [])
    max_activation_searches = _max_per_activation(successful_searches, starts)
    if max_activation_searches > max_searches:
        errors.append(
            f"{max_activation_searches} catalog_search réussis dans une même "
            f"activation > budget {max_searches}"
        )
    for pair in successful_searches:
        match = SEARCH_RE.search(str(pair.get("result") or ""))
        if match and int(match.group(2)) > max_searches:
            errors.append(
                f"budget annoncé {match.group(2)} > configuré {max_searches}"
            )
    if judge_warnings:
        warnings.append(f"juge indisponible sur {judge_warnings} recherche(s)")
    if source_problems:
        warnings.append(
            "sources en erreur/timeout : " + ", ".join(sorted(set(source_problems)))
        )

    plan = payload.get("_search_plan")
    plan_calls = by_name.get("search_plan", [])
    metrics["has_plan"] = isinstance(plan, dict) and bool(plan)
    if successful_searches and not metrics["has_plan"]:
        warnings.append("recherches sans search_plan enregistré")
    if isinstance(plan, dict) and plan:
        pivot = plan.get("date_pivot")
        date_from = plan.get("date_from")
        date_to = plan.get("date_to")
        if not isinstance(pivot, int):
            errors.append("plan sans date_pivot entier")
        else:
            if not isinstance(date_from, int) or date_from > pivot - 2:
                warnings.append(
                    f"plan : date_from={date_from} ne couvre pas pivot-2 ({pivot - 2})"
                )
            if not isinstance(date_to, int) or date_to < pivot:
                errors.append(f"plan : date_to={date_to} < pivot {pivot}")
        anonymous = plan.get("anonymous_actors") or []
        candidates = plan.get("candidate_actors") or []
        if anonymous and len(candidates) < 2:
            errors.append("plan : acteur anonyme sans 2 candidats nommés")
        if anonymous and len(candidates) > 3:
            warnings.append(
                f"plan : {len(candidates)} candidats pour un acteur anonyme (>3)"
            )
        if not plan_calls and successful_searches:
            warnings.append("plan en payload mais aucun appel search_plan tracé")

    for pair in successful_searches:
        args = pair.get("args") if isinstance(pair.get("args"), dict) else {}
        query = str(args.get("query") or "")
        words = re.findall(
            r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’-][0-9A-Za-zÀ-ÖØ-öø-ÿ]+)*", query
        )
        if len(words) > 8:
            warnings.append(f"requête longue acceptée : {query!r}")

    previews = by_name.get("preview_candidate", [])
    records = by_name.get("record_illustration", [])
    asks = by_name.get("ask_operator", [])
    verdicts = by_name.get("record_result", [])
    finishes = by_name.get("finish", [])
    metrics["previews"] = len(previews)
    metrics["record_illustration_calls"] = len(records)
    metrics["ask_operator_calls"] = len(asks)
    metrics["record_result_calls"] = len(verdicts)
    metrics["finish_calls"] = len(finishes)
    if records:
        first_record = records[0].get("ts") or ""
        if not any((preview.get("ts") or "") <= first_record for preview in previews):
            warnings.append(
                "record_illustration sans preview_candidate préalable"
            )
    if result is not None and result.get("status") in {"match", "partial"}:
        if not asks:
            errors.append("match/partial sans appel ask_operator")
        if not verdicts:
            errors.append("match/partial sans appel record_result")
    if result is not None and result.get("status") in {"no_match", "ambiguous"}:
        if not verdicts:
            errors.append(f"{result['status']} sans appel record_result")
    if not finishes:
        warnings.append("aucun appel finish tracé")
    max_activation_previews = _max_per_activation(previews, starts)
    if max_activation_previews > 5:
        warnings.append(
            f"{max_activation_previews} preview_candidate dans une même "
            "activation (> 5)"
        )
    return {
        "task": task,
        "result": result,
        "illustration": illustration,
        "errors": errors,
        "warnings": warnings,
        "metrics": metrics,
    }


def audit_database(
    db_path: Path,
    *,
    since: str | None = None,
    task_ids: list[int] | None = None,
    max_searches: int = DEFAULT_MAX_SEARCHES,
) -> dict[str, Any]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        query = "SELECT * FROM tasks WHERE start_agent = 'resolver'"
        params: list[Any] = []
        if since:
            query += " AND created_at >= ?"
            params.append(since)
        if task_ids:
            placeholders = ",".join("?" for _ in task_ids)
            query += f" AND id IN ({placeholders})"
            params.extend(task_ids)
        query += " ORDER BY id"
        tasks = [dict(row) for row in con.execute(query, params).fetchall()]
        if not tasks:
            return {
                "db": str(db_path),
                "tasks": [],
                "summary": {},
                "errors": [],
                "warnings": [],
            }
        ids = [int(task["id"]) for task in tasks]
        placeholders = ",".join("?" for _ in ids)
        results = {
            int(row["resolver_task_id"]): dict(row)
            for row in con.execute(
                f"SELECT * FROM resolver_results WHERE resolver_task_id IN ({placeholders})",
                ids,
            )
        }
        illustrations = {
            int(row["resolver_task_id"]): dict(row)
            for row in con.execute(
                f"SELECT * FROM resolver_illustrations WHERE resolver_task_id IN ({placeholders})",
                ids,
            )
        }
        reviews: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for row in con.execute(
            f"SELECT * FROM resolver_reviews WHERE resolver_task_id IN ({placeholders}) "
            "ORDER BY id",
            ids,
        ):
            reviews[int(row["resolver_task_id"])].append(dict(row))
        pairs = _load_pairs(con)
        activation_starts: dict[int, list[str]] = defaultdict(list)
        for row in con.execute(
            "SELECT session_id, ts FROM events WHERE kind = 'activation.start' "
            "AND session_id LIKE 'task:%' ORDER BY ts"
        ):
            raw_id = str(row["session_id"]).split(":", 1)[-1]
            try:
                activation_starts[int(raw_id)].append(str(row["ts"]))
            except ValueError:
                continue
    finally:
        con.close()

    audited = [
        audit_task(
            task,
            results.get(int(task["id"])),
            illustrations.get(int(task["id"])),
            reviews.get(int(task["id"]), []),
            pairs.get(int(task["id"]), []),
            max_searches=max_searches,
            activation_starts=activation_starts.get(int(task["id"]), []),
        )
        for task in tasks
    ]

    # Cross-task uniqueness check.
    asset_owners: dict[str, list[int]] = defaultdict(list)
    url_owners: dict[str, list[int]] = defaultdict(list)
    for item in audited:
        illustration = item["illustration"]
        task_id = int(item["task"]["id"])
        if illustration:
            if illustration.get("asset_id"):
                asset_owners[str(illustration["asset_id"])].append(task_id)
            if illustration.get("image_url"):
                url_owners[_same_url_key(illustration["image_url"])].append(task_id)
    for asset_id, owners in asset_owners.items():
        if len(owners) > 1:
            audited.append(
                {
                    "task": {"id": owners[-1]},
                    "result": None,
                    "illustration": None,
                    "errors": [
                        f"asset {asset_id} réutilisé par plusieurs tâches : {owners}"
                    ],
                    "warnings": [],
                    "metrics": {},
                }
            )
    for url, owners in url_owners.items():
        if len(owners) > 1:
            audited.append(
                {
                    "task": {"id": owners[-1]},
                    "result": None,
                    "illustration": None,
                    "errors": [
                        f"image réutilisée par plusieurs tâches : {owners} ({url})"
                    ],
                    "warnings": [],
                    "metrics": {},
                }
            )

    result_counts = Counter(
        str(item["metrics"].get("result_status"))
        for item in audited
        if item["metrics"].get("result_status")
    )
    all_errors = [
        f"#{item['task'].get('id')}: {message}"
        for item in audited
        for message in item["errors"]
    ]
    all_warnings = [
        f"#{item['task'].get('id')}: {message}"
        for item in audited
        for message in item["warnings"]
    ]
    return {
        "db": str(db_path),
        "max_searches": max_searches,
        "tasks": audited,
        "summary": {
            "audited": len(audited),
            "done": sum(
                1 for item in audited if item["task"].get("status") == "done"
            ),
            "running": sum(
                1 for item in audited if item["task"].get("status") == "running"
            ),
            "pending": sum(
                1 for item in audited if item["task"].get("status") == "pending"
            ),
            "result_counts": dict(sorted(result_counts.items())),
            "errors": len(all_errors),
            "warnings": len(all_warnings),
        },
        "errors": all_errors,
        "warnings": all_warnings,
    }


def _same_url_key(value: str) -> str:
    return str(value or "").strip().rstrip("/")


def render_markdown(report: dict[str, Any], *, verbose: bool = False) -> str:
    summary = report["summary"]
    lines = [
        "# Audit technique — Résolveur",
        "",
        f"Base : `{report['db']}` · budget configuré : {report.get('max_searches')}",
        f"Tâches auditées : {summary.get('audited', 0)} "
        f"(done={summary.get('done', 0)}, running={summary.get('running', 0)}, "
        f"pending={summary.get('pending', 0)})",
        "Résultats : "
        + ", ".join(
            f"{key}={value}" for key, value in summary.get("result_counts", {}).items()
        ),
        f"**Erreurs : {summary.get('errors', 0)} · Avertissements : "
        f"{summary.get('warnings', 0)}**",
        "",
    ]
    if report["errors"]:
        lines.append("## Erreurs")
        lines.extend(f"- {item}" for item in report["errors"])
        lines.append("")
    if report["warnings"]:
        lines.append("## Avertissements")
        lines.extend(f"- {item}" for item in report["warnings"][:80])
        if len(report["warnings"]) > 80:
            lines.append(f"- … {len(report['warnings']) - 80} autre(s)")
        lines.append("")
    rows = []
    for item in report["tasks"]:
        task = item["task"]
        metrics = item["metrics"]
        if not verbose and not item["errors"] and not item["warnings"]:
            continue
        rows.append(
            (
                int(task["id"]),
                str(metrics.get("segment_id") or ""),
                str(metrics.get("task_status") or task.get("status") or ""),
                str(metrics.get("result_status") or "—"),
                str(metrics.get("asset_id") or "—"),
                f"{metrics.get('searches_ok', 0)}/{metrics.get('searches_total', 0)}",
                "oui" if metrics.get("has_plan") else "non",
                f"{len(item['errors'])}/{len(item['warnings'])}",
            )
        )
    if rows:
        lines.append("## Tâches avec anomalies" if not verbose else "## Toutes les tâches")
        lines.append(
            "| tâche | segment | état | résultat | asset | recherches | plan | E/A |"
        )
        lines.append("|---|---|---|---|---|---|---|---|")
        for row in rows:
            lines.append("| " + " | ".join(str(part) for part in row) + " |")
        lines.append("")
    if not report["tasks"]:
        lines.append("Aucune tâche du Résolveur.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--since", help="filtre ISO sur tasks.created_at")
    parser.add_argument("--task", type=int, action="append", dest="tasks")
    parser.add_argument(
        "--max-searches",
        type=int,
        default=DEFAULT_MAX_SEARCHES,
        help="budget catalog_search attendu (défaut 8)",
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--md-out", type=Path)
    parser.add_argument("--strict", action="store_true", help="code retour 1 si erreurs")
    args = parser.parse_args(argv)

    report = audit_database(
        args.db,
        since=args.since,
        task_ids=args.tasks,
        max_searches=max(1, int(args.max_searches)),
    )
    markdown = render_markdown(report, verbose=args.verbose)
    print(markdown)
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(markdown + "\n", encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.strict and report["errors"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
