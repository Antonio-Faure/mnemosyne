"""Keyword-presence judge for resolver candidates.

The decision model reads the candidate **descriptions** (never the images) and
answers one `noul` question per keyword.  The code applies the 70/30 bands,
re-judges only ambiguous keywords, aggregates the weighted score, and ranks.
The model never decides to eliminate a candidate: the caller keeps the top K.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from mnemosyne.models import Asset
from mnemosyne.resolver.decision import DecisionClient
from mnemosyne.util import parse_year

Label = Literal["present", "absent", "incertain"]
DateLabel = Literal["present", "absent", "incertain", "none"]


@dataclass(frozen=True)
class JudgeConfig:
    batch_size: int = 5
    max_candidates: int = 200
    top_k: int = 30
    present_threshold: float = 0.70
    absent_threshold: float = 0.30
    keyword_weight: float = 1.0
    date_weight: float = 2.0
    #: Exact normalized presence is settled in code, without a model question.
    lexical_guard: bool = True


@dataclass
class KeywordResult:
    text: str
    probability: float | None
    label: Label
    rejudged: bool = False
    source: Literal["lexical", "model"] = "model"


@dataclass
class CandidateJudgement:
    asset: Asset
    keywords: list[KeywordResult]
    date_probability: float | None
    date_label: DateLabel
    total: float
    max_total: float

    @property
    def score_label(self) -> str:
        return f"{_fmt(self.total)}/{_fmt(self.max_total)}"

    @property
    def uncertain(self) -> bool:
        return any(item.label == "incertain" for item in self.keywords) or (
            self.date_label == "incertain"
        )

    def keyword_by_text(self, text: str) -> KeywordResult | None:
        folded = text.strip().casefold()
        for item in self.keywords:
            if item.text.casefold() == folded:
                return item
        return None

    def as_dict(self, *, model: str) -> dict[str, Any]:
        return {
            "asset_id": self.asset.id,
            "title": self.asset.title,
            "year": self.asset.year,
            "total": self.total,
            "max_total": self.max_total,
            "date_label": self.date_label,
            "date_probability": self.date_probability,
            "uncertain": self.uncertain,
            "keywords": [
                {
                    "text": item.text,
                    "probability": item.probability,
                    "label": item.label,
                    "rejudged": item.rejudged,
                    "source": item.source,
                }
                for item in self.keywords
            ],
            "model": model,
        }


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def _fold_text(value: str) -> str:
    """Lowercase, strip accents and normalise punctuation to single spaces."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", folded).split())


def keyword_in_text(keyword: str, text: str) -> bool:
    """Exact normalized presence, with word/phrase boundaries.

    'Citroen' matches 'Citroën'; 'ouvriers' does not match 'ouvrier'.
    A phrase must appear as a whole phrase. This settles obvious cases in code
    and keeps them out of the decision model's questions.
    """
    wanted = _fold_text(keyword)
    if not wanted:
        return False
    haystack = f" {_fold_text(text)} "
    return f" {wanted} " in haystack


def _bucket(probability: float | None, config: JudgeConfig) -> str:
    """present / absent / ambiguous for pass 1; incertain is a final label."""
    if probability is None:
        return "ambiguous"
    if probability >= config.present_threshold:
        return "present"
    if probability < config.absent_threshold:
        return "absent"
    return "ambiguous"


def _batches(items: list[Any], size: int) -> Iterable[list[Any]]:
    size = max(1, int(size))
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _date_window_label(date_from: int | None, date_to: int | None) -> str:
    if date_from is not None and date_to is not None:
        return str(date_from) if date_from == date_to else f"{date_from}-{date_to}"
    if date_from is not None:
        return f"depuis {date_from}"
    if date_to is not None:
        return f"jusqu'à {date_to}"
    return ""


