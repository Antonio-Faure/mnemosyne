"""Browser agent (Stirrup) — drives the real Chrome through browser-harness.

Owns everything web: navigation, warmup, precise research, emails, forms,
obtaining access/keys, AND improving its own harness (helpers) and making videos.
It cannot edit the product code; it reports to the coder through the mailbox.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from stirrup import Agent
from stirrup.core.models import (
    EmptyParams,
    ImageContentBlock,
    Tool,
    ToolProvider,
    ToolResult,
    ToolUseCountMetadata,
)
from stirrup.tools.finish import SIMPLE_FINISH_TOOL

from mnemosyne import email_store
from mnemosyne.agents.mailbox import Mailbox
from mnemosyne.agents.outcome import AgentOutcome
from mnemosyne.agents.progress import ProgressWatch, watch_provider
from mnemosyne.agents.source_mission import mission_finish_tools
from mnemosyne.browser.recordings import prune_recordings
from mnemosyne.browser.stirrup_client import build_agent_client
from mnemosyne.config import Config
from mnemosyne.dev.git_ops import Git, GitError
from mnemosyne.dev.worktree import add_worktree
from mnemosyne.identity import disclosure
from mnemosyne.journal import Journal
from mnemosyne.logger import get_logger
from mnemosyne.operator.models import (
    EMAIL_APPROVAL_APPROVE_LABEL,
    EMAIL_APPROVAL_REJECT_LABEL,
    AskOperatorParams,
    WaitForEmailParams,
    email_approval_options,
)
from mnemosyne.util import atomic_write_text, ensure_dir, finish_text, load_prompt
from mnemosyne.vault import Vault

log = get_logger("browser_agent")

_MAX_OUTPUT = 4000
_SKILLS_MAX_CHARS = 12000
_MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024
_MARKER_MAX_BYTES = 4096
_STATE_RETENTION_S = 7 * 86400

_FALLBACK = "You are {name}, the browser agent of the Mnemosyne project. {disclosure} {skills}"


class BrowserCodeParams(BaseModel):
    code: str = Field(description="Python code executed against Chrome via browser-harness")


class HelperNameParams(BaseModel):
    name: str = Field(description="Helper file name, e.g. 'europeana.py'")


class WriteHelperParams(BaseModel):
    name: str = Field(description="Helper file name, e.g. 'europeana.py'")
    code: str = Field(description="Full Python content of the helper")


class PublishParams(BaseModel):
    summary: str = Field(description="Commit/PR message describing the helper change")


class SendMessageParams(BaseModel):
    to: str = Field(description="Recipient: 'coder'")
    body: str = Field(description="Message (never include secrets — use vault references)")


class RememberParams(BaseModel):
    key: str = Field(description="Vault key, e.g. 'europeana_api_key'")
    value: str = Field(description="Secret value to store (never sent in a message)")


class DraftEmailParams(BaseModel):
    """Create or rewrite the task's single active outgoing email draft."""

    send_id: int | None = Field(
        default=None,
        description=(
            "Existing draft/send id to edit (draft, pending_approval or rejected); "
            "omit to create the task's active draft."
        ),
    )
    to: list[str] = Field(description="Recipient addresses (To)")
    cc: list[str] = Field(default_factory=list, description="Carbon-copy addresses (Cc)")
    subject: str = Field(description="Exact email subject")
    body: str = Field(description="Exact full email body (plain text, complete)")


class RequestEmailApprovalParams(BaseModel):
    """Submit a draft to the operator for exact-draft approval."""

    send_id: int = Field(description="Id of the draft email to submit")


class BeginEmailSendParams(BaseModel):
    """Mark an approved email as being sent, right before clicking Gmail send."""

    send_id: int = Field(description="Id of the approved email")


class RecordEmailSentParams(BaseModel):
    """Attest that an email marked `sending` was actually sent from Gmail."""

    send_id: int = Field(description="Id of the in-flight email")
    message_id: str | None = Field(
        default=None,
        description="Optional Message-ID read from Gmail if available",
    )


class MarkEmailSendFailedParams(BaseModel):
    """Mark an in-flight email as failed after checking Gmail Sent."""

    send_id: int = Field(description="Id of the in-flight email")
    reason: str = Field(description="Why the email was not sent (checked in Gmail Sent)")

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("raison requise")
        return cleaned


def _sending_hint(send_id: int) -> str:
    return (
        "vérifie d'abord l'onglet « Envoyés » de Gmail, puis appelle "
        f"record_email_sent(send_id={send_id}) s'il y est, ou "
        f"mark_email_send_failed(send_id={send_id}, reason=...) s'il est absent "
        "— jamais de renvoi aveugle."
    )


def _active_send_refusal(send: dict) -> str:
    status = str(send["status"])
    send_id = int(send["id"])
    if status == "sending":
        return (
            f"un envoi e-mail est déjà en cours (#{send_id}, statut sending) : "
            + _sending_hint(send_id)
        )
    if status == "approved":
        return (
            f"un envoi e-mail est déjà approuvé (#{send_id}, statut approved) : "
            f"appelle begin_email_send(send_id={send_id}) pour l'envoyer, "
            "ou attends son issue avant d'en créer un autre."
        )
    if status == "pending_approval":
        return (
            f"un envoi e-mail est déjà en attente d'approbation (#{send_id}, "
            "statut pending_approval) : attends la réponse de l'opérateur, ou "
            f"modifie-le avec draft_email(send_id={send_id}) pour retirer la "
            "demande avant d'en créer un autre."
        )
    return (
        f"un envoi e-mail actif existe déjà (#{send_id}, statut {status}) : "
        f"modifie-le avec draft_email(send_id={send_id}) ou demande son "
        f"approbation avec request_email_approval(send_id={send_id}) avant "
        "d'en créer un autre."
    )


