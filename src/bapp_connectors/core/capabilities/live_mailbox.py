"""Live mailbox capability — browse and change a mailbox over one session."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from bapp_connectors.core.dto import (
        EmailAttachmentContent,
        FolderRole,
        MailFolder,
        MailMessage,
        MailPage,
        MailSummary,
    )


class LiveMailbox(ABC):
    """An open session. Reading never marks a message as read; only `set_seen` does.

    Folders are the account's own: other people's and shared ones are neither listed nor accepted.
    """

    @abstractmethod
    def folders(self, *, with_unread: bool = False) -> list[MailFolder]: ...

    @abstractmethod
    def folder_with_role(self, role: FolderRole) -> MailFolder | None: ...

    @abstractmethod
    def page(self, folder: str, *, before_uid: str | None = None, limit: int = 50, query: str = "") -> MailPage:
        """The newest messages older than `before_uid`; `query` searches headers and text on the server."""

    @abstractmethod
    def get(self, folder: str, uid: str) -> MailMessage: ...

    @abstractmethod
    def attachment(self, folder: str, uid: str, attachment_id: str) -> EmailAttachmentContent: ...

    @abstractmethod
    def find(self, folder: str, rfc_message_id: str) -> str | None:
        """The UID of the message with this Message-ID, or None."""

    @abstractmethod
    def conversation(self, folders: list[str], root_id: str) -> list[MailSummary]:
        """The messages of these folders that share `root_id`, oldest first."""

    @abstractmethod
    def set_seen(self, folder: str, uid: str, seen: bool) -> None: ...

    @abstractmethod
    def move(self, folder: str, uid: str, target: str) -> None: ...


class LiveMailboxCapability(ABC):
    """Adapter can open its mailbox for browsing."""

    @abstractmethod
    def open_mailbox(self, *, timeout: int = 10) -> AbstractContextManager[LiveMailbox]:
        """One login for everything done inside the `with` block; `timeout` is per server answer."""
