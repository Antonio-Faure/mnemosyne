"""Keyword-presence judge: 70/30 bands, strict second pass, ranking."""

from __future__ import annotations

import json

import pytest

from mnemosyne.models import Asset
from mnemosyne.resolver.decision import DecisionResult
from mnemosyne.resolver.judge import (
    JudgeConfig,
    _bucket,
    _candidate_payload,
    judge_candidates,
)


class FakeDecisionClient:
    def __init__(self, pass1: dict[str, float], pass2: dict[str, float] | None = None):
        self.pass1 = pass1
        self.pass2 = pass2 or {}
        self.calls: list[tuple[bool, int]] = []
        self.states: list[str] = []

    async def decide(self, *, state, questions):
        strict = any(
            "Deuxième passe stricte" in question.get("instructions", "")
            for question in questions.values()
        )
        self.calls.append((strict, len(questions)))
        self.states.append(json.dumps(state, ensure_ascii=False))
        table = self.pass2 if strict else self.pass1
        answers = {}
        for key in questions:
            probability = table.get(key)
            if probability is None:
                answers[key] = {"type": "refusal"}
            else:
                answers[key] = {"type": "noul", "noul": probability}
        return DecisionResult(
            answers=answers, model="fake-decider", usage={}, latency_s=0.0
        )


def _asset(
    asset_id: str, title: str, description: str, year: int | None = 1927
) -> Asset:
    return Asset.build(
        "gallica",
        asset_id,
        title=title,
        description=description,
        year=year,
        date_text=str(year) if year is not None else None,
    )


def test_candidate_payload_keeps_the_title_with_a_bibliographic_description():
    asset = _asset(
        "a0",
        "30/3/33, fermeture chez Citroën [grève contre la baisse des salaires]",
        "Référence bibliographique : Rol, 171249",
    )
    payload = _candidate_payload(0, asset)
    assert "grève" in payload["text"]
    assert "Citroën" in payload["text"]
    assert "Référence bibliographique" in payload["text"]


@pytest.mark.asyncio
async def test_lexical_presence_skips_the_model():
    assets = [
        _asset(
            "a0",
            "30/3/33, fermeture chez Citroën [grève contre la baisse des salaires]",
            "Référence bibliographique : Rol, 171249",
            year=1933,
        )
    ]
    client = FakeDecisionClient({})
    result = await judge_candidates(
        assets,
        brief="La grève de 1933 chez Citroën.",
        keywords=["Citroën", "grève"],
        date_from=1933,
        date_to=1933,
        client=client,
        config=JudgeConfig(lexical_guard=True),
    )
    assert client.calls == []
    assert [item.source for item in result[0].keywords] == ["lexical", "lexical"]
    assert result[0].score_label == "4/4"  # 2 keywords + date 2


@pytest.mark.asyncio
async def test_judge_binarizes_rejudges_and_ranks():
    assets = [
        _asset("a0", "André Citroën et la grève", "André Citroën lors d'une grève."),
        _asset("a1", "Portrait", "Portrait d'André Citroën."),
    ]
    client = FakeDecisionClient(
        {
            "c0__k0": 0.90,
            "c0__k1": 0.42,
            "c0__date": 0.90,
            "c1__k0": 0.90,
            "c1__k1": 0.10,
            "c1__date": 0.90,
        },
        {"c0__k1": 0.80},
    )
    result = await judge_candidates(
        assets,
        brief="André Citroën pendant la grève de 1927.",
        keywords=["André Citroën", "grève"],
        date_from=1927,
        date_to=1927,
        client=client,
        config=JudgeConfig(batch_size=5, lexical_guard=False),
    )
    assert result[0].asset.source_asset_id == "a0"
    assert result[0].score_label == "4/4"
    assert result[0].keywords[1].label == "present"
    assert result[0].keywords[1].rejudged is True
    assert result[1].score_label == "3/4"
    assert result[1].keywords[1].label == "absent"
    # pass 1 batch + pass 2 batch
    assert len(client.calls) == 2
    assert client.calls[1] == (True, 1)


@pytest.mark.asyncio
async def test_judge_marks_incertain_and_counts_absent():
    assets = [_asset("a0", "André Citroën", "Un portrait.", year=None)]
    client = FakeDecisionClient(
        {"c0__k0": 0.50, "c0__date": 0.50},
        {"c0__k0": 0.50, "c0__date": 0.50},
    )
    result = await judge_candidates(
        assets,
        brief="André Citroën en 1927.",
        keywords=["grève"],
        date_from=1927,
        date_to=1927,
        client=client,
        config=JudgeConfig(),
    )
    assert result[0].keywords[0].label == "incertain"
    assert result[0].date_label == "incertain"
    assert result[0].score_label == "0/3"
    assert result[0].uncertain is True


@pytest.mark.asyncio
async def test_judge_batches_150_candidates_without_eliminating():
    assets = [_asset(f"a{i}", "Citroën", "André Citroën à Javel.") for i in range(150)]
    client = FakeDecisionClient({f"c{i}__k0": 0.95 for i in range(150)})
    result = await judge_candidates(
        assets,
        brief="André Citroën à Javel.",
        keywords=["André Citroën"],
        date_from=None,
        date_to=None,
        client=client,
        config=JudgeConfig(batch_size=5, lexical_guard=False),
    )
    assert len(result) == 150
    assert len(client.calls) == 30  # 150 / 5, no second pass
    assert result[0].score_label == "1/1"


@pytest.mark.asyncio
async def test_judge_sends_no_image_to_the_decision_model():
    assets = [_asset("a0", "Citroën", "André Citroën à Javel.")]
    client = FakeDecisionClient({"c0__k0": 0.9})
    await judge_candidates(
        assets,
        brief="André Citroën à Javel.",
        keywords=["salaires"],
        date_from=None,
        date_to=None,
        client=client,
        config=JudgeConfig(),
    )
    state = "".join(client.states)
    assert "data:image" not in state
    assert "image_url" not in state


def test_threshold_boundaries():
    config = JudgeConfig(present_threshold=0.70, absent_threshold=0.30)
    assert _bucket(0.70, config) == "present"
    assert _bucket(0.699, config) == "ambiguous"
    assert _bucket(0.30, config) == "ambiguous"
    assert _bucket(0.299, config) == "absent"


@pytest.mark.asyncio
async def test_judge_deduplicates_keywords():
    assets = [_asset("a0", "Citroën", "André Citroën à Javel.")]
    client = FakeDecisionClient({"c0__k0": 0.9})
    result = await judge_candidates(
        assets,
        brief="André Citroën à Javel.",
        keywords=["grève", "Grève", " grève "],
        date_from=None,
        date_to=None,
        client=client,
        config=JudgeConfig(),
    )
    assert len(result[0].keywords) == 1
    assert client.calls[0] == (False, 1)
