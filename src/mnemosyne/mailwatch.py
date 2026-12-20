"""IMAP email wait: park a task until a matching message arrives.

The browser agent cannot poll a mailbox forever without burning tokens. It
calls `wait_for_email` (a finish tool) with criteria (expected sender and/or
the Message-ID of the email it sent, or a ``send_id``); the wait is stored, a
marker message is posted in the task mailbox (so the task is not closed), and
`next_task()` parks the task. The heartbeat's `email_watch` job polls the
configured IMAP mailbox; on a match it posts the email into the task mailbox
(sender ``email``), marks the marker handled, and the task is picked up again
by the next agency tick.

Each wait has its own scan floor (``scan_since``) and ``last_checked_uid``;
delivery is idempotent per ``(wait_id, UIDVALIDITY, UID)`` (plus Message-ID).
Timeouts are processed on every tick even when IMAP is unavailable or the
feature was disabled after the wait was registered.
"""

from __future__ import annotations

import asyncio
import email
import html
import imaplib
import json
import os
import re
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.message import Message
from email.policy import default
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from mnemosyne import email_store
from mnemosyne.agents.mailbox import EMAIL, SYSTEM, Mailbox
from mnemosyne.config import Config
from mnemosyne.db import Database
from mnemosyne.logger import get_logger
from mnemosyne.observatory import events, task_session_id

log = get_logger("mailwatch")

#: Do not scan an unbounded inbox on every poll.
_MAX_UIDS_PER_POLL = 500

#: How much clock skew we tolerate between the wait creation and the email Date.
_DATE_SKEW = timedelta(hours=1)

#: Local parts used by bounce/DSN senders.
_SYSTEM_LOCAL_PARTS = frozenset({"mailer-daemon", "postmaster", "mail-daemon"})

_REPLY_PREFIX_RE = re.compile(
    r"^\s*(?:re|ré|rép|ref|aw|sv|antw|fw|fwd|tr)\s*:\s*", re.IGNORECASE
)


def _env_or_vault(config: Config, env_name: str, vault_get) -> str | None:
    value = os.environ.get(env_name)
    if not value and vault_get is not None:
        value = vault_get(env_name.lower())
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def effective_email_account(config: Config) -> str:
    """The single canonical mailbox identity: ``identity.agent_email``."""
    return (config.identity.agent_email or "").strip().lower()


def resolve_credentials(config: Config, vault_get) -> tuple[str, str] | None:
    """(username, password) from env first, then the vault (lowercased env name)."""
    cfg = config.email
    username = _env_or_vault(config, cfg.username_env, vault_get)
    password = _env_or_vault(config, cfg.password_env, vault_get)
    if not username or not password:
        return None
    return username, password


def watcher_ready(config: Config, vault_get) -> bool:
    """True when enabled, configured, credentialed and bound to the identity."""
    cfg = config.email
    if not cfg.enabled or not cfg.imap_host.strip():
        return False
    account = effective_email_account(config)
    if not account:
        return False
    credentials = resolve_credentials(config, vault_get)
    if credentials is None:
        return False
    username, _password = credentials
    return username.strip().lower() == account


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _header(msg: Message, name: str) -> str:
    raw = msg.get(name)
    if raw is None:
        return ""
    try:
        return str(make_header(decode_header(str(raw)))).strip()
    except (LookupError, UnicodeError):
        return str(raw).strip()


def _from_addresses(msg: Message) -> list[str]:
    return [
        addr.strip().lower()
        for _name, addr in getaddresses([_header(msg, "From")])
        if addr and addr.strip()
    ]


def _normalize_message_id(value: str | None) -> str:
    return (value or "").strip().strip("<>").strip().lower()


def _message_date(msg: Message) -> datetime | None:
    raw = msg.get("Date")
    if raw is None:
        return None
    try:
        parsed = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _referenced_ids(msg: Message) -> set[str]:
    raw = f"{_header(msg, 'In-Reply-To')} {_header(msg, 'References')}"
    ids: set[str] = set()
    for token in re.findall(r"<([^<>]+)>", raw):
        norm = _normalize_message_id(token)
        if norm:
            ids.add(norm)
    for token in raw.split():
        norm = _normalize_message_id(token)
        if norm:
            ids.add(norm)
    return ids


