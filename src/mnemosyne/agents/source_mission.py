"""Structured end of an Atelier source mission: the `finish_source` tool.

A source mission exposes a second Stirrup finish tool (`finish_source`) so its
outcome is written as data (`tasks.outcome` + `resolver_requests`) when the
session ends. Free-text `finish` notes are never parsed to decide a source's
fate; a mission closed without `finish_source` is failed by the supervisor.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field
from stirrup.core.models import Tool, ToolResult, ToolUseCountMetadata
from stirrup.tools.finish import SIMPLE_FINISH_TOOL

from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.resolver.source_requests import record_mission_outcome

FinishOutcome = Literal["added", "covered", "refused", "no_access", "abandoned"]

_GITHUB_PR_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)(?:[/?#]\S*)?$"
)


class FinishSourceParams(BaseModel):
    """Structured outcome of a source mission, written as data on finish."""

    outcome: FinishOutcome = Field(
        description=(
            "Mission outcome: added (source merged via PR), covered (an existing "
            "canonical source covers the request), refused (institution/licence "
            "refusal), no_access (no usable endpoint) or abandoned (documented "
            "technical dead end)."
        )
    )
    summary: str = Field(description="Short factual summary of the mission outcome.")
    evidence: str = Field(
        description="Proof: files/tests, refusal rule, endpoint check or dead end."
    )
    pr_url: str | None = Field(
        default=None,
        description="Required for outcome=added: GitHub pull request URL.",
    )
    canonical_source_id: str | None = Field(
        default=None,
        description=(
            "Required for outcome=covered: existing canonical source id covering "
            "the request."
        ),
    )
    verification: Any = Field(
        default=None,
        description=(
            "Required for outcome=added: verification query, asset count and one "
            "example asset/URL."
        ),
    )


def _ok(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(content=content, metadata=ToolUseCountMetadata())


def _fail(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(
        content=content, success=False, metadata=ToolUseCountMetadata()
    )


def _payload(task: dict) -> dict:
    try:
        payload = json.loads(task.get("payload") or "{}")
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def is_source_mission(db: Database, task_id: int | None) -> bool:
    """True when the task payload is a structured resolver source mission."""
    if task_id is None:
        return False
    task = db.get_task(int(task_id))
    return task is not None and _payload(task).get("kind") == "resolver_source"


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple, set)):
        return bool(value)
    return True


def _parse_github_pr_url(value: str | None) -> tuple[str, str] | None:
    match = _GITHUB_PR_RE.match(str(value or "").strip())
    if not match:
        return None
    return match.group(1).lower(), match.group(2).lower()


def _normalize_configured_repo(raw: Any) -> str | None:
    value = str(raw or "").strip()
    if not value:
        return None
    value = re.sub(r"^https?://github\.com/", "", value, flags=re.IGNORECASE)
    value = value.removesuffix(".git").strip("/")
    parts = value.split("/")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return None
    return f"{parts[0]}/{parts[1]}".lower()


def _configured_repos(config: Config) -> set[str]:
    repos: set[str] = set()
    dev = getattr(config, "dev", None)
    for raw in (
        getattr(dev, "github_repo", ""),
        getattr(getattr(config, "identity", None), "repo_url", ""),
    ):
        repo = _normalize_configured_repo(raw)
        if repo:
            repos.add(repo)
    return repos


def _matches_configured_repo(config: Config, value: str | None) -> bool:
    parsed = _parse_github_pr_url(value)
    if parsed is None:
        return False
    repos = _configured_repos(config)
    if not repos:
        return False
    return f"{parsed[0]}/{parsed[1]}" in repos


def build_finish_source_tool(config: Config, db: Database, task_id: int | None) -> Tool:
    """Build the `finish_source` finish tool bound to one mission task."""

    async def finish_source_exec(p: FinishSourceParams) -> ToolResult[ToolUseCountMetadata]:
        if task_id is None:
            return _fail("finish_source exige une mission de source ouverte")
        task = db.get_task(int(task_id))
        if task is None:
            return _fail(f"mission #{task_id} introuvable")
        if _payload(task).get("kind") != "resolver_source":
            return _fail(
                "finish_source est réservé aux missions de source "
                "(payload.kind=resolver_source) ; utilise finish pour cette tâche."
            )
        if task.get("outcome"):
            return _fail(
                f"issue déjà enregistrée pour la mission #{task_id} "
                f"({task['outcome']}) : ne termine pas deux fois."
            )

        summary = str(p.summary or "").strip()
        if not summary:
            return _fail("summary obligatoire : résume factuellement l'issue.")
        evidence = str(p.evidence or "").strip()
        if not evidence:
            return _fail(
                "evidence obligatoire : donne la preuve (fichier/test, règle de "
                "refus, endpoint vérifié ou impasse)."
            )

        pr_url: str | None = None
        canonical: str | None = None
        verification = p.verification

        if p.outcome == "added":
            if _parse_github_pr_url(p.pr_url) is None:
                return _fail(
                    "outcome added exige pr_url : une URL de pull request GitHub "
                    "(https://github.com/<owner>/<repo>/pull/<n>)."
                )
            if not _matches_configured_repo(config, p.pr_url):
                expected = ", ".join(sorted(_configured_repos(config))) or "configuré"
                return _fail(
                    f"outcome added exige pr_url dans le dépôt GitHub configuré "
                    f"({expected}) : {str(p.pr_url or '').strip()} n'en fait pas "
                    "partie."
                )
            if not _has_value(verification):
                return _fail(
                    "outcome added exige verification : la requête-témoin, le "
                    "nombre d'assets et un exemple d'asset/URL."
                )
            pr_url = str(p.pr_url or "").strip()
        elif p.outcome == "covered":
            raw_canonical = str(p.canonical_source_id or "").strip()
            if not raw_canonical:
                return _fail(
                    "outcome covered exige canonical_source_id (source existante "
                    "qui couvre déjà la demande)."
                )
            from mnemosyne.catalog import Catalog
            from mnemosyne.models import SourceDescriptor
            from mnemosyne.source_identity import resolve_source_identity

            descriptors = list(
                Catalog(config.sources_path, db).load_descriptors()
            )
            known_ids = {descriptor.id for descriptor in descriptors}
            for record in db.list_sources():
                try:
                    descriptor = SourceDescriptor(**(record.get("descriptor") or {}))
                except Exception:  # noqa: BLE001 - ignore malformed legacy rows
                    continue
                if descriptor.id not in known_ids:
                    descriptors.append(descriptor)
                    known_ids.add(descriptor.id)
            identity = resolve_source_identity(descriptors, raw_canonical)
            if identity.descriptor is None:
                return _fail(
                    f"canonical_source_id {raw_canonical!r} n'existe pas dans le "
                    "catalogue : une couverture exige une source canonique existante."
                )
            canonical = identity.canonical_id
        else:
            # refused / no_access / abandoned: evidence is the proof.
            pr_url = None

        try:
            ready = record_mission_outcome(
                db,
                int(task_id),
                outcome=p.outcome,
                summary=summary,
                evidence=evidence,
                pr_url=pr_url,
                canonical_source_id=canonical,
                verification=verification,
            )
        except Exception as exc:  # noqa: BLE001 - never crash the session
            return _fail(f"issue de mission non enregistrée : {exc}")

        if p.outcome == "added":
            tail = (
                f"demande(s) en pr_open (PR {pr_url}) : la résolution reste "
                "parquée jusqu'au merge et au sync du catalogue."
            )
        else:
            tail = "demande(s) terminale(s)"
            if ready:
                tail += f" ; résolution(s) réarmée(s) : {', '.join(map(str, ready))}"
            tail += " — aucune PR ouverte."
        return _ok(f"mission #{task_id} terminée : outcome={p.outcome} — {tail}. {summary}")

    return Tool(
        name="finish_source",
        description=(
            "End an Atelier source mission with its structured outcome (added, "
            "covered, refused, no_access or abandoned) and evidence. Required on "
            "resolver_source missions. Open a PR only for added, with its GitHub "
            "pr_url and verification; abandoned/refused outcomes never create a "
            "branch or PR."
        ),
        parameters=FinishSourceParams,
        executor=finish_source_exec,
    )


def mission_finish_tools(
    config: Config, db: Database, task_id: int | None
) -> list[Tool] | None:
    """Finish tools for a source mission: native `finish` + `finish_source`.

    Returns None for ordinary tasks so callers keep Stirrup's default `finish`.
    """
    if not is_source_mission(db, task_id):
        return None
    return [SIMPLE_FINISH_TOOL, build_finish_source_tool(config, db, task_id)]
