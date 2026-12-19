"""Decision-model triage for web leads (sources and historical context).

TinySearch returns ranked pages; a decision model then answers one closed
question per lead. The model can only *demote* a lead with high confidence:
an uncertain lead is kept and marked, because missing a real source is more
expensive than showing one weak lead. The resolver agent remains the final
judge.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from mnemosyne.http import domain_of
from mnemosyne.resolver.decision import DecisionClient

TriageLabel = Literal["present", "incertain", "absent"]
TriageKind = Literal["source", "context"]


@dataclass(frozen=True)
class TriageConfig:
    batch_size: int = 10
    present_threshold: float = 0.70
    absent_threshold: float = 0.30
    #: Never return fewer than this many leads when enough raw results exist.
    min_keep: int = 3


@dataclass
class TriagedLead:
    lead: dict[str, str]
    probability: float | None
    label: TriageLabel
    rechecked: bool = False
    fallback: bool = False


@dataclass
class TriageResult:
    kept: list[TriagedLead] = field(default_factory=list)
    dropped: list[TriagedLead] = field(default_factory=list)
    calls: int = 0
    questions: int = 0
    model: str = ""


def _batches(items: list[Any], size: int) -> Iterable[list[Any]]:
    size = max(1, int(size))
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _probability(answer: Any) -> float | None:
    if not isinstance(answer, dict) or answer.get("type") != "noul":
        return None
    value = answer.get("noul")
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    return None


def _bucket(probability: float | None, config: TriageConfig) -> str:
    if probability is None:
        return "ambiguous"
    if probability >= config.present_threshold:
        return "present"
    if probability < config.absent_threshold:
        return "absent"
    return "ambiguous"


def _lead_payload(index: int, lead: dict[str, str]) -> dict[str, str]:
    url = str(lead.get("url") or "").strip()
    return {
        "id": f"c{index}",
        "title": " ".join(str(lead.get("title") or "").split())[:300],
        "url": url[:500],
        "site_name": str(lead.get("site_name") or domain_of(url))[:120],
        "snippet": " ".join(str(lead.get("snippet") or "").split())[:700],
    }


def _state(query: str, kind: TriageKind, leads: list[tuple[int, dict[str, str]]]) -> list[str]:
    label = "SOURCE" if kind == "source" else "CONTEXTE HISTORIQUE"
    return [
        f"RECHERCHE WEB — {label}\nSUJET : {query[:500]}",
        "PISTES (JSON ; chaque piste a un id c0, c1, ...) :\n"
        + json.dumps(
            [_lead_payload(index, lead) for index, lead in leads],
            ensure_ascii=False,
        ),
    ]


def _question(kind: TriageKind, index: int, query: str, strict: bool) -> dict[str, Any]:
    if kind == "source":
        instructions = (
            f"Dans la piste c{index}, la page permet-elle d'identifier une source "
            f"patrimoniale concrète (institution, fonds d'archives, photothèque, "
            f"conservatoire, catalogue, API/IIIF) ou un agrégateur, sur "
            f"« {query} » ?"
        )
        true = (
            "Le titre, le domaine ou l'extrait nomme une institution "
            "patrimoniale, un fonds, une collection, une photothèque, un "
            "conservatoire, un catalogue ou un agrégateur, avec un rapport "
            "explicite au sujet — même si le site qui l'héberge est amateur."
        )
        false = (
            "C'est un réseau social, un article ou un blog purement historique "
            "sans référence à un fonds/une collection, une page commerciale, un "
            "annuaire généraliste, une encyclopédie, ou le rapport au sujet est "
            "absent."
        )
        strict_note = (
            " Deuxième passe stricte : si le titre, le domaine et l'extrait ne "
            "nomment pas une institution, un fonds, une collection, une "
            "photothèque, un conservatoire ou un catalogue, réponds false."
        )
    else:
        instructions = (
            f"Dans la piste c{index}, la page est-elle susceptible de fournir "
            f"un contexte historique fiable sur « {query} » (personne, lieu, "
            f"événement, technique, entreprise) ?"
        )
        true = (
            "Le titre et l'extrait traitent explicitement du sujet historique "
            "et proviennent d'une source éditoriale, institutionnelle ou "
            "encyclopédique."
        )
        false = (
            "Page commerciale, SEO, réseau social, homonyme sans rapport, ou "
            "contenu qui ne traite pas du sujet."
        )
        strict_note = (
            " Deuxième passe stricte : si le titre et l'extrait ne montrent pas "
            "un lien historique explicite avec le sujet, réponds false."
        )
    return {
        "type": "noul",
        "instructions": instructions + (strict_note if strict else ""),
        "criteria": {"true": true, "false": false},
    }


def _questions(
    kind: TriageKind,
    leads: list[tuple[int, dict[str, str]]],
    *,
    query: str,
    strict: bool,
) -> dict[str, dict[str, Any]]:
    return {
        f"c{index}__keep": _question(kind, index, query, strict)
        for index, _lead in leads
    }


async def triage_leads(
    leads: list[dict[str, str]],
    *,
    query: str,
    kind: TriageKind,
    client: DecisionClient,
    config: TriageConfig,
) -> TriageResult:
    """Keep/demote leads with a calibrated binary question per candidate."""
    candidates = list(enumerate(leads))
    if not candidates:
        return TriageResult()

    probabilities: dict[int, float | None] = {}
    rechecked: set[int] = set()
    calls = 0
    questions = 0
    model = ""

    for batch in _batches(candidates, config.batch_size):
        result = await client.decide(
            state=_state(query, kind, batch),
            questions=_questions(kind, batch, query=query, strict=False),
        )
        calls += 1
        questions += len(batch)
        model = result.model or model
        for index, _lead in batch:
            probabilities[index] = _probability(
                result.answers.get(f"c{index}__keep")
            )

    ambiguous = [
        (index, lead)
        for index, lead in candidates
        if _bucket(probabilities.get(index), config) == "ambiguous"
    ]
    for batch in _batches(ambiguous, config.batch_size):
        result = await client.decide(
            state=_state(query, kind, batch),
            questions=_questions(kind, batch, query=query, strict=True),
        )
        calls += 1
        questions += len(batch)
        model = result.model or model
        for index, _lead in batch:
            probabilities[index] = _probability(
                result.answers.get(f"c{index}__keep")
            )
            rechecked.add(index)

    triaged: list[TriagedLead] = []
    for index, lead in candidates:
        probability = probabilities.get(index)
        bucket = _bucket(probability, config)
        label: TriageLabel = (
            "present"
            if bucket == "present"
            else "absent"
            if bucket == "absent"
            else "incertain"
        )
        triaged.append(
            TriagedLead(
                lead=lead,
                probability=probability,
                label=label,
                rechecked=index in rechecked,
            )
        )

    kept = [item for item in triaged if item.label != "absent"]
    dropped = [item for item in triaged if item.label == "absent"]
    minimum = max(0, min(int(config.min_keep), len(triaged)))
    if len(kept) < minimum:
        rescued = sorted(
            dropped,
            key=lambda item: (-(item.probability or 0.0), item.lead.get("url", "")),
        )
        for item in rescued[: minimum - len(kept)]:
            item.label = "incertain"
            item.fallback = True
            kept.append(item)
        dropped = [item for item in dropped if not item.fallback]

    kept.sort(
        key=lambda item: (
            0 if item.label == "present" else 1,
            1 if item.fallback else 0,
            -(item.probability or 0.0),
        )
    )
    dropped.sort(key=lambda item: (item.probability if item.probability is not None else 1.0))

    return TriageResult(
        kept=kept,
        dropped=dropped,
        calls=calls,
        questions=questions,
        model=model,
    )