def _normalize_from_criterion(value: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if text.startswith("@"):
        domain = text[1:]
        if (
            not domain
            or "@" in domain
            or any(ch.isspace() or ch in ",;<>()" for ch in domain)
        ):
            raise ValueError(
                f"from_address invalide : {value!r} (adresse exacte ou @domaine)"
            )
        return f"@{domain}"
    local, sep, domain = text.partition("@")
    if (
        not sep
        or not local
        or not domain
        or "@" in domain
        or any(ch.isspace() or ch in "<>,;\"()" for ch in text)
    ):
        raise ValueError(
            f"from_address invalide : {value!r} (adresse exacte ou @domaine)"
        )
    return text


def _valid_from_criterion(text: str) -> bool:
    if not text:
        return False
    if text.startswith("@"):
        domain = text[1:]
        return bool(domain) and "@" not in domain and not any(
            ch.isspace() or ch in ",;<>()" for ch in domain
        )
    local, sep, domain = text.partition("@")
    return (
        bool(sep)
        and bool(local)
        and bool(domain)
        and "@" not in domain
        and not any(ch.isspace() or ch in "<>,;\"()" for ch in text)
    )


def _wait_floor(wait: dict) -> datetime:
    scan_since = _parse_iso(wait.get("scan_since"))
    if scan_since is not None:
        return scan_since
    created = _parse_iso(wait.get("created_at")) or datetime.now(UTC)
    return created - _DATE_SKEW


def _send_recipients(send: dict) -> list[str]:
    raw = send.get("to_addresses")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(item).strip().lower() for item in raw if str(item).strip()]


def _subject_core(value: str) -> str:
    text = " ".join(str(value or "").split())
    previous = None
    while text and text != previous:
        previous = text
        text = _REPLY_PREFIX_RE.sub("", text, count=1).strip()
    return text.casefold()


def _matches_from(criterion: str, addresses: list[str]) -> bool:
    if criterion.startswith("@"):
        return any(addr.endswith(criterion) for addr in addresses)
    return criterion in addresses


def matches(
    wait: dict, msg: Message, config: Config, send: dict | None = None
) -> bool:
    """Pure predicate used by the watcher and by the offline tests."""
    from_address = (wait.get("from_address") or "").strip().lower()
    subject_needle = (wait.get("subject_contains") or "").strip().lower()
    in_reply_to = _normalize_message_id(wait.get("in_reply_to"))
    send_id = wait.get("send_id")

    addresses = _from_addresses(msg)
    own = effective_email_account(config)
    if own and own in addresses:
        return False

    # Never wake on vacation/automatic replies.
    auto = _header(msg, "Auto-Submitted").strip().lower()
    if auto and auto != "no":
        return False
    if _header(msg, "X-Autoreply") or _header(msg, "X-Autorespond"):
        return False
    if _header(msg, "Precedence").strip().lower() in {"auto_reply", "auto-reply"}:
        return False

    # Legacy waits with a bare substring criterion must not match anymore.
    if from_address and not _valid_from_criterion(from_address):
        return False

    sent_date = _message_date(msg)

    if send_id is not None:
        if send is None:
            return False
        if not isinstance(send, dict):
            send = dict(send)
        recipients = _send_recipients(send)
        if not recipients:
            return False
        if not any(addr in recipients for addr in addresses):
            return False
        if from_address and not _matches_from(from_address, addresses):
            return False
        send_message_id = _normalize_message_id(send.get("message_id"))
        sent_at = _parse_iso(send.get("sent_at"))
        if send_message_id:
            if send_message_id not in _referenced_ids(msg):
                return False
        else:
            sent_subject = _subject_core(str(send.get("subject") or ""))
            if not sent_subject or _subject_core(_header(msg, "Subject")) != sent_subject:
                return False
        if subject_needle and subject_needle not in _header(msg, "Subject").lower():
            return False
        if in_reply_to and in_reply_to not in _referenced_ids(msg):
            return False
        floor = sent_at - _DATE_SKEW if sent_at is not None else _wait_floor(wait)
        if sent_date is not None and sent_date < floor:
            return False
        return True

    if not from_address and not in_reply_to:
        return False
    if from_address and not _matches_from(from_address, addresses):
        return False
    if subject_needle and subject_needle not in _header(msg, "Subject").lower():
        return False
    if in_reply_to and in_reply_to not in _referenced_ids(msg):
        return False
    floor = _wait_floor(wait)
    if sent_date is not None and sent_date < floor:
        return False
    return True


