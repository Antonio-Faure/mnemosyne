"""Prompts and docs must state the durable browser/e-mail contract.

These are contract tests: the browser prompt, the e-mail skill and the operator
documentation must describe the actual tool flow (exact draft approval, finished
tools, single identity, IMAP watcher, supervised Chrome) and must not keep the
old contradictory instructions.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

EMAIL_TOOLS = (
    "draft_email",
    "request_email_approval",
    "begin_email_send",
    "record_email_sent",
    "mark_email_send_failed",
    "wait_for_email",
)

PROMPT_FILES = ("agents/browser.md", "harness/skills/email-writing.md")
POLICY_FILES = (
    "AGENTS.md",
    "agents/browser.md",
    "harness/skills/email-writing.md",
    "docs/OPERATEUR-TELEGRAM.md",
    "docs/OUTREACH.md",
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_browser_prompt_and_email_skill_document_the_durable_email_flow():
    for rel in PROMPT_FILES:
        text = _read(rel)
        for tool in EMAIL_TOOLS:
            assert tool in text, f"{rel} does not document {tool}"
        for phrase in (
            "identity.agent_email",
            "Valide — envoyer",
            "Refuse",
            "brouillon exact",
            "outil de fin",
            "Envoyés",
        ):
            assert phrase in text, f"{rel} is missing {phrase!r}"
        lowered = text.lower()
        assert "renvoi aveugle" in lowered, f"{rel} must forbid blind resend"
        assert "préflight" in lowered or "preflight" in lowered, (
            f"{rel} must require the Gmail/identity preflight"
        )
        # the old manual ask_operator approval flow must be gone
        normalized = " ".join(text.split()).lower()
        assert "tu appelles `ask_operator` avec : **destinataire" not in normalized
        assert "via `ask_operator`" not in normalized


def test_email_docs_state_the_exact_approval_policy_without_contradiction():
    for rel in POLICY_FILES:
        text = _read(rel)
        lowered = text.lower()
        assert "jamais pour envoyer un e-mail conforme" not in lowered
        assert "jamais pour :** envoyer un e-mail conforme" not in lowered
        assert "transactionnel" in lowered, (
            f"{rel} must document the site transactional-email exception"
        )
    operateur = _read("docs/OPERATEUR-TELEGRAM.md")
    assert "request_email_approval" in operateur
    assert "brouillon exact" in operateur
    assert "Valide — envoyer" in operateur


def test_email_wait_doc_matches_durable_contract():
    text = _read("docs/EMAIL-WAIT.md")
    for term in (
        "send_id",
        "request_email_approval",
        "draft_email",
        "begin_email_send",
        "record_email_sent",
        "identity.agent_email",
        "scan_since",
        "last_checked_uid",
        "UIDVALIDITY",
        "timeout_s",
        "queue cancel-wait",
        "outil de fin",
        "0 = jamais",
        "UID",
    ):
        assert term in text, f"docs/EMAIL-WAIT.md is missing {term!r}"
    assert "newest 500 UIDs since the oldest pending wait" not in text
    assert "an address without `@` is a substring" not in text


def test_operator_runbook_and_credentials_document_identity_watcher_and_chrome():
    credentials = _read("docs/CREDENTIALS.md")
    for term in (
        "identity.agent_email",
        "MNEMOSYNE_EMAIL_USER",
        "MNEMOSYNE_EMAIL_PASSWORD",
        "app password",
        "watcher_ready",
        "request_email_approval",
        "wait_for_email",
    ):
        assert term in credentials, f"docs/CREDENTIALS.md is missing {term!r}"
    assert "request_human" not in credentials

    runbook = _read("docs/RUNBOOK.md")
    for term in (
        "chrome-supervisor.sh",
        "identity.agent_email",
        "MNEMOSYNE_EMAIL_USER",
        "MNEMOSYNE_EMAIL_PASSWORD",
        "préflight",
        "request_email_approval",
        "wait_for_email",
        "queue cancel-wait",
        "long poll",
    ):
        assert term.lower() in runbook.lower(), f"docs/RUNBOOK.md is missing {term!r}"
    assert "Le heartbeat lit tes messages à chaque" not in runbook
    assert "Le tool **attend la réponse** dans le même tour" not in runbook

    outreach = _read("docs/OUTREACH.md")
    for term in (
        "draft_email",
        "request_email_approval",
        "begin_email_send",
        "record_email_sent",
        "wait_for_email",
        "identity.agent_email",
        "préflight",
        "Envoyés",
        "renvoi aveugle",
    ):
        assert term.lower() in outreach.lower(), (
            f"docs/OUTREACH.md is missing {term!r}"
        )


def test_stale_contradictory_statements_removed():
    stale = (
        "wait_for_email` est inutilisable",
        "pas d'imap",
        "ask_operator` est **synchrone**",
        "attend la réponse dans le même tour",
        "Le tool **attend la réponse** dans le même tour",
        "l'opérateur answers inside the synchronous tool call",
        "bloque le worker",
        "worker est bloqué",
        "bloque #505",
        "src/mnemosyne/browser/cookies.py",
        "from mnemosyne.browser.cookies import",
    )
    files = [
        ROOT / "AGENTS.md",
        *sorted((ROOT / "agents").glob("*.md")),
        *sorted((ROOT / "docs").glob("*.md")),
        *sorted((ROOT / "harness").rglob("*.md")),
    ]
    hits: list[str] = []
    def normalized(value: str) -> str:
        return " ".join(value.split()).lower()

    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if "/superpowers/" in rel or rel.startswith("docs/superpowers/"):
            continue
        lowered = normalized(path.read_text(encoding="utf-8"))
        for phrase in stale:
            if normalized(phrase) in lowered:
                hits.append(f"{rel}: {phrase}")
    assert hits == [], "Contradictions ou chemins obsolètes restants :\n" + "\n".join(hits)


def test_old_browser_cookies_import_and_fresh_screenshot_are_gone():
    for path in sorted((ROOT / "src").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "from mnemosyne.browser.cookies import" not in text
        assert "from mnemosyne.browser import cookies" not in text
        assert "def _fresh_screenshot" not in text
    agent_source = _read("src/mnemosyne/agents/browser_agent.py")
    assert "def _fresh_screenshot" not in agent_source
    assert "_fresh_screenshot" not in agent_source


def test_wait_for_email_and_request_email_approval_are_finish_tools(config):
    pytest.importorskip("stirrup")
    from mnemosyne.agents.browser_agent import BrowserAgentToolProvider
    from mnemosyne.agents.mailbox import Mailbox
    from mnemosyne.db import Database

    db = Database(config.db_file())
    try:
        provider = BrowserAgentToolProvider(config, Mailbox(db))
        names = {tool.name for tool in provider._tools()}
        assert "wait_for_email" not in names
        assert "request_email_approval" not in names
        assert {
            "draft_email",
            "begin_email_send",
            "record_email_sent",
            "mark_email_send_failed",
        } <= names
        assert provider.wait_for_email_tool().name == "wait_for_email"
        assert provider.request_email_approval_tool().name == "request_email_approval"
    finally:
        db.close()
    browser = _read("agents/browser.md")
    pattern = re.compile(
        r"(wait_for_email|request_email_approval)[^\n]{0,80}outil[^\n]{0,20}fin",
        re.I,
    )
    assert pattern.search(browser), "browser.md must present both as finish tools"