def _candidate_payload(index: int, asset: Asset) -> dict[str, Any]:
    title = (asset.title or "").strip()[:300]
    description = (asset.description or "").strip()[:800]
    # Gallica often puts the useful caption in the title and only a
    # bibliographic reference in `description`. The judge must read both.
    text = " — ".join(
        part for part in (title, description, asset.creator or "") if part
    )
    return {
        "id": f"c{index}",
        "title": title,
        "description": description,
        "text": text[:1100],
        "date_text": asset.date_text,
        "year": asset.year,
        "creator": asset.creator,
        "source_id": asset.source_id,
    }


def _state(brief: str, candidates: list[tuple[int, Asset]]) -> list[str]:
    return [
        "BRIEF DE LA DEMANDE (contexte de la phrase, pas la réponse attendue) :\n"
        + brief[:4000],
        "CANDIDATS (JSON ; chaque candidat a un id c0, c1, ...) :\n"
        + json.dumps(
            [_candidate_payload(index, asset) for index, asset in candidates],
            ensure_ascii=False,
        ),
    ]


def _questions(
    candidates: list[tuple[int, Asset]],
    *,
    keywords: list[str],
    keyword_indices: dict[int, list[int]],
    strict: bool,
) -> dict[str, dict[str, Any]]:
    questions: dict[str, dict[str, Any]] = {}
    strict_note = (
        " Deuxième passe stricte : une allusion vague, un nom de famille seul, "
        "un fait déduit ou une simple période ne comptent pas. Si le titre et "
        "la description ne mentionnent pas explicitement le mot-clé, réponds false."
        if strict
        else ""
    )
    for index, _asset in candidates:
        for keyword_index in keyword_indices.get(index, []):
            keyword = keywords[keyword_index]
            questions[f"c{index}__k{keyword_index}"] = {
                "type": "noul",
                "instructions": (
                    f"Dans le candidat c{index}, le texte (titre + description) "
                    f"mentionne-t-il explicitement le mot-clé « {keyword} » ?{strict_note}"
                ),
                "criteria": {
                    "true": (
                        f"« {keyword} » est explicitement présent dans le titre "
                        "ou la description."
                    ),
                    "false": (
                        f"« {keyword} » est absent du titre et de la description, "
                        "seulement allusif, ou le texte ne permet pas de l'affirmer."
                    ),
                },
            }
    return questions


def _probability(answer: Any) -> float | None:
    if not isinstance(answer, dict):
        return None
    if answer.get("type") != "noul":
        return None
    value = answer.get("noul")
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    return None