def _is_system_sender(addresses: list[str]) -> bool:
    for addr in addresses:
        local = addr.split("@", 1)[0].split("+", 1)[0]
        if local in _SYSTEM_LOCAL_PARTS:
            return True
    return False


def _header_only_dsn(msg: Message) -> bool:
    try:
        ctype = msg.get_content_type()
    except (AttributeError, TypeError):
        return False
    if ctype == "multipart/report":
        report = str(msg.get_param("report-type") or "").strip().lower()
        return not report or report == "delivery-status"
    return ctype == "message/delivery-status"


def _is_dsn(msg: Message) -> bool:
    if _header_only_dsn(msg):
        return True
    try:
        for part in msg.walk():
            if part.get_content_type() == "message/delivery-status":
                return True
    except (AttributeError, TypeError):
        return False
    return False


def _raw_lower(msg: Message, limit: int = 200_000) -> str:
    try:
        raw = msg.as_bytes(policy=default)
    except Exception:  # noqa: BLE001 - malformed messages must not break polling
        raw = str(msg).encode("utf-8", "replace")
    return raw[:limit].decode("utf-8", "replace").lower()


_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)


def _ids_from_field(value: str) -> set[str]:
    text = str(value or "").strip()
    ids = {
        _normalize_message_id(token)
        for token in re.findall(r"<([^<>]+)>", text)
        if _normalize_message_id(token)
    }
    if ids:
        return ids
    if text:
        token = text.split()[0].strip(",;")
        norm = _normalize_message_id(token)
        if norm:
            ids.add(norm)
    return ids


def _emails_from_text(value: str) -> set[str]:
    return {match.group(0).strip().lower() for match in _EMAIL_RE.finditer(str(value or ""))}


def _part_text(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True)
    except (LookupError, UnicodeError, ValueError):
        payload = None
    if isinstance(payload, bytes):
        return payload.decode(part.get_content_charset() or "utf-8", "replace")
    raw_payload = part.get_payload()
    if isinstance(raw_payload, str):
        return raw_payload
    if isinstance(raw_payload, list):
        chunks: list[str] = []
        for item in raw_payload:
            if hasattr(item, "as_string"):
                chunks.append(str(item.as_string()))
            elif hasattr(item, "items"):
                chunks.append(str(item))
            elif isinstance(item, bytes):
                chunks.append(item.decode("utf-8", "replace"))
            else:
                chunks.append(str(item))
        return "\n".join(chunks)
    return ""


def _dsn_evidence(msg: Message) -> tuple[set[str], set[str]]:
    """Original Message-IDs and failed recipients carried by a DSN.

    Only structured DSN fields (``Original-Message-ID``, ``Original-Recipient``,
    ``Final-Recipient``) and attached original headers count; quoted body text
    is deliberately ignored.
    """
    ids: set[str] = set()
    recipients: set[str] = set()

    header_mid = _header(msg, "Original-Message-ID")
    if header_mid:
        ids |= _ids_from_field(header_mid)
    failed_header = _header(msg, "X-Failed-Recipients")
    if failed_header:
        recipients |= _emails_from_text(failed_header)

    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype in ("message/rfc822", "text/rfc822-headers"):
            payload = part.get_payload()
            attached: list[Message] = []
            if isinstance(payload, list):
                attached.extend(item for item in payload if hasattr(item, "items"))
            if not attached:
                raw = part.get_payload(decode=True)
                if isinstance(raw, bytes):
                    attached.append(email.message_from_bytes(raw, policy=default))
            for original in attached:
                mid = _normalize_message_id(_header(original, "Message-ID"))
                if mid:
                    ids.add(mid)
                for field_name in ("To", "Cc"):
                    for _name, addr in getaddresses(
                        [_header(original, field_name)]
                    ):
                        if addr and addr.strip():
                            recipients.add(addr.strip().lower())
            continue
        if part.is_multipart():
            continue
        if ctype not in (
            "text/plain",
            "text/html",
            "message/delivery-status",
        ):
            continue
        text = _part_text(part)
        for match in re.finditer(
            r"(?im)^\s*(original-message-id|final-recipient|"
            r"original-recipient)\s*:\s*(.+)$",
            text,
        ):
            field_name = match.group(1).strip().lower()
            value = match.group(2).strip()
            if field_name == "original-message-id":
                ids |= _ids_from_field(value)
            else:
                recipients |= _emails_from_text(value)
    return ids, recipients


