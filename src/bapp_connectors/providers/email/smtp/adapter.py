"""
SMTP email adapter — implements EmailPort + InboxCapability.

This is the main entry point for the SMTP email integration.
Uses Python's smtplib for sending and imaplib for inbox reading.
"""

from __future__ import annotations

import copy
import smtplib
from datetime import datetime
from typing import TYPE_CHECKING

from bapp_connectors.core.capabilities import InboxCapability, LiveMailboxCapability
from bapp_connectors.core.dto import (
    ConnectionTestResult,
    DeliveryReport,
    DeliveryStatus,
    EmailAttachmentContent,
    EmailDetail,
    EmailSummary,
    OutboundMessage,
)
from bapp_connectors.core.errors import ConfigurationError
from bapp_connectors.core.ports import EmailPort
from bapp_connectors.providers.email.inbox_ai import IMAP_UID, InboxAiClient
from bapp_connectors.providers.email.smtp.client import IMAPClient, SMTPClient, resolve_message_id
from bapp_connectors.providers.email.smtp.errors import ConnectionCheckError, classify_imap_error
from bapp_connectors.providers.email.smtp.live import open_live_mailbox
from bapp_connectors.providers.email.smtp.manifest import manifest
from bapp_connectors.providers.email.smtp.mappers import (
    extract_attachment_content,
    headers_to_summary,
    message_to_detail,
)
from bapp_connectors.providers.email.smtp.sent_copy import is_in_sent, keep_sent_copy

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from bapp_connectors.core.capabilities import LiveMailbox
    from bapp_connectors.core.http import ResilientHttpClient


def _refused(recipients: dict) -> dict:
    return {
        address: {
            "code": code,
            "message": detail.decode("utf-8", errors="replace") if isinstance(detail, bytes) else str(detail),
        }
        for address, (code, detail) in recipients.items()
    }