def _email_approval_question(send: dict) -> str:
    to_addresses = json.loads(send["to_addresses"])
    cc_addresses = json.loads(send["cc_addresses"])
    lines = [
        f"Approbation de l'e-mail #{send['id']} (tâche #{send['task_id']}) — "
        f"envoi depuis {send['account']}.",
        f"À : {', '.join(to_addresses)}",
        f"Cc : {', '.join(cc_addresses) if cc_addresses else '(aucun)'}",
        f"Objet : {send['subject']}",
        f"Empreinte du message : {send['message_hash']}",
        "",
        "Corps complet :",
        str(send["body"]),
        "",
        f"Réponds « {EMAIL_APPROVAL_APPROVE_LABEL} » pour envoyer exactement ce "
        f"brouillon, ou « {EMAIL_APPROVAL_REJECT_LABEL} » pour le refuser.",
    ]
    return "\n".join(lines)


#: vault entries only the operator may set
_RESERVED_VAULT_KEYS = frozenset({"github_token", "opencode_api_key", "openrouter_api_key"})

#: explicit allowlist of env vars handed to the harness subprocess (secrets stay
#: in our process; no `*_KEY`/`*_TOKEN` by construction)
_HARNESS_ENV_ALLOWED = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "DISPLAY",
    "TMPDIR",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "PYTHONPATH",
    "VIRTUAL_ENV",
    "BU_CDP_URL",
    "BH_HOME",
    "CHROME_PROFILE_DIR",
    "MNEMOSYNE_CLICK_STATE",
    "MNEMOSYNE_SCREENSHOT_STATE",
)


def _harness_env() -> dict[str, str]:
    """Environment for browser-harness: explicit allowlist, never ambient secrets."""
    return {
        name: os.environ[name] for name in _HARNESS_ENV_ALLOWED if name in os.environ
    }


#: `browser(code)` is a navigation tool, never a shell: a rogue snippet once ran
#: git in /repo (checkout + commit + PR). Refuse the escape vectors; the
#: `browser-harness video …` CLI stays allowed.
_FORBIDDEN_CODE = re.compile(
    r"\b__import__\b|\bos\.system\b|\bos\.popen\b|"
    r"\bsubprocess\b[\s\S]*\bgit\b|\bgit\b[\s\S]*\bsubprocess\b|"
    r"\bgit\s+(add|commit|push|checkout|switch|branch|remote|reset|clean)\b|"
    r"/repo\b|config/sources|src/mnemosyne",
    re.IGNORECASE,
)

#: One canonical action path: `click_at_xy` for clicks, js()/cdp() for reading
#: only. Prepended to every browser(code) snippet — executing in the harness
#: process, where the helpers are already imported — so retrying a submission
#: through another mechanism (or re-clicking the same spot) fails loudly instead
#: of duplicating the action. Fail-closed: a missing required helper aborts the
#: snippet instead of running without its guard.
_HARNESS_GUARD = r'''
# --- mnemosyne guard: fail-closed helpers, one click path, capture marker ---
import json as _mn_json, os as _mn_os, re as _mn_re, time as _mn_time

_mn_required_helpers = (
    "click_at_xy",
    "js",
    "cdp",
    "capture_screenshot",
    "goto_url",
    "wait_for_load",
)
_mn_scope = set(globals()) | set(locals())
_mn_missing_helpers = [
    name for name in _mn_required_helpers if name not in _mn_scope
]
if _mn_missing_helpers:
    raise RuntimeError(
        "mnemosyne: harness guard fail-closed — helpers requis absents: "
        + ", ".join(_mn_missing_helpers)
    )

# The harness runs each snippet in a fresh process: keep the recent clicks in
# memory AND in a state file scoped to this task (MNEMOSYNE_CLICK_STATE, set by
# the browser agent), so a re-click at the same spot is refused across snippets
# too. Wall-clock epoch timestamps (time.time), filtered into a 3s window;
# stale or future entries (clock skew, another run) never block a click.
_mn_click_state = _mn_os.environ.get("MNEMOSYNE_CLICK_STATE", "")
_mn_recent_clicks = []

def _mn_load_clicks():
    clicks = list(_mn_recent_clicks)
    if _mn_click_state:
        try:
            with open(_mn_click_state, encoding="utf-8") as _mn_fh:
                clicks.extend(
                    (float(px), float(py), float(ts))
                    for px, py, ts in _mn_json.load(_mn_fh)
                )
        except Exception:
            pass
    return clicks

_mn_real_click = click_at_xy

def click_at_xy(x, y, button="left", clicks=1):
    now = _mn_time.time()
    recent = [c for c in _mn_load_clicks() if 0.0 <= now - c[2] <= 3.0]
    for px, py, _t in recent:
        if abs(px - float(x)) <= 3 and abs(py - float(y)) <= 3:
            raise RuntimeError(
                "mnemosyne: double clic refuse vers (%s, %s) — verifie l'etat "
                "de la page (capture_screenshot/read_page) au lieu de "
                "recliquer, ne resoumets jamais" % (x, y)
            )
    entry = (float(x), float(y), now)
    _mn_recent_clicks.append(entry)
    if _mn_click_state:
        try:
            _mn_temp_state = _mn_click_state + ".tmp"
            with open(_mn_temp_state, "w", encoding="utf-8") as _mn_fh:
                _mn_json.dump((recent + [entry])[-20:], _mn_fh)
            _mn_os.replace(_mn_temp_state, _mn_click_state)
        except Exception:
            pass
    return _mn_real_click(x, y, button=button, clicks=clicks)

_mn_real_js = js
_mn_submit_js = _mn_re.compile(
    r"\.click\s*\(|requestSubmit|\.submit\s*\(|MouseEvent", _mn_re.I
)

def js(expression, target_id=None):
    if _mn_submit_js.search(expression or ""):
        raise RuntimeError(
            "mnemosyne: clic/soumission via js() interdit — js() sert a LIRE ; "
            "clique avec click_at_xy (une seule fois, puis verifie)"
        )
    return _mn_real_js(expression, target_id=target_id)

_mn_real_cdp = cdp

def cdp(method, *args, **kwargs):
    if method == "Input.dispatchMouseEvent":
        raise RuntimeError(
            "mnemosyne: clic via cdp() interdit — utilise click_at_xy ; "
            "cdp() sert a observer"
        )
    return _mn_real_cdp(method, *args, **kwargs)

_mn_real_capture_screenshot = capture_screenshot

def _mn_screenshot_path(result):
    if result is None:
        return None
    if isinstance(result, dict):
        for key in ("path", "file", "filename", "image"):
            if result.get(key):
                result = result[key]
                break
        else:
            return None
    try:
        raw = _mn_os.fspath(result)
    except TypeError:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if not raw:
        return None
    return _mn_os.path.realpath(raw)

def capture_screenshot(*args, **kwargs):
    result = _mn_real_capture_screenshot(*args, **kwargs)
    marker = _mn_os.environ.get("MNEMOSYNE_SCREENSHOT_STATE", "")
    shot = _mn_screenshot_path(result)
    if marker and shot:
        try:
            marker_dir = _mn_os.path.dirname(marker)
            if marker_dir:
                _mn_os.makedirs(marker_dir, exist_ok=True)
            tmp = marker + ".tmp"
            with open(tmp, "w", encoding="utf-8") as _mn_fh:
                _mn_fh.write(shot)
            _mn_os.replace(tmp, marker)
        except Exception:
            pass
    return result

# upstream #879: goto_url() is non-blocking; a capture in the same run can hit
# the navigation transition (-32000 "Not attached to an active page"). Settle
# the page before anything else observes it.
_mn_real_goto = goto_url

def goto_url(url):
    result = _mn_real_goto(url)
    try:
        wait_for_load(timeout=15.0)
    except Exception:
        pass
    return result
# --- end guard ---
'''