def _link_matches_send(msg: Message, send: dict) -> bool:
    dsn_ids, dsn_recipients = _dsn_evidence(msg)
    send_message_id = _normalize_message_id(send.get("message_id"))
    if send_message_id and dsn_ids:
        return send_message_id in dsn_ids
    recipients = {addr.lower() for addr in _send_recipients(send)}
    if recipients and dsn_recipients:
        return bool(recipients & dsn_recipients)
    return False


def _is_linked_bounce(msg: Message, send: dict | None) -> bool:
    if send is None:
        return False
    if not isinstance(send, dict):
        send = dict(send)
    if not _is_system_sender(_from_addresses(msg)):
        return False
    if _is_dsn(msg):
        return _link_matches_send(msg, send)
    send_message_id = _normalize_message_id(send.get("message_id"))
    if not send_message_id:
        return False
    return send_message_id in _referenced_ids(msg)


def body_text(msg: Message, limit: int) -> str:
    """Plain-text body (HTML converted), bounded to ``limit`` characters."""
    part = None
    try:
        part = msg.get_body(preferencelist=("plain",))
        if part is None:
            part = msg.get_body(preferencelist=("html",))
    except (AttributeError, ValueError):
        part = None

    if part is not None:
        try:
            content = part.get_content()
        except (LookupError, UnicodeError, ValueError):
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(part.get_content_charset() or "utf-8", "replace")
        if isinstance(content, bytes):
            content = content.decode(part.get_content_charset() or "utf-8", "replace")
        if part.get_content_subtype() == "html":
            content = re.sub(r"<[^>]+>", " ", content)
            content = html.unescape(content)
    else:
        # Fallback for malformed multipart messages.
        chunks: list[str] = []
        for sub in msg.walk():
            if sub.get_content_maintype() != "text":
                continue
            try:
                chunk = sub.get_content()
            except (LookupError, UnicodeError, ValueError):
                continue
            if isinstance(chunk, bytes):
                chunk = chunk.decode(sub.get_content_charset() or "utf-8", "replace")
            chunks.append(chunk)
        content = "\n".join(chunks)

    content = re.sub(r"[ \t]+\n", "\n", content)
    content = re.sub(r"\n{3,}", "\n\n", content)
    return content.strip()[:limit]


def _uid_text(uid: bytes | str | int) -> str:
    if isinstance(uid, (bytes, bytearray)):
        return uid.decode("ascii", "replace")
    return str(uid)


def _fetch_headers(conn: imaplib.IMAP4, uid: bytes | str) -> Message | None:
    try:
        status, data = conn.uid("fetch", _uid_text(uid), "(RFC822.HEADER)")
    except imaplib.IMAP4.error:
        return None
    if status != "OK":
        return None
    raw = b"".join(part[1] for part in data if isinstance(part, tuple))
    if not raw:
        return None
    return email.message_from_bytes(raw, policy=default)


def _fetch_full(conn: imaplib.IMAP4, uid: bytes | str) -> Message | None:
    try:
        status, data = conn.uid("fetch", _uid_text(uid), "(RFC822)")
    except imaplib.IMAP4.error:
        return None
    if status != "OK":
        return None
    raw = b"".join(part[1] for part in data if isinstance(part, tuple))
    if not raw:
        return None
    return email.message_from_bytes(raw, policy=default)