async def judge_candidates(
    assets: list[Asset],
    *,
    brief: str,
    keywords: list[str],
    date_from: int | None,
    date_to: int | None,
    client: DecisionClient,
    config: JudgeConfig,
) -> list[CandidateJudgement]:
    """Score and rank candidates. Only missing keywords go to the model."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        text = " ".join(str(keyword).split())
        folded = text.casefold()
        if not text or folded in seen:
            continue
        seen.add(folded)
        cleaned.append(text)
    if not cleaned:
        raise ValueError("aucun mot-clé fourni au juge")
    if len(cleaned) > 15:
        raise ValueError("trop de mots-clés : 15 maximum")

    candidates = list(enumerate(assets[: max(1, int(config.max_candidates))]))
    if not candidates:
        return []
    date_window = date_from is not None or date_to is not None
    payloads = {index: _candidate_payload(index, asset) for index, asset in candidates}

    # ── exact normalized presence is settled here, not by the model ──────
    lexical_hits: dict[int, set[int]] = {}
    pending: dict[int, list[int]] = {}
    for index, _asset in candidates:
        hits = {
            keyword_index
            for keyword_index, keyword in enumerate(cleaned)
            if config.lexical_guard
            and keyword_in_text(keyword, payloads[index]["text"])
        }
        lexical_hits[index] = hits
        pending[index] = [
            keyword_index
            for keyword_index in range(len(cleaned))
            if keyword_index not in hits
        ]

    # ── date is exact metadata, not a model question ────────────────────
    date_labels: dict[int, DateLabel] = {}
    date_probs: dict[int, float | None] = {}
    for index, asset in candidates:
        if not date_window:
            date_labels[index] = "none"
            date_probs[index] = None
            continue
        year = asset.year
        if year is None:
            year = parse_year(asset.date_text or "")
        if year is None:
            date_labels[index] = "incertain"
            date_probs[index] = None
            continue
        in_window = (date_from is None or year >= date_from) and (
            date_to is None or year <= date_to
        )
        date_labels[index] = "present" if in_window else "absent"
        date_probs[index] = 1.0 if in_window else 0.0

    keyword_probs: dict[int, dict[int, float | None]] = {
        index: {} for index, _asset in candidates
    }
    for index, _asset in candidates:
        for keyword_index in lexical_hits[index]:
            keyword_probs[index][keyword_index] = 1.0

    # ── pass 1: only candidates with at least one missing keyword ────────
    pass1_candidates = [
        (index, asset) for index, asset in candidates if pending[index]
    ]
    for batch in _batches(pass1_candidates, config.batch_size):
        result = await client.decide(
            state=_state(brief, batch),
            questions=_questions(
                batch,
                keywords=cleaned,
                keyword_indices=pending,
                strict=False,
            ),
        )
        for index, _asset in batch:
            for keyword_index in pending[index]:
                keyword_probs[index][keyword_index] = _probability(
                    result.answers.get(f"c{index}__k{keyword_index}")
                )

    # ── pass 2: only model-ambiguous keywords, strict criterion ──────────
    ambiguous: dict[int, list[int]] = {}
    for index, _asset in candidates:
        items = [
            keyword_index
            for keyword_index in pending[index]
            if _bucket(keyword_probs[index].get(keyword_index), config) == "ambiguous"
        ]
        if items:
            ambiguous[index] = items

    rejudged: set[tuple[int, int]] = set()
    pass2_candidates = [
        (index, asset) for index, asset in candidates if ambiguous.get(index)
    ]
    for batch in _batches(pass2_candidates, config.batch_size):
        result = await client.decide(
            state=_state(brief, batch),
            questions=_questions(
                batch,
                keywords=cleaned,
                keyword_indices=ambiguous,
                strict=True,
            ),
        )
        for index, _asset in batch:
            for keyword_index in ambiguous.get(index, []):
                keyword_probs[index][keyword_index] = _probability(
                    result.answers.get(f"c{index}__k{keyword_index}")
                )
                rejudged.add((index, keyword_index))

    # ── final labels, score and ranking ──────────────────────────────────
    judgements: list[CandidateJudgement] = []
    for index, asset in candidates:
        results: list[KeywordResult] = []
        for keyword_index, keyword in enumerate(cleaned):
            if keyword_index in lexical_hits[index]:
                results.append(
                    KeywordResult(
                        text=keyword,
                        probability=1.0,
                        label="present",
                        source="lexical",
                    )
                )
                continue
            probability = keyword_probs[index].get(keyword_index)
            bucket = _bucket(probability, config)
            label: Label = (
                "present"
                if bucket == "present"
                else "absent"
                if bucket == "absent"
                else "incertain"
            )
            results.append(
                KeywordResult(
                    text=keyword,
                    probability=probability,
                    label=label,
                    rejudged=(index, keyword_index) in rejudged,
                    source="model",
                )
            )
        total = sum(
            config.keyword_weight for item in results if item.label == "present"
        ) + (config.date_weight if date_labels[index] == "present" else 0.0)
        max_total = config.keyword_weight * len(results) + (
            config.date_weight if date_window else 0.0
        )
        judgements.append(
            CandidateJudgement(
                asset=asset,
                keywords=results,
                date_probability=date_probs[index],
                date_label=date_labels[index],
                total=total,
                max_total=max_total,
            )
        )

    judgements.sort(
        key=lambda item: (
            -item.total,
            0 if item.date_label == "present" else 1,
            -sum((kw.probability or 0.0) for kw in item.keywords),
            item.asset.id,
        )
    )
    return judgements
