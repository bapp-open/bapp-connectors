"""IMAP answers and raw messages to the live mailbox DTOs."""

from __future__ import annotations

import mimetypes
import re
from datetime import UTC
from email import message_from_bytes
from email.errors import HeaderParseError
from email.header import Header, decode_header
from email.utils import getaddresses, parsedate_to_datetime
from typing import TYPE_CHECKING
from urllib.parse import unquote

from bapp_connectors.core.dto import EmailAddress, EmailAttachmentContent, MailAttachment, MailMessage, MailSummary
from bapp_connectors.providers.email.smtp.client import _decode_bytes, _has_attachments_in_bodystructure
from bapp_connectors.providers.email.smtp.mappers import _make_attachment_id

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from email.message import Message

#: The headers a list row needs; the attribute name comes back with these in it.
SUMMARY_FIELDS = "HEADER.FIELDS (SUBJECT FROM TO CC DATE MESSAGE-ID IN-REPLY-TO REFERENCES)"
_FIELDS_ATTRIBUTE = re.compile(rb"BODY\[HEADER\.FIELDS \([^)]*\)\]", re.IGNORECASE)


def root_id(message_id: str, in_reply_to: str, references: list[str]) -> str:
    """What all messages of a conversation share: the id of its first message."""
    return references[0] if references else in_reply_to or message_id


def header_text(msg: Message, name: str) -> str:
    return _plain_text(msg.get(name, ""))


def _plain_text(value: str | Header) -> str:
    """A header value as one line of readable text, whatever encoding the sender used."""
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
    try:
        pairs = getaddresses(raw)
    except Exception:  # RecursionError: comments nested hundreds of levels deep
        return []
    for display, address in pairs:
        if address:
            found.append(EmailAddress(name=_plain_text(display), address=address))
    return found


def sender(msg: Message) -> EmailAddress | None:
    """Who wrote it. In `Pop, Ion <ion@x>` and `boss@firm <other@x>` only the part in <> is the address."""
    first = next(iter(addresses(msg, "From")), None)
    if first and "@" in first.address:
        return first
    raw = msg.get("From", "")
    raw = raw if isinstance(raw, str) else header_text(msg, "From")
    match = re.search(r"<([^<>\s@]+@[^<>\s@]+)>", raw)
    if match is None:
        return first
    return EmailAddress(name=_plain_text(raw[: match.start()]).strip('" '), address=match[1])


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
    return {
        "uid": uid,
        "folder": folder,
        "rfc_message_id": own_id,
        "in_reply_to": parent,
        "root_id": root_id(own_id, parent, _ids(msg, "References")),
        "subject": header_text(msg, "Subject"),
        "sender": sender(msg),
        "to": addresses(msg, "To"),
        "cc": addresses(msg, "Cc"),
        "date": _date(msg),
        **_marks(flags),
    }


def _marks(flags: list) -> dict:
    marks = {str(flag).lower() for flag in flags}
    return {"is_read": "\\seen" in marks, "is_flagged": "\\flagged" in marks}


def summary(uid: str, folder: str, headers: bytes, flags: list, bodystructure) -> MailSummary:
    """A list row. A message nobody can read still gets one: it must not take the others with it."""
    try:
        fields = summary_fields(uid, folder, message_from_bytes(headers), flags)
        return MailSummary(**fields, has_attachments=shows_paperclip(bodystructure))
    except Exception:
        return MailSummary(uid=uid, folder=folder, **_marks(flags))


def shows_paperclip(bodystructure) -> bool:
    """Whether a person would say this message has a file; pictures placed in the text do not count."""
    waiting = [bodystructure]  # not recursive: a sender chooses how deep it goes
    while waiting:
        part = waiting.pop()
        if isinstance(part, list) and part:
            if isinstance(part[0], list):
                waiting += [child for child in part if isinstance(child, list)]
            elif _is_file(part):
                return True
    return False


def _is_file(bodystructure: list) -> bool:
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


# ── A whole message ──


def _leaves(part: Message) -> Iterator[Message]:
    """The parts that hold content. A message attached to this one is a single part."""
    if part.get_content_maintype() == "multipart" and part.is_multipart():
        for child in part.get_payload():
            yield from _leaves(child)
    else:
        yield part


def _content(part: Message) -> bytes:
    if part.is_multipart():  # message/rfc822
        return b"\r\n".join(child.as_bytes() for child in part.get_payload())
    return part.get_payload(decode=True) or b""


def _filename(part: Message, position: int) -> str:
    try:
        name = part.get_filename()
    except (LookupError, ValueError):
        name = None
    name = re.split(r"[/\\]", _plain_text(name or "").encode("utf-8", "replace").decode())[-1].strip(". ")
    if name:
        return name
    if part.get_content_type() == "message/rfc822" and part.is_multipart():
        subject = re.sub(r'[/\\:*?"<>|]+', " ", header_text(part.get_payload(0), "Subject")).strip(". ")
        return f"{subject or f'attachment-{position}'}.eml"
    return f"attachment-{position}{mimetypes.guess_extension(part.get_content_type()) or ''}"


def _is_text_body(part: Message) -> bool:
    return (
        part.get_content_type() in ("text/plain", "text/html")
        and part.get_content_disposition() != "attachment"
        and not part.get_filename()
    )


def _attachment_parts(uid: str, msg: Message) -> Iterator[tuple[str, str, Message]]:
    """(attachment id, file name, part) for everything that is not the text of the message."""
    for position, part in enumerate(_leaves(msg), 1):
        if not _is_text_body(part):
            name = _filename(part, position)
            yield _make_attachment_id(uid, position, name), name, part


def full_message(uid: str, folder: str, uidvalidity: str, msg: Message, flags: list) -> MailMessage:
    bodies: dict[str, list[str]] = {"text/plain": [], "text/html": []}
    for part in filter(_is_text_body, _leaves(msg)):
        bodies[part.get_content_type()].append(_decode_bytes(_content(part), part.get_content_charset()))
    html = "\n".join(bodies["text/html"])
    placed = set(re.findall(r"cid:([^\"'\s<>()]+)", unquote(html)))
    attachments = []
    for attachment_id, name, part in _attachment_parts(uid, msg):
        content_id = str(part.get("Content-ID", "")).strip().strip("<>")
        content = _content(part)
        inline = part.get_content_maintype() == "image" and content_id in placed
        attachments.append(
            MailAttachment(
                attachment_id=attachment_id,
                filename=name,
                content_type=part.get_content_type(),
                size=len(content),
                content_id=content_id,
                inline=inline,
                content=content if inline else b"",
            )
        )
    return MailMessage(
        **summary_fields(uid, folder, msg, flags),
        has_attachments=any(not attachment.inline for attachment in attachments),
        uidvalidity=uidvalidity,
        references=_ids(msg, "References"),
        bcc=addresses(msg, "Bcc"),
        reply_to=addresses(msg, "Reply-To"),
        text_body="\n".join(bodies["text/plain"]),
        html_body=html,
        attachments=attachments,
    )


def attachment_content(uid: str, attachment_id: str, msg: Message) -> EmailAttachmentContent | None:
    for found_id, name, part in _attachment_parts(uid, msg):
        if found_id == attachment_id:
            content = _content(part)
            return EmailAttachmentContent(
                attachment_id=found_id,
                filename=name,
                content_type=part.get_content_type(),
                size=len(content),
                content=content,
            )
    return None