def _uidvalidity(conn: imaplib.IMAP4, folder: str) -> str:
    value: str | None = None
    try:
        typ, data = conn.response("UIDVALIDITY")
    except (AttributeError, imaplib.IMAP4.error, TypeError):
        typ, data = None, None
    if isinstance(typ, bytes):
        typ = typ.decode("ascii", "replace")
    if typ and str(typ).upper() == "UIDVALIDITY" and data:
        first = data[0]
        if isinstance(first, bytes):
            first = first.decode("ascii", "replace")
        match = re.search(r"\d+", str(first or ""))
        if match:
            value = match.group(0)
    if not value:
        try:
            status, data = conn.status(folder, "(UIDVALIDITY)")
        except (AttributeError, imaplib.IMAP4.error, TypeError):
            status, data = "NO", None
        if status == "OK" and data:
            blob = b" ".join(
                part if isinstance(part, bytes) else str(part).encode()
                for part in data
                if part
            ).decode("ascii", "replace")
            match = re.search(r"UIDVALIDITY\s+(\d+)", blob)
            if match:
                value = match.group(1)
    return value or "0"


def deliver_match(
    config: Config,
    db: Database,
    wait: dict,
    uid: bytes | str,
    msg: Message,
    *,
    uidvalidity: str | None = None,
) -> bool:
    """Atomically deliver one matched message for ``wait`` (idempotent)."""
    validity = str(uidvalidity) if uidvalidity is not None else "0"
    sender = _header(msg, "From")
    subject = _header(msg, "Subject")
    message_id = _header(msg, "Message-ID")
    body = (
        "[EMAIL RECEIVED]\n"
        f"From: {sender}\n"
        f"To: {_header(msg, 'To')}\n"
        f"Subject: {subject}\n"
        f"Date: {_header(msg, 'Date')}\n"
        f"Message-ID: {message_id}\n\n"
        f"{body_text(msg, config.email.max_body_chars)}"
    )
    delivered = db.deliver_email_wait(
        int(wait["id"]),
        uidvalidity=validity,
        uid=_uid_text(uid),
        from_address=sender,
        subject=subject,
        message_id=message_id or None,
        body=body,
        note="email reçu",
    )
    if delivered:
        db.add_event(
            task_session_id(int(wait["task_id"])),
            "email.received",
            actor=EMAIL,
            payload={
                "wait_id": wait["id"],
                "send_id": wait.get("send_id"),
                "from": events.preview(sender, 320),
                "subject": events.preview(subject, 200),
                "message_id": events.preview(message_id, 320),
                "uid": _uid_text(uid),
                "uidvalidity": validity,
            },
        )
    return delivered


def _deliver(
    config: Config,
    db: Database,
    wait: dict,
    uid: bytes | str,
    msg: Message,
    *,
    uidvalidity: str | None = None,
) -> bool:
    return deliver_match(
        config, db, wait, uid, msg, uidvalidity=uidvalidity
    )


def timeout_wait(db: Database, wait: dict) -> bool:
    """Atomically time out one pending wait and wake the agent."""
    timeout_s = int(wait.get("timeout_s") or 0)
    timed_out = db.timeout_email_wait(
        int(wait["id"]), note=f"aucun email après {timeout_s} s"
    )
    if timed_out:
        db.add_event(
            task_session_id(int(wait["task_id"])),
            "email.timeout",
            actor=SYSTEM,
            payload={"wait_id": wait["id"], "timeout_s": timeout_s},
        )
    return timed_out


def _timeout(db: Database, wait: dict) -> bool:
    return timeout_wait(db, wait)


def deliver_bounce(
    db: Database,
    wait: dict,
    send: dict,
    info: Any,
    *,
    uidvalidity: str | None = None,
    uid: str | None = None,
    message_id: str | None = None,
) -> bool:
    """Atomically record a linked bounce: send bounced, wait failed, notice."""
    delivered = db.deliver_email_bounce(
        int(wait["id"]),
        int(send["id"]),
        info=info,
        uidvalidity=uidvalidity,
        uid=uid,
        message_id=message_id,
        note="rebond e-mail",
    )
    if delivered:
        db.add_event(
            task_session_id(int(wait["task_id"])),
            "email.bounced",
            actor=SYSTEM,
            payload={
                "wait_id": wait["id"],
                "send_id": send["id"],
                "task_id": wait["task_id"],
                "status": "bounced",
            },
        )
    return delivered


