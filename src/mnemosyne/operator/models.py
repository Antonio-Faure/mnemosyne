"""Shared parameter models for the operator question finish tools (all agents).

`AskOperatorParams` is shared by coder, browser and resolver. Calling the
`ask_operator` finish tool registers the question without waiting and ends the
activation: the task is parked until the operator answers, while the worker is
immediately free for another task.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

#: Imposed labels for the operator approval question of an outgoing email.
EMAIL_APPROVAL_APPROVE_LABEL = "Valide — envoyer"
EMAIL_APPROVAL_REJECT_LABEL = "Refuse"


def email_approval_options(
    options: list[dict] | None = None,
) -> list[dict[str, str]]:
    """Canonical approval options; caller descriptions may be kept, labels forced.

    The labels are the operator contract: only `Valide — envoyer` approves a
    draft, any other answer refuses it.  At most two options are kept in the
    canonical order.
    """
    descriptions = [""] * 2
    for index, option in enumerate(options or []):
        if index >= 2 or not isinstance(option, dict):
            continue
        description = str(option.get("description") or "").strip()
        if description:
            descriptions[index] = description
    result: list[dict[str, str]] = []
    for label, description in zip(
        (EMAIL_APPROVAL_APPROVE_LABEL, EMAIL_APPROVAL_REJECT_LABEL),
        descriptions,
        strict=True,
    ):
        item = {"label": label}
        if description:
            item["description"] = description
        result.append(item)
    return result


class OperatorOption(BaseModel):
    label: str = Field(description="Short button label (2-40 chars)")
    description: str = Field(
        default="", description="One-line detail shown in the question text"
    )


class AskOperatorParams(BaseModel):
    question: str = Field(
        description=(
            "The question for the human operator. Registering it ends this "
            "turn and parks the task until the operator answers."
        )
    )
    options: list[OperatorOption] = Field(
        min_length=2, max_length=6, description="2-6 answer choices"
    )
    image_url: str | None = Field(
        default=None,
        description=(
            "Optional public image URL shown with the question (candidate "
            "validation). Telegram sends it as a photo; the URL stays in the text."
        ),
    )


class WaitForEmailParams(BaseModel):
    """Criteria for parking the task until a matching email arrives.

    At least one of ``send_id``, ``from_address`` or ``in_reply_to`` is
    required (``subject_contains`` alone is too broad). With ``send_id`` the
    watcher derives the recipient, subject and Message-ID from the sent email;
    explicit criteria may still narrow the match.
    The watcher reads the configured IMAP mailbox, matches new messages
    against these criteria, and injects the email into the task mailbox.
    """

    send_id: int | None = Field(
        default=None,
        description=(
            "Id of the sent email (statut sent) this wait expects a reply to; "
            "the recipient, subject and Message-ID are derived from it."
        ),
    )
    from_address: str | None = Field(
        default=None,
        description=(
            "Expected sender: an exact address (person@example.org) or a "
            "domain suffix (@example.org). Substrings without '@' are refused."
        ),
    )
    subject_contains: str | None = Field(
        default=None, description="Optional substring that must appear in the subject"
    )
    in_reply_to: str | None = Field(
        default=None,
        description=(
            "Optional Message-ID of the email you sent (matched against "
            "In-Reply-To / References)"
        ),
    )
    timeout_s: int = Field(
        default=0,
        ge=0,
        le=30 * 86400,
        description="Wake the agent after this many seconds even without an email (0 = never)",
    )
    reason: str = Field(
        default="", description="Short human-readable reason, stored in the wait and events"
    )
