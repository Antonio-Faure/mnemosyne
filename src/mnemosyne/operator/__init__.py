"""Operator channel: the third correspondent of a task's mailbox.

Agents ASK (`ask_operator`), the operator ANSWERS — over Telegram (inline
keyboard buttons, one bot per agent) or via `mnemosyne answer` on the CLI.
A question never creates a task: the non-blocking finish tool registers the
question and parks the task; the operator's answer wakes it on a later tick and
is kept in the task mailbox for audit.
"""
