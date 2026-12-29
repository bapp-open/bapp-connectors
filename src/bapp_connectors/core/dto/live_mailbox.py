"""DTOs for browsing a mailbox live, without keeping a copy of it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import BaseDTO
from .email import EmailAddress

FolderRole = Literal["inbox", "sent", "drafts", "trash", "junk", "archive", ""]


class MailFolder(BaseDTO):
    """One folder. `name` is what the server calls it and what every call takes back."""

    name: str
    label: str
    role: FolderRole = ""
    depth: int = 0
    unread: int | None = None


class MailSummary(BaseDTO):
    """One row of a message list. `root_id` is the same for every message of a conversation."""

    uid: str
    folder: str
    #: Of the folder when the row was read: send it back with the UID.
    uidvalidity: str = ""
    rfc_message_id: str = ""
    in_reply_to: str = ""
    root_id: str = ""
    subject: str = ""
    sender: EmailAddress | None = None
    to: list[EmailAddress] = []
    cc: list[EmailAddress] = []
    date: datetime | None = None
    is_read: bool = False
    is_flagged: bool = False
    has_attachments: bool = False


class MailPage(BaseDTO):
    """Newest first. A UID means something only together with `uidvalidity`."""

    messages: list[MailSummary]
    uidvalidity: str
    next_before_uid: str | None = None


class MailAttachment(BaseDTO):
    attachment_id: str
    filename: str
    content_type: str
    size: int
    content_id: str = ""
    inline: bool = False
    #: Only for inline images: they are part of the text, so they come with it.
    content: bytes = Field(default=b"", exclude=True, repr=False)


class MailMessage(MailSummary):
    uidvalidity: str
    references: list[str] = []
    bcc: list[EmailAddress] = []
    reply_to: list[EmailAddress] = []
    text_body: str = ""
    html_body: str = ""
    attachments: list[MailAttachment] = []
