#!/usr/bin/env python3
"""Audit catalog_search result relevance: query vs title vs metadata.

Reads the reconstructed pairs (``data/outbox/tool-pairs.jsonl``), extracts the
candidate assets from each `catalog_search` result, and flags visible
incoherences:

* no query term in the title/description (or only one generic term);
* a text document (book, periodical, map) returned for a visual query;
* a date far from the requested period;
* a natural-history / foreign source for a French historical query;
* a person-name homonym (David-Weill vs David d'Angers, etc.);
* duplicate titles in the same result.

Outputs:
    data/outbox/catalog-relevance.jsonl   one row per candidate, with flags
    data/outbox/catalog-relevance-summary.md

Usage:
    python scripts/audit_catalog_relevance.py
    python scripts/audit_catalog_relevance.py --pairs data/outbox/tool-audit-today/tool-pairs.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# text / result parsing
# ---------------------------------------------------------------------------

STOP = set(
    "de la le les des du et a au aux en sur pour dans par avec un une the of "
    "and to in on for with".split()
)

VISUAL = (
    "portrait", "photographie", "photo", "affiche", "usine", "scene", "rue",
    "voiture", "batiment", "facade", "carte", "dessin", "tableau", "objet",
    "machine", "atelier", "siege", "banque", "illumin", "ciel", "fum", "avion",
    "salon", "exposition", "record", "montlh", "quai", "javel", "tour", "pont",
    "gare", "course", "essai", "visite", "inaugur", "panorama", "camion",
    "autobus", "taxi", "gravure", "lithographie", "peinture", "sculpture",
    "monument", "boulevard", "vehicule", "carrosserie", "publicit", "ecriture",
    "aerienne", "skywriting", "enseigne", "logo", "automobile",
)

PHOTO = ("portrait", "photographie", "photo", "affiche")

TEXT_MARKERS = (
    "revue", "journal", "organe", "correspondance", "catalogue", "annuaire",
    "bulletin", "memoires", "lettres", "histoire", "livre", "album", "guide",
    "rapport", "compte rendu", "actes", "etudes", "bibliographie",
    "dictionnaire", "encyclopedie", "periodique", "gazette", "hebdomadaire",
    "quotidien", "magazine", "roman", "poesie", "theatre", "recueil", "notices",
    "inventaire", "textes",
)

NOISE_SOURCES = {"gbif", "texas_history", "nb_no", "internet_archive", "openverse"}

#: Person names whose parts must match together for a portrait query.
PERSON_NAMES = {
    "andre citroen": ("andre", "citroen"),
    "bernard citroen": ("bernard", "citroen"),
    "david david-weill": ("david", "weill"),
    "david-weill": ("david", "weill"),
    "andre meyer": ("andre", "meyer"),
}
HOMONYMS = {
    "david d'angers": "David d'Angers (sculpteur) ≠ David-Weill",
    "david d angers": "David d'Angers (sculpteur) ≠ David-Weill",
}


def _ascii(value: Any) -> str:
    return (
        unicodedata.normalize("NFKD", str(value or ""))
        .encode("ascii", "ignore")
        .decode()
        .lower()
    )


def tokens(value: Any) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", _ascii(value))
        if len(token) > 1 and token not in STOP
    }


def _decode_text(text: str) -> str:
    return (
        text.replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\\\", "\\")
    )


def _extract_array(text: str) -> list[dict]:
    """Extract complete ``{...}`` objects from a possibly truncated JSON array."""
    index = text.find('[{"asset_id"')
    if index < 0:
        index = text.find("[{")
    if index < 0:
        return []
    chunk = text[index:]
    assets: list[dict] = []
    depth = 0
    start: int | None = None
    in_string = False
    escaped = False
    for offset, char in enumerate(chunk):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = offset
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    assets.append(json.loads(chunk[start : offset + 1]))
                except ValueError:
                    pass
                start = None
        elif char == "]" and depth == 0:
            break
    return assets


def extract_assets(raw: str) -> list[dict]:
    if not raw:
        return []
    text = raw
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        if parsed[0].get("asset_id"):
            return [item for item in parsed if isinstance(item, dict)]
        if parsed[0].get("type"):
            text = "\n".join(
                str(item.get("text") or "") for item in parsed if isinstance(item, dict)
            )
    return _extract_array(_decode_text(text))


def ark_kind(url: Any) -> str:
    match = re.search(r"ark:/12148/([a-z0-9]+)", str(url or ""))
    if not match:
        return ""
    prefix = match.group(1)
    if prefix.startswith("bpt6k"):
        return "text"
    if prefix.startswith("cb"):
        return "periodical"
    if prefix.startswith("bd6t"):
        return "map"
    if prefix.startswith("btv1b"):
        return "image"
    return prefix[:5]


# ---------------------------------------------------------------------------
# relevance analysis
# ---------------------------------------------------------------------------


def analyze(query: str, asset: dict) -> tuple[set[str], dict[str, Any]]:
    title = str(asset.get("title") or "")
    description = str(asset.get("description") or "")
    creator = str(asset.get("creator") or "")
    source = str(asset.get("source_id") or "")
    text = f"{title} {description} {creator}"
    query_tokens = tokens(query)
    text_tokens = tokens(text)
    overlap = query_tokens & text_tokens
    flags: set[str] = set()
    details: dict[str, Any] = {"overlap": sorted(overlap)}

    if not overlap:
        flags.add("NO_TERM")
    elif len(overlap) == 1 and len(query_tokens) >= 2:
        flags.add("WEAK")

    # Person-name homonyms: all parts of the full name must be present.
    query_ascii = " " + _ascii(query) + " "
    for name, parts in PERSON_NAMES.items():
        if name not in query_ascii:
            continue
        matched = [part for part in parts if part in text_tokens]
        if not matched:
            flags.add("NAME_MISSING")
        elif len(matched) < len(parts):
            flags.add("NAME_PARTIAL")
        if name.startswith("david"):
            for homonym in HOMONYMS:
                if homonym in _ascii(text):
                    flags.add("HOMONYM")
        break

    title_low = _ascii(title)
    ark = ark_kind(asset.get("image_url"))
    is_text = any(marker in title_low for marker in TEXT_MARKERS) or ark in (
        "text",
        "periodical",
    )
    query_low = _ascii(query)
    expects_visual = any(term in query_low for term in VISUAL) or bool(
        re.findall(r"\b(?:18|19|20)\d{2}\b", query_low)
    )
    expects_photo = any(term in query_low for term in PHOTO)
    if is_text and expects_visual:
        flags.add("TEXT_FOR_VISUAL")
    if is_text and expects_photo:
        flags.add("TEXT_FOR_PHOTO")
    if ark == "map" and expects_photo:
        flags.add("MAP_FOR_PHOTO")

    try:
        asset_year = int(asset.get("year")) if asset.get("year") is not None else None
    except (TypeError, ValueError):
        asset_year = None
    query_years = {
        int(token)
        for token in query_tokens
        if token.isdigit() and 1800 <= int(token) <= 2030
    }
    if query_years and asset_year:
        if min(abs(asset_year - year) for year in query_years) > 5:
            flags.add("DATE")
            details["year_gap"] = min(
                abs(asset_year - year) for year in query_years
            )

    if source in NOISE_SOURCES:
        if source == "gbif" and not any(
            term in query_tokens
            for term in ("plante", "animal", "botanique", "zoologie", "espece", "fossile")
        ):
            flags.add("SOURCE_NOISE")
        elif source == "texas_history" and not any(
            term in query_tokens for term in ("texas", "etats", "unis", "usa", "amerique")
        ):
            flags.add("SOURCE_NOISE")
        elif source == "nb_no" and not any(
            term in query_tokens for term in ("norvege", "norway", "norvegien")
        ):
            flags.add("SOURCE_NOISE")
        elif source == "internet_archive" and len(overlap) <= 1:
            flags.add("SOURCE_NOISE")

    return flags, details


SCORE = {
    "NO_TERM": 4,
    "HOMONYM": 4,
    "TEXT_FOR_PHOTO": 3,
    "TEXT_FOR_VISUAL": 3,
    "SOURCE_NOISE": 3,
    "NAME_MISSING": 2,
    "NAME_PARTIAL": 2,
    "DATE": 2,
    "MAP_FOR_PHOTO": 2,
    "WEAK": 1,
}


def score(flags: set[str]) -> int:
    return sum(SCORE.get(flag, 1) for flag in flags)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def build_rows(pairs: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for pair in pairs:
        if pair.get("tool") != "catalog_search":
            continue
        if pair.get("status") not in ("ok", "empty"):
            continue
        args = pair.get("args")
        try:
            args = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            args = {}
        query = str((args or {}).get("query") or "")
        assets = extract_assets(pair.get("result") or "")
        seen_titles: Counter[str] = Counter()
        for asset in assets:
            flags, details = analyze(query, asset)
            normalized_title = " ".join(_ascii(asset.get("title") or "").split())
            seen_titles[normalized_title] += 1
            if seen_titles[normalized_title] > 1:
                flags.add("DUPLICATE")
            rows.append(
                {
                    "query": query,
                    "session_id": pair.get("session_id"),
                    "call_ts": pair.get("call_ts"),
                    "source_id": asset.get("source_id"),
                    "asset_id": asset.get("asset_id"),
                    "title": asset.get("title"),
                    "creator": asset.get("creator"),
                    "year": asset.get("year"),
                    "date_text": asset.get("date_text"),
                    "page_url": asset.get("page_url"),
                    "image_url": asset.get("image_url"),
                    "description": asset.get("description"),
                    "ark_kind": ark_kind(asset.get("image_url")),
                    "overlap": details["overlap"],
                    "flags": sorted(flags),
                    "score": score(flags),
                }
            )
    return rows


def _short(value: Any, limit: int = 110) -> str:
    return " ".join(str(value or "").split())[:limit]


def build_report(rows: list[dict], pairs_count: int) -> str:
    flagged = [row for row in rows if row["flags"]]
    lines = [
        "# Audit de pertinence — `catalog_search`",
        "",
        f"- Paires `catalog_search` : **{pairs_count}**",
        f"- Candidats extraits : **{len(rows)}**",
        f"- Candidats avec au moins une incohérence : **{len(flagged)}** "
        f"({len(flagged) / len(rows) * 100:.0f} %)" if rows else "- Aucun candidat",
        "",
        "## Incohérences par type",
        "",
        "| flag | candidats |",
        "|---|---:|",
    ]
    counts = Counter(flag for row in rows for flag in row["flags"])
    labels = {
        "NO_TERM": "aucun terme de la requête",
        "WEAK": "un seul terme (générique)",
        "TEXT_FOR_VISUAL": "document texte pour une requête visuelle",
        "TEXT_FOR_PHOTO": "document texte pour une requête photo/portrait",
        "DATE": "date éloignée de plus de 5 ans",
        "SOURCE_NOISE": "source hors sujet (GBIF/Texas/Norvège…)",
        "NAME_MISSING": "nom de personne absent",
        "NAME_PARTIAL": "nom de personne partiel",
        "HOMONYM": "homonyme (David d'Angers ≠ David-Weill)",
        "MAP_FOR_PHOTO": "carte pour une requête photo",
        "DUPLICATE": "titre dupliqué dans le résultat",
    }
    for flag, count in counts.most_common():
        lines.append(f"| `{flag}` — {labels.get(flag, flag)} | {count} |")

    lines += ["", "## Pires requêtes", ""]
    by_query: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_query[row["query"]].append(row)
    ranked = []
    for query, items in by_query.items():
        bad = [item for item in items if item["flags"]]
        if len(items) < 2:
            continue
        ratio = len(bad) / len(items)
        ranked.append((ratio, len(items), sum(item["score"] for item in items), query, items))
    ranked.sort(key=lambda item: (-item[0], -item[2]))
    lines += [
        "| requête | candidats | incohérents | part | exemples de titres |",
        "|---|---:|---:|---:|---|",
    ]
    for ratio, count, _total, query, items in ranked[:15]:
        worst = sorted(items, key=lambda item: -item["score"])[:2]
        examples = " ; ".join(
            f"« {_short(item['title'], 55)} » ({item['source_id']})" for item in worst
        )
        lines.append(
            f"| « {_short(query, 90)} » | {count} | {sum(1 for i in items if i['flags'])} "
            f"| {ratio * 100:.0f} % | {examples} |"
        )

    lines += ["", "## Top 1 incohérent (ce que l’agent voit en premier)", ""]
    top_bad = [
        (items[0]["score"], query, items[0])
        for query, items in by_query.items()
        if items and items[0]["flags"]
    ]
    top_bad.sort(key=lambda item: (-item[0], item[1]))
    for _score, query, row in top_bad[:20]:
        lines.append(
            f"- **« {_short(query, 95)} »** → « {_short(row['title'], 95)} » "
            f"(`{row['source_id']}`, {row['year'] or '?'}) — "
            f"{', '.join(row['flags'])}"
        )
    lines.append("")

    lines += ["", "## Exemples concrets", ""]
    picks = sorted(flagged, key=lambda row: -row["score"])
    seen: set[tuple[str, str]] = set()
    for row in picks:
        key = (row["query"], str(row["title"]))
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f"- **Requête** : « {_short(row['query'], 100)} »  \n"
            f"  **Titre** : « {_short(row['title'], 110)} » — "
            f"`{row['source_id']}` / {row['ark_kind'] or '?'} / {row['year'] or '?'}  \n"
            f"  **Incohérences** : {', '.join(row['flags'])}"
        )
        if len(seen) >= 20:
            break

    lines += ["", "## Sources qui polluent", ""]
    by_source: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_source[str(row["source_id"])].append(row)
    lines += [
        "| source | candidats | sans terme | texte/visuel | date | source noise |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for source, items in sorted(
        by_source.items(), key=lambda item: -len(item[1])
    )[:20]:
        flags = Counter(flag for item in items for flag in item["flags"])
        lines.append(
            f"| `{source}` | {len(items)} | {flags['NO_TERM']} | "
            f"{flags['TEXT_FOR_VISUAL'] + flags['TEXT_FOR_PHOTO']} | "
            f"{flags['DATE']} | {flags['SOURCE_NOISE']} |"
        )

    lines += [
        "",
        "## Fichiers",
        "",
        "- `catalog-relevance.jsonl` : un candidat par ligne, avec `query`, `title`, "
        "`source_id`, `year`, `flags`, `score`.",
        "- `catalog-relevance-summary.md` : ce rapport.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", default="data/outbox/tool-pairs.jsonl")
    parser.add_argument("--out-dir", default="data/outbox")
    args = parser.parse_args()

    pairs_path = Path(args.pairs)
    with pairs_path.open(encoding="utf-8") as handle:
        pairs = [json.loads(line) for line in handle if line.strip()]
    catalog_pairs = [
        pair
        for pair in pairs
        if pair.get("tool") == "catalog_search" and pair.get("status") in ("ok", "empty")
    ]
    rows = build_rows(pairs)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "catalog-relevance.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    report = build_report(rows, len(catalog_pairs))
    (out_dir / "catalog-relevance-summary.md").write_text(report, encoding="utf-8")
    flagged = sum(1 for row in rows if row["flags"])
    print(
        f"pairs={len(catalog_pairs)} candidates={len(rows)} flagged={flagged}"
    )
    print(out_dir / "catalog-relevance.jsonl")
    print(out_dir / "catalog-relevance-summary.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
