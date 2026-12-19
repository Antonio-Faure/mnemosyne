"""Live batch-size benchmark for the keyword judge.

One catalog search, then the same candidate set is judged at batch sizes
1, 2, 3, 5 and 10. Batch 1 is the reference: label agreement, probability
MAE, top-10 overlap, latency and call count show what (if anything) is lost
when candidates are grouped.

    PYTHONPATH=src .venv/bin/python scripts/bench_judge_catalog.py
"""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path

from mnemosyne.catalog import Catalog
from mnemosyne.config import load_config
from mnemosyne.db import Database
from mnemosyne.engine import Engine
from mnemosyne.resolver.decision import DecisionClient, resolve_openrouter_key
from mnemosyne.resolver.documents import filter_assets
from mnemosyne.resolver.judge import JudgeConfig, judge_candidates, keyword_in_text
from mnemosyne.vault import Vault

# Segment 66 of the Citroën corpus: wage cuts → strikes, 1933.
SENTENCE = (
    "Malgré cette épée de Damoclès, André Citroën investit dans la traction "
    "et baisse les salaires, ce qui déclenche de très grandes grèves des "
    "ouvriers au quai de Javel en 1933."
)
KEYWORDS = ["Citroën", "grève", "ouvriers", "salaires", "Javel"]
BATCHES = (1, 2, 3, 5, 10)


def _labels(judgements) -> dict[tuple[str, str], str]:
    return {
        (item.asset.id, keyword.text.casefold()): keyword.label
        for item in judgements
        for keyword in item.keywords
    }


def _probabilities(judgements) -> dict[tuple[str, str], float]:
    return {
        (item.asset.id, keyword.text.casefold()): keyword.probability
        for item in judgements
        for keyword in item.keywords
        if keyword.probability is not None
    }


def _top(judgements, n: int = 10) -> list[str]:
    return [item.asset.id for item in judgements[:n]]


def _text(asset) -> str:
    return " ".join(
        part for part in (asset.title, asset.description, asset.creator or "") if part
    )


def _lexical_hits(assets, keywords: list[str]) -> int:
    return sum(
        1
        for asset in assets
        for keyword in keywords
        if keyword_in_text(keyword, _text(asset))
    )