def _parse_search_uids(data: Any) -> list[int]:
    if not data:
        return []
    first = data[0]
    if first is None:
        return []
    if isinstance(first, bytes):
        tokens = first.split()
    else:
        tokens = str(first).split()
    uids: list[int] = []
    for token in tokens:
        try:
            uids.append(int(token))
        except (TypeError, ValueError):
            continue
    return uids


def _poll_sync(
    config: Config,
    db: Database,
    credentials: tuple[str, str],
    waits: list[dict],
) -> int:
    cfg = config.email
    delivered = 0
    conn: imaplib.IMAP4 | None = None
    account = effective_email_account(config)
    watermark_key = f"email_watermark:{account}:{cfg.folder}"
    try:
        if cfg.imap_ssl:
            conn = imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port, timeout=30)
        else:
            conn = imaplib.IMAP4(cfg.imap_host, cfg.imap_port, timeout=30)
        conn.login(*credentials)
        status, _ = conn.select(cfg.folder, readonly=True)
        if status != "OK":
            log.warning("email watch: cannot select folder %s", cfg.folder)
            return 0
        uidvalidity = _uidvalidity(conn, cfg.folder)
        stored = db.get_kv(watermark_key)
        same_validity = isinstance(stored, dict) and str(
            stored.get("uidvalidity", "")
        ) == uidvalidity
        if isinstance(stored, dict) and not same_validity:
            db.reset_pending_email_wait_cursors()
            for wait in waits:
                wait["last_checked_uid"] = 0
            log.info(
                "email watch: UIDVALIDITY changed (%s -> %s), cursors reset",
                stored.get("uidvalidity"),
                uidvalidity,
            )
        global_last = int(stored.get("last_uid") or 0) if same_validity else 0

        for wait in waits:
            wait_id = int(wait["id"])
            send = None
            if wait.get("send_id") is not None:
                send = email_store.get_send(db, int(wait["send_id"]))
            floor = _wait_floor(wait)
            search_since = floor.strftime("%d-%b-%Y")
            try:
                status, data = conn.uid("search", None, "SINCE", search_since)
            except imaplib.IMAP4.error as exc:
                log.warning("email watch: search failed: %s", exc)
                continue
            if status != "OK":
                continue
            uids = _parse_search_uids(data)
            if uids:
                global_last = max(global_last, max(uids))
            cursor = int(wait.get("last_checked_uid") or 0)
            candidates = sorted(uid for uid in uids if uid > cursor)
            if len(candidates) > _MAX_UIDS_PER_POLL:
                candidates = candidates[:_MAX_UIDS_PER_POLL]
            max_done = cursor
            for uid_int in candidates:
                uid = str(uid_int).encode("ascii")
                header = _fetch_headers(conn, uid)
                if header is None:
                    break
                full: Message | None = None
                if send is not None and _is_system_sender(_from_addresses(header)):
                    full = _fetch_full(conn, uid) or header
                    if _is_linked_bounce(full, send):
                        info = {
                            "uid": str(uid_int),
                            "uidvalidity": uidvalidity,
                            "from": _header(full, "From")[:200],
                            "subject": _header(full, "Subject")[:200],
                        }
                        if deliver_bounce(
                            db,
                            wait,
                            send,
                            info,
                            uidvalidity=uidvalidity,
                            uid=str(uid_int),
                            message_id=_header(full, "Message-ID") or None,
                        ):
                            delivered += 1
                        max_done = uid_int
                        break
                if matches(wait, header, config, send=send):
                    if full is None:
                        full = _fetch_full(conn, uid) or header
                    if deliver_match(
                        config, db, wait, uid, full, uidvalidity=uidvalidity
                    ):
                        delivered += 1
                        log.info(
                            "email watch: wait #%s matched for task #%s",
                            wait["id"],
                            wait["task_id"],
                        )
                    max_done = uid_int
                    break
                max_done = uid_int
            if max_done > cursor:
                db.advance_email_wait_cursor(wait_id, max_done)
        db.set_kv(
            watermark_key,
            {
                "account": account,
                "folder": cfg.folder,
                "uidvalidity": uidvalidity,
                "last_uid": global_last,
            },
        )
    except (imaplib.IMAP4.error, OSError, TimeoutError, EOFError) as exc:
        log.warning("email watch: IMAP error: %s", exc)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
    return delivered


