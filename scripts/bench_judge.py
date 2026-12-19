"""Benchmark the keyword judge across batch sizes.

Dry-run (default): deterministic fake decision client, measures batching and
aggregation overhead. `--live` calls Perplexity Decider through OpenRouter; it
requires OPENROUTER_API_KEY (or the vault key) and uses a smaller candidate set.

    PYTHONPATH=src .venv/bin/python scripts/bench_judge.py
    PYTHONPATH=src .venv/bin/python scripts/bench_judge.py --live --live-candidates 30
"""

from __future__ import annotations

import argparse
import asyncio
import time

from mnemosyne.models import Asset
from mnemosyne.resolver.decision import DecisionClient, resolve_openrouter_key
from mnemosyne.resolver.judge import JudgeConfig, judge_candidates


class FakeDecisionClient:
    def __init__(self, latency: float = 0.0):
        self.latency = latency
        self.calls = 0

    async def decide(self, *, state, questions):
        self.calls += 1
        if self.latency:
            await asyncio.sleep(self.latency)
        answers = {key: {"type": "noul", "noul": 0.9} for key in questions}
        from mnemosyne.resolver.decision import DecisionResult

        return DecisionResult(
            answers=answers, model="fake-decider", usage={}, latency_s=self.latency
        )


def _assets(count: int) -> list[Asset]:
    return [
        Asset.build(
            "gallica",
            f"bench-{index}",
            title=f"André Citroën, grève, Javel {index}",
            description=(
                "André Citroën lors d'une grève des ouvriers au quai de Javel "
                "en 1927 ; photographie de presse."
            ),
            year=1927,
            date_text="1927",
        )
        for index in range(count)
    ]


def _keywords(count: int) -> list[str]:
    base = ["André Citroën", "grève", "Javel", "ouvriers", "1927", "usine"]
    while len(base) < count:
        base.append(f"mot-clé {len(base) + 1}")
    return base[:count]


async def _run(
    *,
    candidates: int,
    keywords: int,
    batch_size: int,
    live: bool,
    model: str,
    latency: float,
) -> None:
    assets = _assets(candidates)
    client = (
        DecisionClient(
            api_key=resolve_openrouter_key(),
            model=model,
            timeout=60.0,
        )
        if live
        else FakeDecisionClient(latency=latency)
    )
    started = time.perf_counter()
    judgements = await judge_candidates(
        assets,
        brief="André Citroën pendant la grève de 1927 au quai de Javel.",
        keywords=_keywords(keywords),
        date_from=1927,
        date_to=1927,
        client=client,
        config=JudgeConfig(
            batch_size=batch_size,
            max_candidates=max(1, candidates),
            top_k=min(30, candidates),
        ),
    )
    elapsed = time.perf_counter() - started
    calls = getattr(client, "calls", 1)
    print(
        f"batch={batch_size:>2}  candidates={len(judgements):>3}  "
        f"calls={calls:>3}  elapsed={elapsed:6.2f}s  "
        f"per_candidate={elapsed / max(1, len(judgements)) * 1000:7.1f}ms"
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=int, default=150)
    parser.add_argument("--keywords", type=int, default=6)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--live-candidates", type=int, default=30)
    parser.add_argument("--latency", type=float, default=0.02)
    parser.add_argument("--model", default="perplexity/pplx-decider-v1.3:free")
    args = parser.parse_args()
    if args.live and not resolve_openrouter_key():
        raise SystemExit(
            "OPENROUTER_API_KEY absent : configure-le ou utilise le dry-run."
        )
    count = args.live_candidates if args.live else args.candidates
    print(
        f"{'LIVE' if args.live else 'DRY-RUN'} — {count} candidats, "
        f"{args.keywords} mots-clés"
    )
    for batch_size in (2, 3, 5, 10):
        await _run(
            candidates=count,
            keywords=args.keywords,
            batch_size=batch_size,
            live=args.live,
            model=args.model,
            latency=args.latency,
        )


if __name__ == "__main__":
    asyncio.run(main())