async def _fetch(config, source: str, query: str, year: int, limit: int, count: int):
    db = Database(config.db_file())
    try:
        Catalog(config.sources_path, db).sync()
    finally:
        db.close()
    engine = Engine(config)
    try:
        assets = await engine.search(query, source_ids=[source], limit=limit)
    finally:
        await engine.aclose()
        engine.db.close()
    assets = filter_assets(assets, date_from=year, date_to=year, document_type="any")
    return assets[:count]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="gallica_agences_photos")
    parser.add_argument("--query", default="Citroën 1933")
    parser.add_argument("--year", type=int, default=1933)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--candidates", type=int, default=30)
    parser.add_argument("--model", default="perplexity/pplx-decider-v1.3:free")
    args = parser.parse_args()

    config = load_config(Path("config/config.yaml"))
    vault = Vault(config.vault_file) if config.vault_file.exists() else None
    key = resolve_openrouter_key(vault.get if vault else None)
    if not key:
        raise SystemExit("OPENROUTER_API_KEY / openrouter_api_key absent")

    assets = await _fetch(
        config, args.source, args.query, args.year, args.limit, args.candidates
    )
    print(
        f"{len(assets)} candidats — {args.source}, requête={args.query!r}, "
        f"date={args.year}, {len(KEYWORDS)} mots-clés"
    )
    if not assets:
        raise SystemExit("aucun candidat : vérifie la source/Gallica")
    for asset in assets[:5]:
        print(f"  - {asset.year} {asset.title[:90]}")

    results = {}
    for batch_size in BATCHES:
        client = DecisionClient(
            api_key=key,
            model=args.model,
            timeout=60.0,
        )
        started = time.perf_counter()
        judgements = await judge_candidates(
            assets,
            brief=SENTENCE,
            keywords=KEYWORDS,
            date_from=args.year,
            date_to=args.year,
            client=client,
            config=JudgeConfig(
                batch_size=batch_size,
                max_candidates=max(1, len(assets)),
                top_k=30,
            ),
        )
        elapsed = time.perf_counter() - started
        results[batch_size] = {
            "judgements": judgements,
            "elapsed": elapsed,
            "calls": client.calls,
            "questions": client.questions,
            "usage": dict(client.usage),
        }
        print(
            f"batch={batch_size:>2} — {len(judgements)} jugements, "
            f"{client.calls} appels, {client.questions} questions, "
            f"{client.usage['input_tokens']} tokens entrée, {elapsed:.1f}s"
        )

    baseline = results[1]
    base_labels = _labels(baseline["judgements"])
    base_probs = _probabilities(baseline["judgements"])
    base_top = _top(baseline["judgements"])
    base_total = {item.asset.id: item.total for item in baseline["judgements"]}

    print("\n=== comparaison à batch 1 ===")
    lexical = _lexical_hits(assets, KEYWORDS)
    total_labels = len(assets) * len(KEYWORDS)
    print(
        f"\nPrésence lexicale gratuite : {lexical}/{total_labels} labels "
        f"({lexical / total_labels:.0%}) ; seuls les absents partent au modèle."
    )
    print(
        "batch | accord | MAE | top10 | Δ score | incertains | appels | "
        "questions | tokens | tok/question | tok/image | max req | temps"
    )
    for batch_size in BATCHES:
        entry = results[batch_size]
        labels = _labels(entry["judgements"])
        probs = _probabilities(entry["judgements"])
        common = set(labels) & set(base_labels)
        agree = sum(1 for key in common if labels[key] == base_labels[key])
        agreement = agree / len(common) if common else 0.0
        common_probs = set(probs) & set(base_probs)
        mae = (
            sum(abs(probs[key] - base_probs[key]) for key in common_probs)
            / len(common_probs)
            if common_probs
            else 0.0
        )
        top_overlap = len(set(_top(entry["judgements"])) & set(base_top))
        total_delta = (
            sum(
                abs(item.total - base_total.get(item.asset.id, 0))
                for item in entry["judgements"]
            )
            / len(entry["judgements"])
        )
        uncertain = sum(
            1 for item in entry["judgements"] if item.uncertain
        )
        usage = entry["usage"]
        questions = int(entry["questions"])
        tokens = int(usage.get("input_tokens") or 0)
        per_question = tokens / questions if questions else 0.0
        per_image = tokens / len(entry["judgements"]) if entry["judgements"] else 0.0
        print(
            f"{batch_size:>5} | {agreement:6.1%} | {mae:5.3f} | "
            f"{top_overlap:>2}/10 | {total_delta:7.2f} | "
            f"{uncertain:>10} | {entry['calls']:>6} | {questions:>9} | "
            f"{tokens:>6} | {per_question:>11.1f} | {per_image:>8.1f} | "
            f"{int(usage.get('max_input_tokens') or 0):>7} | {entry['elapsed']:5.1f}s"
        )

    print("\n=== désaccords vs batch 1 ===")
    for batch_size in BATCHES[1:]:
        labels = _labels(results[batch_size]["judgements"])
        probs = _probabilities(results[batch_size]["judgements"])
        diffs = [
            (candidate, keyword, base_labels[(candidate, keyword)], label,
             base_probs.get((candidate, keyword)), probs.get((candidate, keyword)))
            for (candidate, keyword), label in labels.items()
            if (candidate, keyword) in base_labels
            and label != base_labels[(candidate, keyword)]
        ]
        if not diffs:
            print(f"batch {batch_size}: aucun désaccord de label")
            continue
        print(f"batch {batch_size}: {len(diffs)} désaccord(s)")
        for candidate, keyword, old, new, old_p, new_p in diffs[:8]:
            print(
                f"  {candidate} · {keyword}: {old} ({old_p}) → {new} ({new_p})"
            )


if __name__ == "__main__":
    asyncio.run(main())
