"""Self-extension agent: writes new providers/connectors and opens a PR.

Runs on the host (where the git checkout and token live), not in the browser
container. Requires the `agent` extra (`stirrup`, `openai`).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from stirrup import Agent
from stirrup.tools.finish import SIMPLE_FINISH_TOOL

from mnemosyne.agents.outcome import AgentOutcome
from mnemosyne.agents.progress import ProgressWatch, watch_provider
from mnemosyne.agents.session_cache import cache_base_dir, persist_session
from mnemosyne.agents.source_mission import mission_finish_tools
from mnemosyne.browser.stirrup_client import build_agent_client
from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.dev.tools import DevToolProvider
from mnemosyne.journal import Journal
from mnemosyne.logger import get_logger
from mnemosyne.notify import Notifier
from mnemosyne.util import ensure_dir, finish_text, load_prompt

log = get_logger("dev")

_FALLBACK = (
    "You are {name}, the coder agent of the Mnemosyne project. "
    "The task is in the user message. Read agents/coder.md for your full instructions."
)


def _ensure_clean(repo: Path, *, allow_dirty: bool = False) -> None:
    """Abort if the working tree has uncommitted tracked changes.

    The dev agent commits on a fresh branch; pre-existing modified tracked files
    (outside its allowlist) make the commit guard refuse, which the model may
    misreport as success. Better to fail fast and loud. The one legitimate
    exception is a worktree reused after a killed activation: those changes are
    the agent's own uncommitted work, so we continue on top of them.
    """
    res = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.stdout.strip():
        if allow_dirty:
            log.warning(
                "dev agent: modifications non commitées d'une activation tuée — "
                "on continue dessus :\n%s",
                res.stdout.strip()[:400],
            )
            return
        raise RuntimeError(
            "dev agent refused: the repo has uncommitted tracked changes — "
            "commit or stash them first (git status).\n" + res.stdout.strip()
        )


async def run_dev_agent(
    config: Config,
    task: str,
    *,
    vault_get=None,
    repo: str | Path | None = None,
    journal: Journal | None = None,
    mailbox=None,
    task_id: int | None = None,
    max_turns: int | None = None,
    allow_dirty: bool = False,
) -> AgentOutcome:
    repo_path = Path(repo or config.root).resolve()
    cache_base_dir(config)  # sessions persistantes sur le volume data
    _ensure_clean(repo_path, allow_dirty=allow_dirty)
    token = (vault_get("github_token") if vault_get else None) or os.environ.get("GITHUB_TOKEN")
    client = build_agent_client(
        config, session="dev", vault_get=vault_get, model=config.dev.model
    )
    notifier = Notifier(config.notify.telegram)
    provider = DevToolProvider(
        repo_path, config.dev, token, notifier=notifier, journal=journal,
        mailbox=mailbox, task_id=task_id, app_config=config, vault_get=vault_get,
    )
    # Stuck detection, not a deadline: a long refactor that keeps progressing runs
    # to the end; only a freeze or a repeated-call loop is asked to report.
    watch_db = Database(config.db_file())
    try:
        progress = ProgressWatch(
            agent="coder",
            db=watch_db,
            stall_after_s=config.agents.stall_after_s,
            stall_repeat=config.agents.stall_repeat,
        )
        watched = watch_provider(provider, progress, "codeur")
        source_finish = mission_finish_tools(config, watch_db, task_id)
        finish_tools = [SIMPLE_FINISH_TOOL, provider.ask_operator_tool()]
        if source_finish is not None:
            finish_tools.extend(
                tool for tool in source_finish if tool.name != "finish"
            )
        agent = Agent(
            client=client,
            name="mnemosyne_dev",
            system_prompt=load_prompt(
                repo_path / "agents" / "coder.md",
                fallback=_FALLBACK,
                name=config.identity.agent_name,
            ),
            tools=[watched],
            finish_tool=finish_tools,
            max_turns=max_turns or config.dev.max_turns,
        )
        out_dir = config.root / config.agents.output_dir
        ensure_dir(out_dir)
        # persistent session (same semantics as the browser agent)
        async with agent.session(
            output_dir=str(out_dir),
            cache_on_interrupt=True,
            resume=True,
            clear_cache_on_success=False,
        ) as session:
            finish, history, _metadata = await session.run(task)
        persist_session(config, agent, "codeur")  # le finish laisse un cache aussi
    finally:
        watch_db.close()
        await client.close()
    usage = client.usage.summary()
    turns = int(usage.get("calls") or 0) or len(history)
    log.info("dev agent usage (cache-aware): %s (tours=%d)", usage, turns)
    if journal:
        journal.append(f"dev agent usage: {usage}", source="dev")
    return AgentOutcome(
        finish=finish_text(finish), branch=provider.branch, turns=turns
    )
