"""Per-task temporary mailbox (agents).

A task owns its mailbox: agents exchange messages ONLY inside the task they
are working on. Messages and proof are retained with the task until explicit
cleanup/retention (closing a task does not delete them). No global inbox
anymore — a message without a task does not exist.
"""

from __future__ import annotations

from mnemosyne.db import Database
from mnemosyne.logger import get_logger

log = get_logger("mailbox")

AGENTS = ("coder", "browser")
#: the resolver is a third agent (one session per sentence) but it is driven by
#: its own loop, not by the agency job.
RESOLVER = "resolver"
#: every agent that can receive a mailbox message and be activated.
WORKERS = (*AGENTS, RESOLVER)
#: the operator is the third correspondent: agents ASK, the operator ANSWERS.
#: A question lives in the task's mailbox (never in the queue): it is an
#: exchange inside a running task, not a new mission.
OPERATOR = "operator"
#: an IMAP watcher delivers a matching email as a normal mailbox message.
EMAIL = "email"
#: internal notices (e.g. an email wait timed out).
SYSTEM = "system"
CORRESPONDENTS = (*WORKERS, OPERATOR, EMAIL, SYSTEM)


class Mailbox:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def other(agent: str) -> str:
        return "browser" if agent == "coder" else "coder"

    def post(self, sender: str, recipient: str, body: str, task_id: int) -> int:
        """Post a message inside one task's mailbox (agents + operator)."""
        if sender not in CORRESPONDENTS or recipient not in CORRESPONDENTS:
            raise ValueError(f"unknown mailbox correspondent (use {CORRESPONDENTS})")
        if sender == recipient:
            raise ValueError("cannot message yourself")
        message_id = self.db.post_message(sender, recipient, body.strip(), task_id)
        from mnemosyne.observatory import events

        events.record(
            "mailbox.message",
            {
                "from": sender,
                "to": recipient,
                "message_id": message_id,
                "preview": events.preview(body.strip(), 400),
                "body": body.strip()[:2000],
            },
            actor=sender,
        )
        log.info(
            "mail #%s (tâche #%s) %s → %s: %s",
            message_id, task_id, sender, recipient, body.strip()[:160],
        )
        return message_id

    def pending_for(self, task_id: int, recipient: str) -> list[dict]:
        return self.db.pending_task_messages(task_id, recipient)

    def recipients(self, task_id: int) -> list[str]:
        return self.db.pending_task_recipients(task_id)

    def pending_count(self, task_id: int) -> int:
        return self.db.task_message_count(task_id)

    def mark(self, message_id: int, status: str = "handled", note: str | None = None) -> None:
        self.db.mark_message(message_id, status=status, note=note)

    def history(self, limit: int = 50) -> list[dict]:
        return self.db.list_messages(limit=limit)
