"""A live IMAP mailbox: one session, nothing kept, nothing about the messages logged."""

from __future__ import annotations

import contextlib
import email
import functools
import imaplib
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from bapp_connectors.core.capabilities.live_mailbox import LiveMailbox
from bapp_connectors.core.dto import MailPage
from bapp_connectors.core.errors import AuthenticationError, ConnectorError
from bapp_connectors.providers.email.smtp.client import IMAPClient, _iter_fetch_attributes, _quote_mailbox
from bapp_connectors.providers.email.smtp.errors import (
    IMAP_PROTOCOL_ERROR,
    IMAPConnectionError,
    IMAPFetchError,
    MailFolderNotFoundError,
    MailMessageNotFoundError,
    MailSearchNotSupportedError,
    MailTooBigError,
)
from bapp_connectors.providers.email.smtp.folders import own_folders, parse_list, parse_namespace
from bapp_connectors.providers.email.smtp.live_mappers import (
    SUMMARY_FIELDS,
    attachment_content,
    full_message,
    plain_attribute_names,
    summary,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from email.message import Message

    from bapp_connectors.core.dto import (
        EmailAttachmentContent,
        FolderRole,
        MailFolder,
        MailMessage,
        MailSummary,
    )

PAGE_LIMIT = 50
MAX_MESSAGE_BYTES = 40 * 1024 * 1024
#: Messages looked at per folder when putting a conversation together.
CONVERSATION_LIMIT = 200
#: imaplib gives up on an answer line over 1,000,000 bytes; the SEARCH answer of a folder with
#: about 150,000 messages is one longer line.
imaplib._MAXLINE = max(imaplib._MAXLINE, 10_000_000)
#: Bound here because tests replace `imaplib.IMAP4`.
IMAP_ABORT = imaplib.IMAP4.abort
IMAP_READONLY = imaplib.IMAP4.readonly
_LAST = datetime.max.replace(tzinfo=UTC)

#: Login refusals that say nothing about the password (RFC 5530).
_NOT_THE_PASSWORD = re.compile(r"\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\]", re.IGNORECASE)


class _SearchRefusedError(IMAPFetchError):
    """The server answered NO or BAD to a search."""


def _uid(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,9}", str(value), re.ASCII):
        raise MailMessageNotFoundError("This is not a message id")
    return int(value)


def _connector_error(exc: Exception) -> ConnectorError:
    if isinstance(exc, ConnectorError):
        return exc
    if isinstance(exc, (OSError, IMAP_ABORT)):  # abort: the server closed the session
        return IMAPConnectionError(f"IMAP connection error: {str(exc) or type(exc).__name__}")
    return IMAPFetchError(f"IMAP error: {exc}")


def _imap_errors(method):
    """Raise the framework's errors instead of imaplib's and the socket's."""

    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (OSError, IMAP_PROTOCOL_ERROR) as exc:
            # imaplib quotes what it could not read, which may be a line of somebody's email.
            kind = IMAPConnectionError if isinstance(exc, (OSError, IMAP_ABORT)) else IMAPFetchError
            raise kind(f"The mail server's answer could not be used ({type(exc).__name__})") from None

    return wrapper


def _read_message(read: Callable, *args):
    """What a sender put in a message may break any parser; only that message fails."""
    try:
        return read(*args)
    except Exception as exc:
        raise IMAPFetchError(f"The message cannot be read ({type(exc).__name__})") from None


@contextlib.contextmanager
def open_live_mailbox(client: IMAPClient, *, timeout: int) -> Iterator[LiveMailbox]:
    session = IMAPClient(client.host, client.port, client.username, client.password, client.use_ssl, timeout)
    stages: list[str] = []
    try:
        conn = session._connect(stages)
    except Exception as exc:
        error = _connector_error(exc)
        refused = stages[-1:] == ["auth"] and isinstance(exc, IMAP_PROTOCOL_ERROR)
        if refused and not isinstance(error, IMAPConnectionError) and not _NOT_THE_PASSWORD.search(str(exc)):
            error = AuthenticationError(f"IMAP authentication failed: {exc}")
        raise error from exc
    box = ImapLiveMailbox(conn, session._connect)
    try:
        yield box
    finally:
        box.close()


class ImapLiveMailbox(LiveMailbox):
    def __init__(self, conn: imaplib.IMAP4, connect: Callable[[], imaplib.IMAP4]):
        self._conn = conn
        self._connect = connect
        self._folders: list[MailFolder] | None = None
        self._capabilities: set[str] | None = None

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.logout()

    # ── Folders ──

    @_imap_errors
    def folders(self, *, with_unread: bool = False) -> list[MailFolder]:
        if self._folders is None:
            status, data = self._conn.list()
            if status != "OK":
                raise IMAPFetchError("The server did not list the folders")
            self._folders = own_folders(parse_list(data), self._foreign_prefixes())
        if with_unread:
            return [folder.model_copy(update={"unread": self._unread(folder.name)}) for folder in self._folders]
        return list(self._folders)

    def folder_with_role(self, role: FolderRole) -> MailFolder | None:
        return next((folder for folder in self.folders() if folder.role == role), None)

    def _supports(self, name: str) -> bool:
        """Asked again after login: servers announce most of it only then."""
        if self._capabilities is None:
            status, data = self._conn.capability()
            self._capabilities = set((data[0] or b"").decode("ascii", "replace").upper().split()) if status == "OK" else set()
        return name in self._capabilities

    def _foreign_prefixes(self) -> list[str]:
        if not self._supports("NAMESPACE"):
            return []
        status, data = self._conn.namespace()
        if status != "OK" or not data or not data[0]:
            raise IMAPFetchError("The server did not say which folders are shared")
        return parse_namespace(data[0].decode("utf-8", "replace"))[1]

    def _unread(self, name: str) -> int | None:
        try:
            status, data = self._conn.status(self._mailbox(name), "(UNSEEN)")
        except IMAP_PROTOCOL_ERROR as exc:
            if isinstance(exc, IMAP_ABORT):
                raise
            return None
        line = b" ".join(part for item in data or [] for part in (item if isinstance(item, tuple) else (item or b"",)))
        match = re.search(rb"UNSEEN (\d+)", line)
        return int(match[1]) if status == "OK" and match else None

    @staticmethod
    def _mailbox(name: str) -> bytes:
        return _quote_mailbox(name).encode("utf-8")  # bytes: imaplib refuses text outside ASCII

    def _select(self, name: str, *, readonly: bool = True, uidvalidity: str = "") -> str:
        """Open one of the account's own folders; returns its UIDVALIDITY.

        With `uidvalidity`, refuse when the server renumbered the folder since the caller read it.
        """
        if all(folder.name != name for folder in self.folders()):
            raise MailFolderNotFoundError("This folder is not in the mailbox")
        try:
            status, _ = self._conn.select(self._mailbox(name), readonly=readonly)
        except IMAP_READONLY:
            raise IMAPFetchError("This folder is read-only") from None
        if status != "OK":
            raise MailFolderNotFoundError("The folder cannot be opened")
        _, data = self._conn.response("UIDVALIDITY")
        current = data[0].decode("ascii", "replace") if data and data[0] else ""
        if uidvalidity and current != uidvalidity:
            raise MailMessageNotFoundError("The folder was rebuilt on the server; read it again")
        return current

    # ── Messages ──

    @_imap_errors
    def page(self, folder: str, *, before_uid: str | None = None, limit: int = 50, query: str = "") -> MailPage:
        before = None if before_uid is None else _uid(before_uid)
        uidvalidity = self._select(folder)
        uids = self._search_text(query)
        if before is not None:
            uids = [uid for uid in uids if uid < before]
        uids.sort(reverse=True)
        shown = uids[: min(max(limit, 1), PAGE_LIMIT)]
        return MailPage(
            messages=self._summaries(folder, shown, uidvalidity),
            uidvalidity=uidvalidity,
            next_before_uid=str(shown[-1]) if len(uids) > len(shown) else None,
        )

    @_imap_errors
    def find(self, folder: str, rfc_message_id: str) -> str | None:
        uidvalidity = self._select(folder)
        found = self._summaries(folder, self._search_ids(rfc_message_id, "Message-ID"), uidvalidity)
        return next((message.uid for message in found if message.rfc_message_id == rfc_message_id), None)

    @_imap_errors
    def conversation(self, folders: list[str], root_id: str) -> list[MailSummary]:
        found: list[MailSummary] = []
        for folder in dict.fromkeys(folders):
            uidvalidity = self._select(folder)
            uids = self._search_ids(root_id, "Message-ID", "References", "In-Reply-To")
            # HEADER searches for a piece of text, so the ids are compared again here.
            found += [message for message in self._summaries(folder, uids, uidvalidity) if message.root_id == root_id]
        return sorted(found, key=lambda message: (message.date or _LAST, int(message.uid)))

    def _search_text(self, query: str) -> list[int]:
        query = re.sub(r"[\x00-\x1f\x7f]+", " ", query).strip()
        if not query:
            return self._search("UNDELETED")
        if query.isascii():
            return self._search("UNDELETED", "TEXT", _quote_mailbox(query))
        self._conn.literal = query.encode("utf-8")  # imaplib sends it as the last argument
        try:
            return self._search("CHARSET", "UTF-8", "UNDELETED", "TEXT")
        except _SearchRefusedError:
            raise MailSearchNotSupportedError("The server cannot search for letters with diacritics") from None

    def _search_ids(self, rfc_id: str, *headers: str) -> list[int]:
        """The newest messages with this id somewhere in one of the headers."""
        if not rfc_id or not rfc_id.isascii() or not rfc_id.isprintable():
            return []
        criteria: list[str] = []
        for header in headers:
            criteria = (["OR"] if criteria else []) + criteria + ["HEADER", header, _quote_mailbox(rfc_id)]
        return sorted(self._search("UNDELETED", *criteria), reverse=True)[:CONVERSATION_LIMIT]

    def _search(self, *criteria: str) -> list[int]:
        try:
            status, data = self._conn.uid("SEARCH", *criteria)
        except IMAP_PROTOCOL_ERROR as exc:
            if isinstance(exc, IMAP_ABORT):
                raise
            raise _SearchRefusedError("The server refused the search") from None  # its answer quotes the text
        if status != "OK":
            raise _SearchRefusedError("The server refused the search")
        return [int(uid) for line in data if line for uid in line.split()]

    def _summaries(self, folder: str, uids: list[int], uidvalidity: str) -> list[MailSummary]:
        """In the order of `uids`; a message that disappeared meanwhile is left out."""
        rows: dict[int, MailSummary] = {}

        def read(wanted: list[int], items: str) -> None:
            for attributes in self._fetch(wanted, f"(UID FLAGS {items}BODY.PEEK[{SUMMARY_FIELDS}])"):
                raw, uid = attributes.get("BODY[HEADER]"), int(attributes["UID"])
                if isinstance(raw, bytes):
                    row = summary(str(uid), folder, raw, attributes["FLAGS"], attributes.get("BODYSTRUCTURE"))
                    rows[uid] = row.model_copy(update={"uidvalidity": uidvalidity})

        try:
            read(uids, "BODYSTRUCTURE ")
        except IMAP_PROTOCOL_ERROR as exc:
            if isinstance(exc, IMAP_ABORT):
                raise
            # One structure was too long for imaplib, which stopped in the middle of the answer.
            self.close()
            self._conn = self._connect()
            self._select(folder, uidvalidity=uidvalidity)
        # The structure only tells about the paperclip; a strange one must not hide its message.
        read([uid for uid in uids if uid not in rows], "")
        return [rows[uid] for uid in uids if uid in rows]

    def _fetch(self, uids: list[int], items: str) -> Iterator[dict]:
        if not uids:
            return
        status, data = self._conn.uid("FETCH", ",".join(map(str, uids)), items)
        if status != "OK":
            raise IMAPFetchError("The server did not send the messages")
        for attributes in _iter_fetch_attributes(plain_attribute_names([item for item in data if item is not None])):
            if str(attributes.get("UID", "")).isdigit() and int(attributes["UID"]) in uids:
                yield {**attributes, "FLAGS": attributes.get("FLAGS") or []}

    @_imap_errors
    def get(self, folder: str, uid: str, *, uidvalidity: str = "") -> MailMessage:
        current = self._select(folder, uidvalidity=uidvalidity)
        msg, flags = self._download(uid)
        return _read_message(full_message, uid, folder, current, msg, flags)

    @_imap_errors
    def attachment(self, folder: str, uid: str, attachment_id: str, *, uidvalidity: str = "") -> EmailAttachmentContent:
        self._select(folder, uidvalidity=uidvalidity)
        found = _read_message(attachment_content, uid, attachment_id, self._download(uid)[0])
        if found is None:
            raise MailMessageNotFoundError("The message has no such attachment")
        return found

    def _one(self, uid: str, items: str) -> dict:
        attributes = next(self._fetch([_uid(uid)], items), None)
        if attributes is None:
            raise MailMessageNotFoundError("The message is no longer in this folder")
        return attributes

    def _download(self, uid: str) -> tuple[Message, list]:
        size = self._one(uid, "(UID FLAGS RFC822.SIZE)").get("RFC822.SIZE")
        if not isinstance(size, str) or not size.isdigit() or int(size) > MAX_MESSAGE_BYTES:
            raise MailTooBigError("The message is too large to open")
        attributes = self._one(uid, "(UID FLAGS BODY.PEEK[])")
        raw = attributes.get("BODY[]")
        if not isinstance(raw, bytes):
            raise IMAPFetchError("The server did not send the message")
        return _read_message(email.message_from_bytes, raw), attributes["FLAGS"]

    # ── Changes ──

    @_imap_errors
    def set_seen(self, folder: str, uid: str, seen: bool, *, uidvalidity: str = "") -> None:
        self._select(folder, readonly=False, uidvalidity=uidvalidity)
        self._one(uid, "(UID FLAGS)")
        self._change("STORE", uid, "+FLAGS" if seen else "-FLAGS", "(\\Seen)")

    @_imap_errors
    def move(self, folder: str, uid: str, target: str, *, uidvalidity: str = "") -> None:
        if all(known.name != target for known in self.folders()):
            raise MailFolderNotFoundError("The target folder is not in the mailbox")
        if target == folder:
            return
        self._select(folder, readonly=False, uidvalidity=uidvalidity)
        self._one(uid, "(UID FLAGS)")
        if self._supports("MOVE"):
            self._change("MOVE", uid, self._mailbox(target))
            return
        self._change("COPY", uid, self._mailbox(target))
        self._change("STORE", uid, "+FLAGS", "(\\Deleted)")
        if self._supports("UIDPLUS"):
            self._change("EXPUNGE", uid)
        # Without UIDPLUS a plain EXPUNGE would also remove what others marked as deleted;
        # the copy left here stays hidden, because lists skip deleted messages.

    def _change(self, command: str, uid: str, *args: str | bytes) -> None:
        status, _ = self._conn.uid(command, uid, *args)
        if status != "OK":
            raise IMAPFetchError(f"The server refused the change ({command})")

    @_imap_errors
    def append(self, folder: str, message: bytes, *, flags: str = "") -> None:
        """Put a message in a folder; used for the copy of what was sent."""
        if all(known.name != folder for known in self.folders()):
            raise MailFolderNotFoundError("This folder is not in the mailbox")
        status, _ = self._conn.append(self._mailbox(folder), flags, None, message)
        if status != "OK":
            raise IMAPFetchError("The server did not take the message")
