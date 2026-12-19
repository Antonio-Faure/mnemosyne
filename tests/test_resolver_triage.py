import asyncio

from mnemosyne.resolver.decision import DecisionResult
from mnemosyne.resolver.triage import TriageConfig, _question, triage_leads


class FakeDecisionClient:
    def __init__(self, first, second=None):
        self.first = first
        self.second = second
        self.calls: list[dict] = []

    async def decide(self, *, state, questions):
        self.calls.append(questions)
        strict = any(
            "Deuxième passe stricte" in question["instructions"]
            for question in questions.values()
        )
        table = self.second if strict and self.second is not None else self.first
        answers = {}
        for key in questions:
            index = int(key[1:].split("__", 1)[0])
            answers[key] = {"type": "noul", "noul": table[index]}
        return DecisionResult(
            answers=answers, model="fake-decider", usage={}, latency_s=0.0
        )


def _leads(count: int) -> list[dict[str, str]]:
    return [
        {
            "title": f"Lead {index}",
            "url": f"https://example{index}.org/page",
            "snippet": "extrait",
            "site_name": f"example{index}.org",
        }
        for index in range(count)
    ]


def test_source_triage_accepts_archival_leads_on_amateur_sites():
    question = _question("source", 0, "Citroën 1933", strict=False)
    assert "photothèque" in question["instructions"]
    assert "amateur" in question["criteria"]["true"]
    assert "blog purement historique" in question["criteria"]["false"]

    strict = _question("source", 0, "Citroën 1933", strict=True)
    assert "Deuxième passe stricte" in strict["instructions"]
    assert "photothèque" in strict["instructions"]


def test_triage_drops_only_confident_negatives_and_rechecks_ambiguous():
    client = FakeDecisionClient(
        first={0: 0.95, 1: 0.10, 2: 0.50, 3: 0.65},
        second={2: 0.80, 3: 0.20},
    )
    result = asyncio.run(
        triage_leads(
            _leads(4),
            query="Citroën 1933",
            kind="source",
            client=client,
            config=TriageConfig(min_keep=0),
        )
    )
    assert [item.label for item in result.kept] == ["present", "present"]
    assert [item.lead["url"] for item in result.dropped] == [
        "https://example1.org/page",
        "https://example3.org/page",
    ]
    assert result.kept[0].lead["url"] == "https://example0.org/page"
    assert result.kept[0].rechecked is False
    assert result.kept[1].lead["url"] == "https://example2.org/page"
    assert result.kept[1].rechecked is True
    assert result.calls == 2
    assert result.questions == 6
    assert result.model == "fake-decider"


def test_triage_keeps_uncertain_leads():
    client = FakeDecisionClient(first={0: 0.50, 1: 0.90}, second={0: 0.50})
    result = asyncio.run(
        triage_leads(
            _leads(2),
            query="sujet",
            kind="context",
            client=client,
            config=TriageConfig(min_keep=0),
        )
    )
    assert len(result.kept) == 2
    assert {item.label for item in result.kept} == {"incertain", "present"}
    assert result.dropped == []


def test_triage_rescues_leads_to_respect_min_keep():
    client = FakeDecisionClient(first={0: 0.05, 1: 0.10, 2: 0.20})
    result = asyncio.run(
        triage_leads(
            _leads(3),
            query="sujet",
            kind="source",
            client=client,
            config=TriageConfig(min_keep=2),
        )
    )
    assert len(result.kept) == 2
    assert all(item.fallback for item in result.kept)
    assert len(result.dropped) == 1
    assert result.kept[0].probability >= result.kept[1].probability


def test_triage_batches_questions():
    client = FakeDecisionClient(first={index: 0.9 for index in range(23)})
    result = asyncio.run(
        triage_leads(
            _leads(23),
            query="sujet",
            kind="source",
            client=client,
            config=TriageConfig(batch_size=10),
        )
    )
    assert result.calls == 3
    assert result.questions == 23
    assert len(result.kept) == 23
