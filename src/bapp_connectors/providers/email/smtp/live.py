"""A live IMAP mailbox: one session, nothing kept, nothing about the messages logged."""

from __future__ import annotations

import contextlib
import functools
import re
from typing import TYPE_CHECKING

from bapp_connectors.core.capabilities.live_mailbox import LiveMailbox
from bapp_connectors.core.errors import AuthenticationError, ConnectorError
from bapp_connectors.providers.email.smtp.client import IMAPClient, _quote_mailbox
from bapp_connectors.providers.email.smtp.errors import (
    IMAP_PROTOCOL_ERROR,
    IMAPConnectionError,
    IMAPFetchError,
    MailFolderNotFound,
)
from bapp_connectors.providers.email.smtp.folders import own_folders, parse_list, parse_namespace

if TYPE_CHECKING:
    import imaplib
    from collections.abc import Iterator

    from bapp_connectors.core.dto import (
        EmailAttachmentContent,
        FolderRole,
        MailFolder,
        MailMessage,
        MailPage,
        MailSummary,
    )

#: Login refusals that say nothing about the password (RFC 5530).
_NOT_THE_PASSWORD = re.compile(r"\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\]", re.IGNORECASE)


def _connector_error(exc: Exception) -> ConnectorError:
    if isinstance(exc, ConnectorError):
        return exc
    if isinstance(exc, OSError) or type(exc).__name__ == "abort":  # imaplib.IMAP4.abort: the session is gone
        return IMAPConnectionError(f"IMAP connection error: {str(exc) or type(exc).__name__}")
    return IMAPFetchError(f"IMAP error: {exc}")


def _imap_errors(method):
    """Raise the framework's errors instead of imaplib's and the socket's."""

    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (OSError, IMAP_PROTOCOL_ERROR) as exc:
            raise _connector_error(exc) from exc

    return wrapper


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
    try:
        yield ImapLiveMailbox(conn)
    finally:
        with contextlib.suppress(Exception):
            conn.logout()


class ImapLiveMailbox(LiveMailbox):
    def __init__(self, conn: imaplib.IMAP4):
        self._conn = conn
        self._folders: list[MailFolder] | None = None
        self._capabilities: set[str] | None = None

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
        status, data = self._conn.status(self._mailbox(name), "(UNSEEN)")
        line = b" ".join(part for item in data or [] for part in (item if isinstance(item, tuple) else (item or b"",)))
        match = re.search(rb"UNSEEN (\d+)", line)
        return int(match[1]) if status == "OK" and match else None

    @staticmethod
    def _mailbox(name: str) -> bytes:
        return _quote_mailbox(name).encode("utf-8")  # bytes: imaplib refuses text outside ASCII

    def _select(self, name: str, *, readonly: bool = True) -> str:
        """Open one of the account's own folders; returns its UIDVALIDITY."""
        if all(folder.name != name for folder in self.folders()):
            raise MailFolderNotFound("This folder is not in the mailbox")
        status, _ = self._conn.select(self._mailbox(name), readonly=readonly)
        if status != "OK":
            raise MailFolderNotFound("The folder cannot be opened")
        _, data = self._conn.response("UIDVALIDITY")
        return data[0].decode() if data and data[0] else ""

    # ── Messages ──

    @_imap_errors
    def page(self, folder: str, *, before_uid: str | None = None, limit: int = 50, query: str = "") -> MailPage:
        self._select(folder)
        raise NotImplementedError

    def get(self, folder: str, uid: str) -> MailMessage:
        raise NotImplementedError

    def attachment(self, folder: str, uid: str, attachment_id: str) -> EmailAttachmentContent:
        raise NotImplementedError

    def find(self, folder: str, rfc_message_id: str) -> str | None:
        raise NotImplementedError

    def conversation(self, folders: list[str], root_id: str) -> list[MailSummary]:
        raise NotImplementedError

    def set_seen(self, folder: str, uid: str, seen: bool) -> None:
        raise NotImplementedError

    def move(self, folder: str, uid: str, target: str) -> None:
        raise NotImplementedError