def _ok(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(content=content, metadata=ToolUseCountMetadata())


def _fail(content: str) -> ToolResult[ToolUseCountMetadata]:
    return ToolResult(content=content, success=False, metadata=ToolUseCountMetadata())


def _load_skills(repo: Path, limit: int = _SKILLS_MAX_CHARS) -> str:
    skills_dir = repo / "harness" / "skills"
    if not skills_dir.exists():
        return "(no skills available)"
    chunks: list[str] = []
    total = 0
    for path in sorted(skills_dir.glob("*.md")):
        if path.name.upper().startswith("README"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            continue
        block = f"### {path.stem}\n{text}\n"
        if total + len(block) > limit:
            break
        chunks.append(block)
        total += len(block)
    return "\n".join(chunks) or "(no skills available)"


class BrowserAgentToolProvider(ToolProvider):
    def __init__(
        self,
        config: Config,
        mailbox: Mailbox,
        *,
        token: str | None = None,
        journal: Journal | None = None,
        task_id: int | None = None,
        vault_get=None,
    ):
        self.config = config
        self.mailbox = mailbox
        self.vault_get = vault_get
        # messages live INSIDE the task's temporary mailbox
        self.task_id = task_id
        # the supervisor's database handle: one connection per turn, closed by
        # whoever opened it (run_pending_once) — no dedicated leak here
        self._db = mailbox.db
        self.journal = journal
        self.repo = Path(config.dev.repo_path or config.root)
        self.worktree = Path(config.data_path) / "agent-workspace" / "helpers-worktree"
        self._ensure_worktree()
        self._refresh_worktree()
        self._prune_recordings()
        # task-scoped click state: the harness is a fresh process per snippet,
        # so the anti-double-click guard needs a per-task file to remember
        # across snippets without one task blocking another
        task_key = "none" if task_id is None else str(task_id)
        workspace = Path(config.data_path) / "agent-workspace"
        ensure_dir(workspace)
        self.click_state = workspace / f"clicks-{task_key}.json"
        self.screenshot_state = workspace / f"screenshots-{task_key}.txt"
        self._active_screenshot_state: Path | None = None
        self._prune_state_files()
        self.helpers_dir = self.worktree / "harness" / "helpers"
        ensure_dir(self.helpers_dir)
        self.token = token
        self.git = Git(self.worktree, token)
        #: Stuck detection, not a deadline: a long mission that advances is left
        #: alone; only a freeze or a loop gets the honest-report nudge.
        self.progress = ProgressWatch(
            agent="browser",
            db=self._db,
            stall_after_s=config.agents.stall_after_s,
            stall_repeat=config.agents.stall_repeat,
        )

    def _prune_state_files(self) -> None:
        """Drop old per-task click/screenshot marker files (scratch state)."""
        try:
            workspace = self.click_state.parent
            if not workspace.is_dir():
                return
            cutoff = time.time() - _STATE_RETENTION_S
            for pattern in (
                "clicks-*.json",
                "clicks-*.json.tmp",
                "screenshots-*.txt",
                "screenshots-*.txt.tmp",
            ):
                for path in workspace.glob(pattern):
                    try:
                        if path.stat().st_mtime < cutoff:
                            path.unlink()
                    except OSError:
                        continue
        except Exception as exc:  # noqa: BLE001 - housekeeping must never block a run
            log.debug("prune state files failed (%s)", exc)

    def _prune_recordings(self) -> None:
        """Bound the disk: the harness never deletes its own recordings."""
        try:
            result = prune_recordings(keep=self.config.agents.recordings_keep)
        except Exception as exc:  # noqa: BLE001 - housekeeping must never block a run
            log.debug("prune recordings failed (%s)", exc)
            return
        if result.removed:
            log.info(
                "recordings: %d conservés, %d supprimés (%.0f Mo libérés)",
                result.kept,
                len(result.removed),
                result.freed_bytes / 1e6,
            )

    def _refresh_worktree(self) -> None:
        """Track the base branch so helpers published on main become visible.

        The worktree follows an `agent/*` branch after a publish, and a squash
        merge makes that branch diverge, so a fast-forward alone would never
        bring new helpers. We therefore re-point a local branch at the base
        branch (published commits stay in the repo), and we never touch a
        worktree that has uncommitted helper edits.
        """
        if not self._worktree_is_usable():
            return
        try:
            dirty = subprocess.run(
                ["git", "-C", str(self.worktree), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("helpers worktree refresh failed (%s)", exc)
            return
        if dirty.returncode == 0 and dirty.stdout.strip():
            log.debug("helpers worktree has local changes; keeping it as is")
            return
        base = self.config.dev.base_branch
        for args in (
            ["fetch", "--quiet", "origin", base],
            ["checkout", "-B", f"helpers/{base}", "--quiet", f"origin/{base}"],
        ):
            try:
                probe = subprocess.run(
                    ["git", "-C", str(self.worktree), *args],
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("helpers worktree refresh failed (%s)", exc)
                return
            if probe.returncode != 0:
                log.debug("helpers worktree refresh: %s", probe.stderr.strip()[:160])
                return
        log.info("helpers worktree aligned on origin/%s", base)

    def _worktree_is_usable(self) -> bool:
        """A .git file is not enough: the gitdir it points at must exist.

        The repo is also used from the host (different absolute path), so a
        worktree registered inside the container looks broken outside — and a
        stray `git worktree prune` on the host can drop its registration.
        """
        if not (self.worktree / ".git").exists():
            return False
        probe = subprocess.run(
            ["git", "-C", str(self.worktree), "rev-parse", "--git-dir"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return probe.returncode == 0

    def _ensure_worktree(self) -> None:
        if self._worktree_is_usable():
            return
        if self.worktree.exists():
            log.warning("helpers worktree unusable; recreating it")
            subprocess.run(
                ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.worktree)],
                capture_output=True,
                text=True,
                timeout=60,
            )
        try:
            add_worktree(self.repo, self.worktree, self.config.dev.base_branch)
        except Exception as exc:  # noqa: BLE001
            log.warning("helpers worktree unavailable (%s); using data dir", exc)
            ensure_dir(self.worktree)
            # make it a plain dir clone of the repo? fall back to no-git helpers
            self.worktree = Path(self.config.data_path) / "agent-workspace" / "helpers-worktree"

    def ask_operator_tool(self) -> Tool:
        """Finish tool registering a question and parking the task (no wait)."""

        async def ask_exec(p: AskOperatorParams):
            if self.task_id is None:
                return _fail(
                    "aucune tâche ouverte : impossible de questionner l'opérateur"
                )
            from mnemosyne.operator.telegram import register_ask

            try:
                registered = register_ask(
                    self._db,
                    agent="browser",
                    task_id=self.task_id,
                    question=p.question,
                    options=[o.model_dump() for o in p.options],
                    image_url=p.image_url,
                )
            except Exception as exc:  # noqa: BLE001 - never break the session
                return _fail(f"question non enregistrée : {exc}")
            note = (
                f"question enregistrée, session en pause (question "
                f"#{registered['ask_id']}) — la tâche sera réveillée par la "
                "réponse de l'opérateur."
            )
            if registered.get("queued"):
                note += (
                    " Une autre question de cet agent est déjà ouverte : "
                    "celle-ci sera envoyée ensuite."
                )
            return _ok(note)

        return Tool(
            name="ask_operator",
            description=(
                "Ask the human operator a multiple-choice question (only for "
                "blockers no agent can solve). Ends your turn: the question is "
                "registered and the task is parked until the operator answers."
            ),
            parameters=AskOperatorParams,
            executor=ask_exec,
        )

    def wait_for_email_tool(self) -> Tool:
        """Finish tool parking the task until a matching email arrives."""

        async def wait_email_exec(p: WaitForEmailParams):
            if self.task_id is None:
                return _fail("aucune tâche ouverte : impossible d'attendre un email")
            from mnemosyne.mailwatch import register_email_wait

            try:
                wait_id = register_email_wait(
                    self.config,
                    self._db,
                    self.mailbox,
                    agent="browser",
                    task_id=self.task_id,
                    params=p,
                    vault_get=self.vault_get,
                )
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001 - never break the session
                return _fail(f"attente email non enregistrée : {exc}")
            return _ok(
                f"attente email #{wait_id} enregistrée — arrête ton tour. "
                "La session sera remise dans la file automatiquement quand un "
                "email correspondant arrivera."
            )

        return Tool(
            name="wait_for_email",
            description=(
                "Park this task until a matching email arrives (a sent email's "
                "reply via send_id, or explicit sender/reply criteria). Ends "
                "your turn; the session is re-queued automatically on receipt."
            ),
            parameters=WaitForEmailParams,
            executor=wait_email_exec,
        )

    def request_email_approval_tool(self) -> Tool:
        """Finish tool submitting the exact draft to the operator for approval."""

        async def request_exec(p: RequestEmailApprovalParams):
            if self.task_id is None:
                return _fail(
                    "aucune tâche ouverte : impossible de demander l'approbation "
                    "d'un e-mail"
                )
            from mnemosyne.mailwatch import effective_email_account, watcher_ready
            from mnemosyne.operator.telegram import register_email_approval_ask

            if not watcher_ready(self.config, self.vault_get):
                account = (
                    effective_email_account(self.config)
                    or "(identity.agent_email non configurée)"
                )
                return _fail(
                    "veille e-mail non prête : l'approbation d'un e-mail exige "
                    "email.enabled, un hôte IMAP, les identifiants IMAP "
                    "(env/vault) et un utilisateur IMAP égal à "
                    f"identity.agent_email ({account}). Corrige la configuration "
                    "avant de demander l'approbation."
                )
            send = email_store.get_send(self._db, int(p.send_id))
            if send is None:
                return _fail(f"envoi e-mail #{p.send_id} introuvable")
            if int(send["task_id"]) != int(self.task_id):
                return _fail(
                    f"envoi e-mail #{p.send_id} n'appartient pas à la tâche "
                    f"#{self.task_id}"
                )
            expected_account = effective_email_account(self.config)
            actual_account = str(send.get("account") or "").strip().lower()
            if expected_account and actual_account != expected_account:
                return _fail(
                    f"compte de l'envoi e-mail #{p.send_id} ({actual_account or '(vide)'}) "
                    f"différent de identity.agent_email actuelle ({expected_account}) : "
                    "recrée ou modifie le brouillon avec le compte courant avant "
                    "de demander l'approbation."
                )
            if send["status"] != "draft":
                if send["status"] == "sending":
                    return _fail(
                        f"envoi e-mail #{p.send_id} déjà en cours d'envoi "
                        "(statut sending) : " + _sending_hint(int(send["id"]))
                    )
                return _fail(
                    f"envoi e-mail #{p.send_id} ne peut pas demander approbation "
                    f"au statut {send['status']} : seul un brouillon (statut "
                    "draft) peut être soumis."
                )
            try:
                registered = register_email_approval_ask(
                    self._db,
                    send_id=int(send["id"]),
                    task_id=int(self.task_id),
                    agent="browser",
                    question=_email_approval_question(send),
                    options=email_approval_options(),
                )
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001 - never break the session
                return _fail(f"approbation non enregistrée : {exc}")
            note = (
                f"approbation demandée pour l'envoi e-mail #{send['id']} "
                f"(question #{registered['ask_id']}) — session en pause. La tâche "
                "sera réveillée par la réponse de l'opérateur."
            )
            if registered.get("queued"):
                note += (
                    " Une autre question de cet agent est déjà ouverte : "
                    "celle-ci sera envoyée ensuite."
                )
            return _ok(note)

        return Tool(
            name="request_email_approval",
            description=(
                "Submit the exact email draft to the human operator for approval. "
                "The full To/Cc/Subject/Body is shown and the draft becomes "
                "pending_approval until `Valide — envoyer` or `Refuse`. Ends "
                "your turn and parks the task until the operator answers."
            ),
            parameters=RequestEmailApprovalParams,
            executor=request_exec,
        )

    async def __aenter__(self):
        return self._tools()

    async def __aexit__(self, *exc):
        return None

    def _helper_path(self, name: str) -> Path:
        safe = name.strip().replace("/", "_").replace("\\", "_")
        if not safe.endswith(".py"):
            safe += ".py"
        return self.helpers_dir / safe

    def _run_harness(self, code: str) -> str:
        exe = shutil.which("browser-harness")
        cmd = [exe] if exe else [sys.executable, "-m", "browser_harness.run"]
        ensure_dir(self.screenshot_state.parent)
        marker = self.screenshot_state.with_name(
            f"{self.screenshot_state.stem}-{os.getpid()}-"
            f"{os.urandom(4).hex()}{self.screenshot_state.suffix}"
        )
        self._active_screenshot_state = marker
        for stale in (self.screenshot_state, marker):
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        env = _harness_env()
        env["MNEMOSYNE_CLICK_STATE"] = str(self.click_state)
        env["MNEMOSYNE_SCREENSHOT_STATE"] = str(marker)
        try:
            res = subprocess.run(
                cmd, input=code, capture_output=True, text=True, timeout=300,
                cwd=str(self.helpers_dir), env=env,
            )
        except subprocess.TimeoutExpired:
            return "[timeout] browser-harness exceeded 300s"
        out = (res.stdout or "") + (("\n[stderr]\n" + res.stderr) if res.stderr.strip() else "")
        return out[-_MAX_OUTPUT:] or "(no output)"

    def _consume_screenshot(self) -> Path | None:
        """Read, validate and consume the path recorded by the guard marker.

        The marker is untrusted tool output: bounded read, strict UTF-8, one
        path per line, bounded existing PNG only (magic checked).
        """
        marker = self._active_screenshot_state or self.screenshot_state
        self._active_screenshot_state = None
        raw_bytes = b""
        try:
            with marker.open("rb") as fh:
                raw_bytes = fh.read(_MARKER_MAX_BYTES + 1)
        except OSError:
            raw_bytes = b""
        finally:
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
        if not raw_bytes or len(raw_bytes) > _MARKER_MAX_BYTES:
            return None
        try:
            raw = raw_bytes.decode("utf-8").strip()
        except UnicodeError:
            log.warning("screenshot marker rejected: invalid UTF-8")
            return None
        if not raw or "\n" in raw or "\r" in raw:
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = (self.helpers_dir / path).resolve()
        try:
            if not path.is_file():
                log.warning(
                    "screenshot marker points to missing file: %s", raw[:200]
                )
                return None
            size = path.stat().st_size
            if size <= 0 or size > _MAX_SCREENSHOT_BYTES:
                log.warning(
                    "screenshot marker rejected (size %s): %s", size, raw[:200]
                )
                return None
            with path.open("rb") as fh:
                magic = fh.read(8)
            if magic != b"\x89PNG\r\n\x1a\n":
                log.warning("screenshot marker rejected (not PNG): %s", raw[:200])
                return None
        except OSError as exc:
            log.warning(
                "screenshot marker unreadable (%s): %s", exc, raw[:200]
            )
            return None
        return path

    def _tools(self) -> list[Tool]:
        async def browser_exec(p: BrowserCodeParams):
            if _FORBIDDEN_CODE.search(p.code):
                return _fail(
                    "refusé — browser(code) pilote Chrome : jamais de git ni de commande "
                    "système hors browser-harness. Pour modifier le dépôt, écris au "
                    "codeur (send_message to='coder')."
                )
            text = await asyncio.to_thread(self._run_harness, _HARNESS_GUARD + p.code)
            shot = self._consume_screenshot()
            if shot is None and self.config.agents.force_vision:
                # vision on: every browser step arrives with a page capture.
                # The second run is passive (Page.captureScreenshot never
                # disturbs the page), and only fires when the step produced
                # no capture of its own. It goes through the same guard so
                # the marker is written the same way.
                await asyncio.to_thread(
                    self._run_harness,
                    _HARNESS_GUARD
                    + "capture_screenshot('shot.png', max_dim=1800)",
                )
                shot = self._consume_screenshot()
            if shot is None:
                return _ok(text)
            png = shot.read_bytes()
            shot.unlink(missing_ok=True)  # consumed: no re-attach on the next step
            log.info(
                "vision: capture %s (%.0f ko) attachée au résultat",
                shot.name,
                len(png) / 1024,
            )
            return ToolResult(
                content=[text or "(no output)", ImageContentBlock(data=png)],
                metadata=ToolUseCountMetadata(),
            )

        async def list_exec(_: EmptyParams):
            names = sorted(f.name for f in self.helpers_dir.glob("*.py"))
            return _ok("\n".join(names) or "(no helper yet)")

        async def read_exec(p: HelperNameParams):
            path = self._helper_path(p.name)
            if not path.is_file():
                return _fail(f"no helper {p.name}")
            text = path.read_text(encoding="utf-8")[:4000]
            return _ok(text)

        async def write_exec(p: WriteHelperParams):
            atomic_write_text(self._helper_path(p.name), p.code)
            return _ok(f"wrote helper {p.name}")

        async def publish_exec(p: PublishParams):
            if not self.token:
                return _fail("no GitHub token (vault github_token) — cannot publish helpers")
            # helpers are browser-owned: lint them here so a dirty helper never
            # lands on main (a lint error in harness/helpers used to block the
            # coder's repo-wide commit gate — see dev/tools.py lint_exec).
            lint = subprocess.run(
                [sys.executable, "-m", "ruff", "check", "harness/helpers"],
                cwd=str(self.worktree),
                capture_output=True,
                text=True,
                timeout=180,
            )
            if lint.returncode != 0:
                body = (lint.stdout + lint.stderr)[:2000]
                return _fail(f"helpers lint failed — fix before publishing:\n{body}")
            # unique suffix: a same-second retry used to collide with the
            # branch already checked out in the helpers worktree (task #55).
            branch = (
                f"agent/harness-helpers-{datetime.now():%Y%m%d-%H%M%S}-{os.urandom(2).hex()}"
            )
            try:
                self.git.start_branch(branch)
                files = self.git.changed_files()
                keep = [f for f in files if f.replace("\\", "/").startswith("harness/helpers/")]
                if not keep:
                    return _ok("no helper changes to publish")
                self.git.stage(keep)
                self.git.commit(p.summary)
                self.git.push(branch)
                url = self.git.open_pr(
                    title=f"harness helpers: {p.summary[:60]}",
                    body=p.summary,
                    head=branch,
                    base=self.config.dev.base_branch,
                    repo=self.config.dev.github_repo,
                )
            except GitError as exc:
                return _fail(str(exc))
            return _ok(f"helpers published: {url}")

        async def send_exec(p: SendMessageParams):
            if self.task_id is None:
                return _fail(
                    "aucune tâche ouverte : impossible d'écrire dans une boîte de messages"
                )
            try:
                mid = self.mailbox.post("browser", p.to, p.body, self.task_id)
            except ValueError as exc:
                return _fail(str(exc))
            return _ok(f"message #{mid} envoyé (tâche #{self.task_id})")

        async def remember_exec(p: RememberParams):
            if p.key in _RESERVED_VAULT_KEYS:
                return _fail(f"'{p.key}' is reserved; ask the operator instead")
            try:
                Vault(self.config.vault_file).set(p.key, p.value)
            except Exception as exc:  # noqa: BLE001
                return _fail(f"vault write failed: {exc}")
            return _ok(f"stored '{p.key}' in the vault")

        async def draft_email_exec(p: DraftEmailParams):
            if self.task_id is None:
                return _fail(
                    "aucune tâche ouverte : impossible de rédiger un e-mail"
                )
            from mnemosyne.mailwatch import effective_email_account

            account = effective_email_account(self.config)
            if not account:
                return _fail(
                    "identité e-mail de l'agent non configurée "
                    "(identity.agent_email) : impossible de créer un brouillon."
                )
            if p.send_id is not None:
                send = email_store.get_send(self._db, int(p.send_id))
                if send is None:
                    return _fail(f"envoi e-mail #{p.send_id} introuvable")
                if int(send["task_id"]) != int(self.task_id):
                    return _fail(
                        f"envoi e-mail #{p.send_id} n'appartient pas à la tâche "
                        f"#{self.task_id}"
                    )
                if send["status"] == "sending":
                    return _fail(
                        f"envoi e-mail #{p.send_id} en cours d'envoi "
                        "(statut sending) — non modifiable : "
                        + _sending_hint(int(send["id"]))
                    )
                if send["status"] not in (
                    "draft",
                    "pending_approval",
                    "rejected",
                ):
                    return _fail(
                        f"envoi e-mail #{p.send_id} non modifiable au statut "
                        f"{send['status']} : seuls draft, pending_approval et "
                        "rejected acceptent une modification."
                    )
                active = email_store.active_send(self._db, int(self.task_id))
                if active is not None and int(active["id"]) != int(p.send_id):
                    return _fail(_active_send_refusal(active))
                try:
                    updated = email_store.edit_draft(
                        self._db,
                        int(p.send_id),
                        to=p.to,
                        cc=p.cc,
                        subject=p.subject,
                        body=p.body,
                    )
                except ValueError as exc:
                    return _fail(str(exc))
                except Exception as exc:  # noqa: BLE001
                    return _fail(f"brouillon non modifié : {exc}")
                return _ok(
                    f"brouillon e-mail #{updated['id']} modifié (statut draft, "
                    f"hash {updated['message_hash']}) — toute approbation "
                    "précédente est invalidée. Redemande l'approbation avec "
                    f"request_email_approval(send_id={updated['id']}). "
                    "Aucun envoi effectué."
                )
            active = email_store.active_send(self._db, int(self.task_id))
            if active is not None:
                return _fail(_active_send_refusal(active))
            try:
                send = email_store.create_draft(
                    self._db,
                    task_id=int(self.task_id),
                    agent="browser",
                    account=account,
                    to=p.to,
                    cc=p.cc,
                    subject=p.subject,
                    body=p.body,
                )
            except ValueError as exc:
                return _fail(str(exc))
            except sqlite3.IntegrityError:
                active = email_store.active_send(self._db, int(self.task_id))
                if active is not None:
                    return _fail(_active_send_refusal(active))
                return _fail("un envoi e-mail actif existe déjà pour cette tâche.")
            except Exception as exc:  # noqa: BLE001
                return _fail(f"brouillon non enregistré : {exc}")
            return _ok(
                f"brouillon e-mail #{send['id']} créé (statut draft, hash "
                f"{send['message_hash']}) — aucun envoi effectué. Demande "
                "l'approbation avec "
                f"request_email_approval(send_id={send['id']})."
            )

        async def begin_email_send_exec(p: BeginEmailSendParams):
            if self.task_id is None:
                return _fail(
                    "aucune tâche ouverte : impossible de démarrer un envoi"
                )
            send = email_store.get_send(self._db, int(p.send_id))
            if send is None:
                return _fail(f"envoi e-mail #{p.send_id} introuvable")
            if int(send["task_id"]) != int(self.task_id):
                return _fail(
                    f"envoi e-mail #{p.send_id} n'appartient pas à la tâche "
                    f"#{self.task_id}"
                )
            if send["status"] == "sending":
                return _fail(
                    f"envoi e-mail #{p.send_id} déjà en cours d'envoi "
                    "(statut sending) : " + _sending_hint(int(send["id"]))
                )
            if send["status"] != "approved":
                if send["status"] == "pending_approval":
                    return _fail(
                        f"envoi e-mail #{p.send_id} en attente d'approbation "
                        "(statut pending_approval) : attends la réponse de "
                        "l'opérateur, ou modifie le brouillon avec "
                        f"draft_email(send_id={send['id']}) pour retirer la demande."
                    )
                if send["status"] == "rejected":
                    return _fail(
                        f"envoi e-mail #{p.send_id} refusé (statut rejected) : "
                        f"modifie-le avec draft_email(send_id={send['id']}) puis "
                        "redemande l'approbation avec "
                        f"request_email_approval(send_id={send['id']})."
                    )
                return _fail(
                    f"envoi e-mail #{p.send_id} non approuvé (statut "
                    f"{send['status']}) : demande d'abord l'approbation "
                    f"opérateur avec request_email_approval(send_id={send['id']})."
                )
            try:
                started = email_store.begin_send(self._db, int(p.send_id))
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001
                return _fail(f"envoi non démarré : {exc}")
            return _ok(
                f"envoi e-mail #{started['id']} marqué sending "
                f"(send_started_at={started['send_started_at']}) — envoie "
                "maintenant exactement ce message depuis Gmail via Chrome, puis "
                f"appelle record_email_sent(send_id={started['id']}) (ou "
                f"mark_email_send_failed(send_id={started['id']}, reason=...) "
                "en cas d'échec)."
            )

        async def record_email_sent_exec(p: RecordEmailSentParams):
            if self.task_id is None:
                return _fail("aucune tâche ouverte : impossible d'attester un envoi")
            send = email_store.get_send(self._db, int(p.send_id))
            if send is None:
                return _fail(f"envoi e-mail #{p.send_id} introuvable")
            if int(send["task_id"]) != int(self.task_id):
                return _fail(
                    f"envoi e-mail #{p.send_id} n'appartient pas à la tâche "
                    f"#{self.task_id}"
                )
            if send["status"] != "sending":
                return _fail(
                    f"envoi e-mail #{p.send_id} n'est pas en cours d'envoi "
                    f"(statut {send['status']}) : seul un envoi sending peut "
                    "être attesté par record_email_sent."
                )
            try:
                sent = email_store.record_sent(
                    self._db, int(p.send_id), message_id=p.message_id
                )
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001
                return _fail(f"envoi non attesté : {exc}")
            suffix = (
                f", message_id={sent['message_id']}"
                if sent.get("message_id")
                else ""
            )
            return _ok(
                f"envoi e-mail #{sent['id']} attesté sent{suffix} — tu peux "
                f"attendre la réponse avec wait_for_email(send_id={sent['id']})."
            )

        async def mark_email_send_failed_exec(p: MarkEmailSendFailedParams):
            if self.task_id is None:
                return _fail("aucune tâche ouverte : impossible de clore un envoi")
            send = email_store.get_send(self._db, int(p.send_id))
            if send is None:
                return _fail(f"envoi e-mail #{p.send_id} introuvable")
            if int(send["task_id"]) != int(self.task_id):
                return _fail(
                    f"envoi e-mail #{p.send_id} n'appartient pas à la tâche "
                    f"#{self.task_id}"
                )
            if send["status"] != "sending":
                return _fail(
                    f"envoi e-mail #{p.send_id} n'est pas en cours d'envoi "
                    f"(statut {send['status']}) : seul un envoi sending peut "
                    "être marqué en échec."
                )
            try:
                failed = email_store.mark_send_failed(
                    self._db, int(p.send_id), reason=p.reason
                )
            except ValueError as exc:
                return _fail(str(exc))
            except Exception as exc:  # noqa: BLE001
                return _fail(f"échec d'envoi non enregistré : {exc}")
            return _ok(
                f"envoi e-mail #{failed['id']} marqué {failed['status']} — tu "
                "peux créer un nouveau brouillon avec draft_email(...) et "
                "redemander l'approbation."
            )

        return [
            Tool(name="browser", description="Run Python against Chrome via browser-harness.",
                 parameters=BrowserCodeParams, executor=browser_exec),
            Tool(name="list_helpers", description="List your helper files.",
                 parameters=EmptyParams, executor=list_exec),
            Tool(name="read_helper", description="Read a helper file.",
                 parameters=HelperNameParams, executor=read_exec),
            Tool(name="write_helper", description="Write/replace a helper file.",
                 parameters=WriteHelperParams, executor=write_exec),
            Tool(name="publish_helpers", description="Commit+push helpers and open a PR.",
                 parameters=PublishParams, executor=publish_exec),
            Tool(name="remember", description="Store a secret in the encrypted vault.",
                 parameters=RememberParams, executor=remember_exec),
            Tool(name="send_message", description="Message the coder agent.",
                 parameters=SendMessageParams, executor=send_exec),
            Tool(
                name="draft_email",
                description=(
                    "Create or edit the task's single active outgoing email "
                    "draft with the agent identity as account. Never sends; "
                    "returns send_id and message_hash."
                ),
                parameters=DraftEmailParams,
                executor=draft_email_exec,
            ),
            Tool(
                name="begin_email_send",
                description=(
                    "Mark an operator-approved email as sending right before "
                    "clicking send in Gmail. Refuses without a matching "
                    "approval; never resends blindly after a crash."
                ),
                parameters=BeginEmailSendParams,
                executor=begin_email_send_exec,
            ),
            Tool(
                name="record_email_sent",
                description=(
                    "Attest that an email marked sending was actually sent "
                    "from Gmail (optional Message-ID), moving it to sent."
                ),
                parameters=RecordEmailSentParams,
                executor=record_email_sent_exec,
            ),
            Tool(
                name="mark_email_send_failed",
                description=(
                    "Mark an in-flight sending email as failed after checking "
                    "Gmail Sent; then a new draft and approval are allowed."
                ),
                parameters=MarkEmailSendFailedParams,
                executor=mark_email_send_failed_exec,
            ),
        ]

async def run_browser_agent(
    config: Config,
    task: str,
    *,
    mailbox: Mailbox,
    journal: Journal | None = None,
    vault_get=None,
    task_id: int | None = None,
    max_turns: int | None = None,
    model: str | None = None,
) -> AgentOutcome:
    from mnemosyne.agents.session_cache import cache_base_dir, persist_session

    cache_base_dir(config)  # sessions persistantes : le cache vit sur le volume data
    client = build_agent_client(
        config, session="browser-agent", vault_get=vault_get, model=model
    )
    token = (vault_get("github_token") if vault_get else None) or os.environ.get("GITHUB_TOKEN")
    provider = BrowserAgentToolProvider(
        config, mailbox, token=token, journal=journal, task_id=task_id, vault_get=vault_get
    )
    skills = _load_skills(provider.repo)
    source_finish = mission_finish_tools(config, mailbox.db, task_id)
    finish_tools = [
        SIMPLE_FINISH_TOOL,
        provider.ask_operator_tool(),
        provider.wait_for_email_tool(),
        provider.request_email_approval_tool(),
    ]
    if source_finish is not None:
        finish_tools.extend(
            tool for tool in source_finish if tool.name != "finish"
        )
    agent = Agent(
        client=client,
        name="browser_agent",
        system_prompt=load_prompt(
            provider.repo / "agents" / "browser.md",
            fallback=_FALLBACK,
            name=config.identity.agent_name,
            disclosure=disclosure(config.identity),
            skills=skills,
        ),
        tools=[watch_provider(provider, provider.progress, "navigateur")],
        finish_tool=finish_tools,
        max_turns=max_turns or config.agents.max_turns,
    )
    out_dir = config.root / config.agents.output_dir
    ensure_dir(out_dir)
    # persistent session: resume=True reopens the same history at every
    # activation of this task; clear_cache_on_success=False keeps it for the
    # next ping-pong hop (the supervisor deletes it when the task closes)
    try:
        async with agent.session(
            output_dir=str(out_dir),
            cache_on_interrupt=True,
            resume=True,
            clear_cache_on_success=False,
        ) as session:
            finish, history, _metadata = await session.run(task)
        persist_session(config, agent, "browser")  # le finish doit aussi laisser un cache
    finally:
        await client.close()
    usage = client.usage.summary()
    # one generation per turn: the usage counter is the reliable turn count
    turns = int(usage.get("calls") or 0) or len(history)
    log.info("browser agent usage: %s (tours=%d)", usage, turns)
    summary = finish_text(finish)
    if journal:
        journal.append(f"navigateur usage: {usage}", source="browser")
        if summary:
            journal.append(f"navigateur — {summary}", source="browser")
    return AgentOutcome(finish=summary, turns=turns, outcome={"usage": usage})