async def poll_once(config: Config, db: Database, vault_get) -> int:
    """Heartbeat entry point: returns the number of waits handled this tick.

    When the watcher is ready, matching happens before timeouts so a reply
    already in the mailbox is delivered even if the wait's deadline passed
    during downtime.  Timeouts are still evaluated when IMAP is unavailable
    or disabled (timeout-first path when no scan can run).
    """
    waits = db.pending_email_waits()
    if not waits:
        return 0
    now = datetime.now(UTC)
    handled = 0
    credentials = (
        resolve_credentials(config, vault_get) if watcher_ready(config, vault_get) else None
    )
    if credentials is not None:
        handled += await asyncio.to_thread(
            _poll_sync, config, db, credentials, waits
        )
        waits = db.pending_email_waits()
    for wait in waits:
        timeout_s = int(wait.get("timeout_s") or 0)
        if timeout_s <= 0:
            continue
        created = _parse_iso(wait.get("created_at"))
        if created is None or now - created < timedelta(seconds=timeout_s):
            continue
        if timeout_wait(db, wait):
            handled += 1
    return handled


def register_email_wait(
    config: Config,
    db: Database,
    mailbox: Mailbox,
    *,
    agent: str,
    task_id: int,
    params: Any,
    vault_get,
) -> int:
    """Validate, post the marker, and persist one wait atomically. Returns id."""
    if not watcher_ready(config, vault_get):
        raise ValueError(
            "veille email désactivée ou incomplète (config.email.enabled, hôte "
            "IMAP, identifiants et identifiant IMAP == identity.agent_email requis)"
        )
    raw_from = (getattr(params, "from_address", None) or "").strip()
    from_address = _normalize_from_criterion(raw_from) if raw_from else ""
    in_reply_to = (getattr(params, "in_reply_to", None) or "").strip()
    subject_contains = (getattr(params, "subject_contains", None) or "").strip()
    send_id = getattr(params, "send_id", None)
    if send_id is not None:
        send_id = int(send_id)
        if from_address or in_reply_to:
            raise ValueError(
                "critères ambigus : utiliser send_id ou des critères explicites, "
                "pas les deux"
            )
        send = email_store.send_for_wait(db, send_id, task_id=task_id)
        if db.email_wait_for_send(send_id) is not None:
            raise ValueError(f"envoi e-mail #{send_id} déjà associé à une attente")
        sent_at = _parse_iso(send.get("sent_at")) or datetime.now(UTC)
        scan_since = sent_at - _DATE_SKEW
    else:
        if not from_address and not in_reply_to:
            raise ValueError(
                "wait_for_email exige send_id, from_address ou in_reply_to "
                "(subject seul trop large)"
            )
        scan_since = datetime.now(UTC) - _DATE_SKEW
    timeout_s = int(getattr(params, "timeout_s", 0) or 0)
    reason = (getattr(params, "reason", "") or "").strip()
    marker = (
        "[EMAIL WAIT]\n"
        f"send_id: {send_id if send_id is not None else '(none)'}\n"
        f"from: {from_address or '(any)'}\n"
        f"subject_contains: {subject_contains or '(any)'}\n"
        f"in_reply_to: {in_reply_to or '(any)'}\n"
        f"timeout_s: {timeout_s}\n"
        f"reason: {reason or '(not given)'}\n\n"
        "La tâche est parquée : elle sera réactivée quand un email correspondant "
        "arrivera. Ne surveille pas la boîte en boucle."
    )
    wait_id, _marker_id = db.create_email_wait_with_marker(
        task_id,
        agent,
        marker_body=marker,
        from_address=from_address or None,
        subject_contains=subject_contains or None,
        in_reply_to=in_reply_to or None,
        timeout_s=timeout_s,
        reason=reason or None,
        send_id=send_id,
        account=effective_email_account(config),
        scan_since=scan_since.isoformat(),
    )
    events.record(
        "email.wait",
        {
            "wait_id": wait_id,
            "send_id": send_id,
            "from": events.preview(from_address, 320),
            "subject_contains": events.preview(subject_contains, 200),
            "in_reply_to": events.preview(in_reply_to, 320),
            "timeout_s": timeout_s,
            "reason": events.preview(reason, 200),
        },
    )
    return wait_id
