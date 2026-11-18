"""
Read-only AI facade over an adapter's ``InboxCapability``.

The raw email clients are not offered to an agent: the IMAP client returns
``email.message.Message`` objects and accepts UID sets (``1:*`` fetches the whole
folder), the Gmail client returns raw API JSON with base64 parts. This facade calls
the adapter's normalised inbox methods instead and returns the DTOs.

Reads change nothing at the destination: IMAP selects the folder read-only (no
``\\Seen`` flag is set), Gmail ``messages.get`` does not mark a message read.
Attachments are listed (metadata only), never downloaded.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Annotated

from bapp_connectors.core.ai import ai_method
from bapp_connectors.core.dto import EmailDetail, EmailSummary  # noqa: TC001 (aio resolves the annotations)
from bapp_connectors.core.errors import ValidationError

if TYPE_CHECKING:
    from bapp_connectors.core.capabilities import InboxCapability

#: IMAP UID: a single positive 32-bit number (never a set or range such as ``1:*``).
IMAP_UID = re.compile(r"[1-9][0-9]{0,9}")
#: Gmail message id: hexadecimal.
GMAIL_MESSAGE_ID = re.compile(r"[0-9a-fA-F]{1,32}")

MAX_LIMIT = 50
MAX_FOLDER_CHARS = 200


def _folder(folder: str) -> str:
    folder = (folder or "").strip() or "INBOX"
    if len(folder) > MAX_FOLDER_CHARS or any(ord(ch) < 32 or ch == "\x7f" for ch in folder):
        raise ValidationError("Invalid folder name.")
    return folder


def _start_of(day: date | None) -> datetime | None:
    return datetime.combine(day, time.min) if day else None


class InboxAiClient:
    """What an AI agent may call on a mailbox: list and read messages."""

    def __init__(self, inbox: InboxCapability, message_id_pattern: re.Pattern[str]):
        self._inbox = inbox
        self._message_id_pattern = message_id_pattern

    @ai_method(
        "read",
        "List emails in a mailbox folder, newest first: sender, recipients, subject, date, "
        "read/flagged state, whether it has attachments. Optional date window "
        "(since inclusive, until exclusive, YYYY-MM-DD). Does not mark anything as read.",
    )
    def list_messages(
        self,
        folder: Annotated[str, "free_text"] = "INBOX",
        since: date | None = None,
        until: date | None = None,
        limit: int = 20,
    ) -> list[EmailSummary]:
        limit = max(1, min(int(limit), MAX_LIMIT))
        summaries = self._inbox.fetch_messages(
            since=_start_of(since),
            until=_start_of(until),
            folder=_folder(folder),
            limit=limit,
        )
        # provider_meta may carry the raw provider payload: never handed to the agent.
        return [summary.model_copy(update={"provider_meta": None}) for summary in summaries]

    @ai_method(
        "read",
        "Read one email (message_id from list_messages, same folder): headers, text body "
        "(HTML body only when there is no text part), attachment names and sizes. "
        "Does not mark it as read.",
    )
    def get_message(
        self,
        message_id: str,
        folder: Annotated[str, "free_text"] = "INBOX",
    ) -> EmailDetail:
        message_id = (message_id or "").strip()
        if not self._message_id_pattern.fullmatch(message_id):
            raise ValidationError("Invalid message_id.")
        detail = self._inbox.get_message(message_id, folder=_folder(folder))
        update: dict = {"provider_meta": None}
        if detail.text_body.strip():
            update["html_body"] = ""
        return detail.model_copy(update=update)