class SMTPEmailAdapter(EmailPort, InboxCapability, LiveMailboxCapability):
    """
    SMTP email adapter.

    Implements:
    - EmailPort: send, send_bulk
    - InboxCapability: fetch_messages, get_message, download_attachment (requires IMAP credentials)
    - LiveMailboxCapability: open_mailbox (requires IMAP credentials)

    Note: This adapter uses smtplib/imaplib directly. The http_client parameter
    is accepted for interface compatibility but not used.
    """

    manifest = manifest

    def __init__(
        self, credentials: dict, http_client: ResilientHttpClient | None = None, config: dict | None = None, **kwargs
    ):
        self.credentials = credentials

        host = credentials.get("host", "")
        # Derive host from username if not explicitly provided
        if not host and "@" in credentials.get("username", ""):
            host = credentials["username"].split("@")[1]

        self.client = SMTPClient(
            host=host,
            port=int(credentials.get("port", 587)),
            username=credentials.get("username", ""),
            password=credentials.get("password", ""),
            use_tls=str(credentials.get("use_tls", "true")).lower() == "true",
            use_ssl=str(credentials.get("use_ssl", "false")).lower() == "true",
            timeout=int(credentials.get("timeout", 30)),
            from_email=credentials.get("from_email", ""),
            from_name=credentials.get("from_name", ""),
        )

        # IMAP client — only when the switch is on (default) and a host is known.
        # Off, nothing IMAP is built: a send-only relay such as Amazon SES has no
        # port 993, and probing it stalls the connection test for ~90 s.
        imap_enabled = str(credentials.get("imap_enabled", "true")).lower() == "true"
        imap_host = (credentials.get("imap_host", "") or host) if imap_enabled else ""
        if imap_host:
            self.imap_client: IMAPClient | None = IMAPClient(
                host=imap_host,
                port=int(credentials.get("imap_port", 993)),
                username=credentials.get("username", ""),
                password=credentials.get("password", ""),
                use_ssl=str(credentials.get("imap_use_ssl", "true")).lower() == "true",
                timeout=int(credentials.get("timeout", 30)),
            )
        else:
            self.imap_client = None

    # ── BasePort ──

    def get_ai_client(self) -> InboxAiClient | None:
        """Read-only inbox facade, only when IMAP is configured (a send-only relay has
        nothing to read). The raw SMTP/IMAP clients are never offered to an agent."""
        return InboxAiClient(self, IMAP_UID) if self.imap_client is not None else None

    def validate_credentials(self) -> bool:
        missing = self.manifest.auth.validate_credentials(self.credentials)
        return len(missing) == 0

    def test_connection(self) -> ConnectionTestResult:
        """Check SMTP, then IMAP when the inbox is on.

        A failure says which step broke (reaching the server, encryption, login) and what
        to change; `details` carries the same per protocol under stable `stage`/`code` keys.
        Sending is what the connection is for, so an IMAP failure is reported in the message
        without failing the test.
        """
        smtp = self._failure(self.client, "smtp") or self._sender_problem()
        if smtp:
            return ConnectionTestResult(success=False, message=f"SMTP: {smtp}", details={"smtp": smtp.as_details()})

        message, details = "SMTP: OK", {"smtp": {"ok": True}}
        if self.imap_client:
            imap = self._failure(self.imap_client, "imap")
            message += f" | IMAP: {imap or 'OK'}"
            details["imap"] = imap.as_details() if imap else {"ok": True}
        return ConnectionTestResult(success=True, message=message, details=details)

    def _sender_problem(self) -> ConnectionCheckError | None:
        """A login name that is not an address (Exchange: DOMAIN\\user) cannot double as the sender.

        Without 'From Email' the username is the sender, so every send would be refused
        although the login itself works. No username and no 'From Email' is left alone:
        such a relay gets its sender on each message.
        """
        sender = self.client.from_email
        if not sender or "@" in sender:
            return None
        return ConnectionCheckError(
            f"The login works, but there is no sender address: 'From Email' is empty and the username '{sender}' "
            "is not an email address.",
            protocol="smtp",
            stage="sender",
            code="sender_missing",
            host=self.client.host,
            port=self.client.port,
            hint="Fill in 'From Email' with the mailbox to send from.",
        )

    @staticmethod
    def _failure(client: SMTPClient | IMAPClient, protocol: str) -> ConnectionCheckError | None:
        """Run a client's `check()`: None when it passes, else why it did not."""
        try:
            client.check()
        except ConnectionCheckError as e:
            return e
        except Exception as e:  # check() describes what it raises; anything else is still reported, not raised
            return ConnectionCheckError(
                str(e) or type(e).__name__,
                protocol=protocol,
                stage="",
                code="failed",
                host=client.host,
                port=client.port,
            )
        return None

    # ── MessagingPort ──

    def send(self, message: OutboundMessage) -> DeliveryReport:
        """Submit to SMTP. SENT means server acceptance, not recipient delivery."""
        report_id = message.message_id
        report_extra = {}
        try:
            # message_id is the caller's correlation ID, not necessarily an RFC ID.
            rfc_message_id = resolve_message_id(message.extra.get("rfc_message_id", ""))
            report_extra["rfc_message_id"] = rfc_message_id
            report_id = report_id or rfc_message_id
            to_list = message.extra.get("to") or [message.to]
            cc = message.extra.get("cc", [])
            bcc = message.extra.get("bcc", [])

            # Preserve attachment metadata from the outbound DTO.
            attachments = []
            for att in message.attachments:
                attachments.append(
                    {
                        "filename": att.get("filename", "attachment"),
                        "content": att.get("content", b""),
                        "content_type": att.get("content_type", "application/octet-stream"),
                    }
                )

            fields = {
                "to": to_list,
                "subject": message.subject,
                "body": message.body,
                "html_body": message.html_body,
                "from_email": message.extra.get("from_email", ""),
                "from_name": message.extra.get("from_name", ""),
                "cc": cc,
                "bcc": bcc,
                "attachments": attachments or None,
                "message_id": rfc_message_id,
                "in_reply_to": message.reply_to,
                "references": message.extra.get("references"),
                "reply_to": message.extra.get("reply_to", ""),
            }
            if message.extra.get("sent_copy"):
                return self._send_with_copy(fields, report_id, report_extra)
            success = self.client.send_email(**fields)

            return DeliveryReport(
                message_id=report_id,
                status=DeliveryStatus.SENT if success else DeliveryStatus.FAILED,
                error="" if success else "SMTP submission failed",
                extra=report_extra,
            )
        except Exception as e:
            if message.extra.get("sent_copy"):
                report_extra["outcome"] = "failed"
            if isinstance(e, smtplib.SMTPRecipientsRefused):
                report_extra["refused_recipients"] = _refused(e.recipients)
            return DeliveryReport(
                message_id=report_id,
                status=DeliveryStatus.FAILED,
                error=str(e),
                extra=report_extra,
            )

    def _send_with_copy(self, fields: dict, report_id: str, extra: dict) -> DeliveryReport:
        """Send, keep a copy in Sent and report what happened to each.

        `outcome` is "sent", "partial" (some recipients refused), "failed" or "unknown" (the
        connection broke after the message was handed over, so it must not be sent again blindly).
        """
        message = self.client.build_message(**fields)
        sender = fields["from_email"] or self.client.from_email
        recipients = [*fields["to"], *(fields["cc"] or []), *(fields["bcc"] or [])]
        kept = message
        if fields["bcc"]:  # written before sending: a header that fails after it would report a sent email as failed
            kept = copy.deepcopy(message)
            kept["Bcc"] = ", ".join(fields["bcc"])
        result = self.client.submit(message, sender, recipients)
        outcome = result.status
        if result.refused:
            extra["refused_recipients"] = _refused(result.refused)
        if outcome == "unknown" and self.imap_client and is_in_sent(self.open_mailbox, extra["rfc_message_id"]):
            outcome, extra["sent_copy"] = "sent", "existing"
        elif outcome in ("sent", "partial"):
            extra["sent_copy"] = (
                keep_sent_copy(self.open_mailbox, kept, extra["rfc_message_id"]) if self.imap_client else "no_folder"
            )
        extra["outcome"] = outcome
        delivered = outcome in ("sent", "partial")
        return DeliveryReport(
            message_id=report_id,
            status=DeliveryStatus.SENT if delivered else DeliveryStatus.FAILED,
            error="" if delivered else result.error,
            extra=extra,
        )

    def send_bulk(self, messages: list[OutboundMessage]) -> list[DeliveryReport]:
        """Send multiple email messages in bulk (sequentially)."""
        reports = []
        for message in messages:
            report = self.send(message)
            reports.append(report)
        return reports

    # ── InboxCapability ──

    def _require_imap(self) -> IMAPClient:
        """Return the IMAP client or raise if inbox is not configured."""
        if self.imap_client is None:
            msg = "Inbox capabilities require IMAP credentials (imap_host)"
            raise classify_imap_error(ValueError(msg))
        return self.imap_client

    def fetch_messages(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        folder: str = "INBOX",
        limit: int = 50,
    ) -> list[EmailSummary]:
        """Fetch email summaries from a mailbox folder within a time window."""
        imap = self._require_imap()
        try:
            uids = imap.fetch_uids(since=since, until=until, folder=folder, limit=limit)
            if not uids:
                return []

            header_results = imap.fetch_headers(uids, folder=folder)
            return [
                headers_to_summary(uid, msg, flags, folder, has_attachments=has_att)
                for uid, msg, flags, has_att in header_results
            ]
        except Exception as e:
            raise classify_imap_error(e) from e

    def get_message(self, message_id: str, *, folder: str = "INBOX") -> EmailDetail:
        """Fetch the full structure of a single email."""
        imap = self._require_imap()
        try:
            msg = imap.fetch_message(message_id, folder=folder)
            return message_to_detail(message_id, msg, folder)
        except Exception as e:
            raise classify_imap_error(e) from e

    def download_attachment(
        self,
        message_id: str,
        attachment_id: str,
        *,
        folder: str = "INBOX",
    ) -> EmailAttachmentContent:
        """Download a single attachment from an email."""
        imap = self._require_imap()
        try:
            msg = imap.fetch_message(message_id, folder=folder)
            result = extract_attachment_content(message_id, attachment_id, msg)
            if result is None:
                msg_text = f"Attachment {attachment_id} not found in message {message_id}"
                raise ValueError(msg_text)
            return result
        except Exception as e:
            raise classify_imap_error(e) from e

    def delete_message(self, message_id: str, *, folder: str = "INBOX") -> None:
        """Delete a message from the mailbox (flag \\Deleted + expunge)."""
        imap = self._require_imap()
        try:
            imap.delete_uid(message_id, folder=folder)
        except Exception as e:
            raise classify_imap_error(e) from e

    def move_message(self, message_id: str, target_folder: str, *, folder: str = "INBOX") -> None:
        """Move a message to another folder."""
        imap = self._require_imap()
        try:
            imap.move_uid(message_id, target_folder, folder=folder)
        except Exception as e:
            raise classify_imap_error(e) from e

    def mark_read(self, message_id: str, *, read: bool = True, folder: str = "INBOX") -> None:
        """Mark a message as read (read=True) or unread (read=False)."""
        imap = self._require_imap()
        try:
            imap.set_seen(message_id, seen=read, folder=folder)
        except Exception as e:
            raise classify_imap_error(e) from e

    # ── LiveMailboxCapability ──

    def open_mailbox(self, *, timeout: int = 10) -> AbstractContextManager[LiveMailbox]:
        """Open one IMAP session for everything done inside the `with` block."""
        if self.imap_client is None:
            raise ConfigurationError("This connection only sends email: IMAP is off or has no host.")
        return open_live_mailbox(self.imap_client, timeout=timeout)
