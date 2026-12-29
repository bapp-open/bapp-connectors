"""IMAP answers and raw messages to the live mailbox DTOs."""

from __future__ import annotations

import re
from datetime import UTC
from email.errors import HeaderParseError
from email.header import Header, decode_header
from email.utils import getaddresses, parsedate_to_datetime
from typing import TYPE_CHECKING

from bapp_connectors.core.dto import EmailAddress, MailSummary
from bapp_connectors.providers.email.smtp.client import _decode_bytes, _has_attachments_in_bodystructure

if TYPE_CHECKING:
    from datetime import datetime
    from email.message import Message

#: The headers a list row needs; the attribute name comes back with these in it.
SUMMARY_FIELDS = "HEADER.FIELDS (SUBJECT FROM TO CC DATE MESSAGE-ID IN-REPLY-TO REFERENCES)"
_FIELDS_ATTRIBUTE = re.compile(rb"BODY\[HEADER\.FIELDS \([^)]*\)\]", re.IGNORECASE)


def root_id(message_id: str, in_reply_to: str, references: list[str]) -> str:
    """What all messages of a conversation share: the id of its first message."""
    return references[0] if references else in_reply_to or message_id


def header_text(msg: Message, name: str) -> str:
    """A header as one line of readable text, whatever encoding the sender used."""
    value = msg.get(name, "")
    if not isinstance(value, Header):
        value = re.sub(r"[\r\n]+(?=[ \t])", "", value)
    try:
        parts = decode_header(value)
    except HeaderParseError:
        parts = [(str(value), None)]
    text = "".join(_decode_bytes(part, charset) if isinstance(part, bytes) else part for part, charset in parts)
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()


def addresses(msg: Message, name: str) -> list[EmailAddress]:
    """The addresses are split before decoding, so a comma inside an encoded name does not split them."""
    raw = [value if isinstance(value, str) else header_text(msg, name) for value in msg.get_all(name, [])]
    found = []
    for display, address in getaddresses(raw):
        if address:
            holder = {"name": display}
            found.append(EmailAddress(name=header_text(holder, "name"), address=address))  # type: ignore[arg-type]
    return found


def _ids(msg: Message, name: str) -> list[str]:
    return str(msg.get(name, "")).replace("><", "> <").split()


def _date(msg: Message) -> datetime | None:
    try:
        date = parsedate_to_datetime(str(msg.get("Date", "")))
    except (ValueError, TypeError, OverflowError, IndexError):
        return None
    return date if date.tzinfo else date.replace(tzinfo=UTC)


def summary_fields(uid: str, folder: str, msg: Message, flags: list) -> dict:
    """Everything a MailSummary takes from headers and flags."""
    own_id = "".join(str(msg.get("Message-ID", "")).split())
    parent = next((item for item in _ids(msg, "In-Reply-To") if item.startswith("<")), "")
    marks = {str(flag).lower() for flag in flags}
    return {
        "uid": uid,
        "folder": folder,
        "rfc_message_id": own_id,
        "in_reply_to": parent,
        "root_id": root_id(own_id, parent, _ids(msg, "References")),
        "subject": header_text(msg, "Subject"),
        "sender": next(iter(addresses(msg, "From")), None),
        "to": addresses(msg, "To"),
        "cc": addresses(msg, "Cc"),
        "date": _date(msg),
        "is_read": "\\seen" in marks,
        "is_flagged": "\\flagged" in marks,
    }


def summary(uid: str, folder: str, msg: Message, flags: list, bodystructure) -> MailSummary:
    return MailSummary(**summary_fields(uid, folder, msg, flags), has_attachments=shows_paperclip(bodystructure))


def shows_paperclip(bodystructure) -> bool:
    """Whether a person would say this message has a file; pictures placed in the text do not count."""
    if not isinstance(bodystructure, list) or not bodystructure:
        return False
    if isinstance(bodystructure[0], list):
        return any(shows_paperclip(part) for part in bodystructure if isinstance(part, list))
    if _has_attachments_in_bodystructure(bodystructure):
        return True
    kind = _lower(bodystructure[0])
    if kind == "text":
        return False
    has_content_id = len(bodystructure) > 3 and _lower(bodystructure[3]) not in ("", "nil")
    return not (kind == "image" and has_content_id)


def _lower(value) -> str:
    return value.decode("ascii", "replace").lower() if isinstance(value, bytes) else str(value).lower()


def plain_attribute_names(data: list) -> list:
    """Rename BODY[HEADER.FIELDS (…)] to BODY[HEADER]: the list inside the name breaks name/value pairs."""

    def rename(value):
        return _FIELDS_ATTRIBUTE.sub(b"BODY[HEADER]", value) if isinstance(value, bytes) else value

    return [(rename(item[0]), *item[1:]) if isinstance(item, tuple) and item else rename(item) for item in data]
