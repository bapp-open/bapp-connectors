"""
SMTP/IMAP-specific error mapping.

Maps SMTP and IMAP errors to framework error types.
"""

from __future__ import annotations

import imaplib
import re
import smtplib
import socket
import ssl
from typing import TYPE_CHECKING

from bapp_connectors.core.errors import (
    AuthenticationError,
    ConnectorError,
    PermanentProviderError,
    ProviderError,
    UnsupportedFeatureError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

# ── SMTP errors ──


class SMTPError(ProviderError):
    """Base SMTP error."""

    def __init__(self, message: str, smtp_code: int | None = None):
        super().__init__(message)
        self.smtp_code = smtp_code


class SMTPConnectionError(SMTPError):
    """Failed to connect to SMTP server."""

    retryable = True


class SMTPSendError(SMTPError):
    """Failed to send an email."""


def classify_smtp_error(exc: Exception) -> ConnectorError:
    """Map an SMTP exception to the appropriate framework error."""
    msg = str(exc)
    if "authentication" in msg.lower() or "login" in msg.lower() or "535" in msg:
        return AuthenticationError(f"SMTP authentication failed: {msg}")
    if "connection" in msg.lower() or "timed out" in msg.lower():
        return SMTPConnectionError(f"SMTP connection error: {msg}")
    return SMTPSendError(f"SMTP error: {msg}")


# ── IMAP errors ──


class IMAPError(ProviderError):
    """Base IMAP error."""


class IMAPConnectionError(IMAPError):
    """Failed to connect to IMAP server."""

    retryable = True


class IMAPFetchError(IMAPError):
    """Failed to fetch messages from IMAP server."""


def classify_imap_error(exc: Exception) -> ConnectorError:
    """Map an IMAP exception to the appropriate framework error."""
    msg = str(exc)
    if "authentication" in msg.lower() or "login" in msg.lower():
        return AuthenticationError(f"IMAP authentication failed: {msg}")
    if "connection" in msg.lower() or "timed out" in msg.lower():
        return IMAPConnectionError(f"IMAP connection error: {msg}")
    return IMAPFetchError(f"IMAP error: {msg}")


# ── Connection test: say which step failed and what to change ──

#: The ports mail clients submit on, with the form settings each one expects.
SUBMISSION_PORTS = {587: "'Use TLS' on and 'Use SSL' off", 465: "'Use SSL' on"}

# Bound here because `imaplib.IMAP4` is what tests replace; `abort` and `readonly` subclass it.
IMAP_PROTOCOL_ERROR = imaplib.IMAP4.error

_SEND_ONLY_HINT = "If this account only sends email, turn 'IMAP (inbox)' off."
_IMAP_ADDRESS_HINT = f"Check the IMAP host and port (usually 993 with SSL). {_SEND_ONLY_HINT}"


class ConnectionCheckError(ConnectorError):
    """Why a connection test failed, worded for the person filling in the form.

    ``str()`` is the text shown to that person: what failed, the server's own answer
    where there is one, and what to change. ``stage`` and ``code`` are stable
    identifiers a host application can branch on or translate.
    """

    def __init__(
        self,
        summary: str,
        *,
        protocol: str,
        stage: str,
        code: str,
        host: str,
        port: int,
        hint: str = "",
        server_response: str = "",
    ):
        super().__init__(f"{summary} {hint}".strip())
        self.summary = summary
        self.hint = hint
        self.protocol = protocol
        self.stage = stage
        self.code = code
        self.host = host
        self.port = port
        self.server_response = server_response

    def as_details(self) -> dict:
        """The failure as plain data, for `ConnectionTestResult.details`."""
        return {
            "ok": False,
            "stage": self.stage,
            "code": self.code,
            "host": self.host,
            "port": self.port,
            "summary": self.summary,
            "hint": self.hint,
            "server_response": self.server_response,
        }


def _server_text(value: object) -> str:
    """A server reply as one line of text (smtplib and imaplib hand them over as bytes)."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return " ".join(str(value).split())[:300]


def _ssl_reason(exc: BaseException) -> str:
    """OpenSSL's reason without the C source location it appends."""
    text = getattr(exc, "strerror", None) or str(exc)
    return re.sub(r"\s*\(_ssl\.c:\d+\)", "", _server_text(text))


def _unreachable(exc: BaseException, *, label: str, host: str, port: int, timeout: int) -> tuple[str, str] | None:
    """(code, summary) when `host:port` could not be reached at all, else None."""
    if isinstance(exc, socket.gaierror):
        return "dns", f"The {label} host '{host}' does not exist (DNS lookup failed)."
    if isinstance(exc, TimeoutError):
        return (
            "connect_timeout",
            f"No answer from {host}:{port} within {timeout} s: the port is closed or blocked by a firewall.",
        )
    if isinstance(exc, ConnectionRefusedError):
        return "connect_refused", f"{host}:{port} refused the connection: no mail service is listening on that port."
    return None


def _ports_hint(port: int, open_ports: list[int] | None) -> str:
    """What to try instead of a port that does not answer."""
    if open_ports:
        other = open_ports[0]
        return f"Port {other} on the same server does answer: it normally works with {SUBMISSION_PORTS[other]}."
    admin = "ask the mail server's administrator which host and port accept mail from outside their network"
    if open_ports is None:
        return f"The usual ports are 587 with 'Use TLS' and 465 with 'Use SSL'; otherwise {admin}."
    others = [str(p) for p in SUBMISSION_PORTS if p != port]
    tried = f"Port {others[0]} does" if len(others) == 1 else f"Ports {' and '.join(others)} do"
    return f"{tried} not answer either: {admin}."


def _auth_hint(response: str) -> str:
    """What a rejected login usually means, read from the server's status code."""
    text = response.lower()
    if "5.7.139" in text:
        return (
            "Microsoft 365 blocks SMTP login here: an administrator must turn on 'Authenticated SMTP' for the "
            "mailbox, and security defaults or MFA policies must allow it."
        )
    if "5.7.9" in text or "application-specific" in text or "app password" in text:
        return "This account needs an app password instead of its normal password."
    if "5.7.3" in text:
        return (
            "On Exchange and Microsoft 365 this usually means a wrong password or sign-in name (a local Exchange "
            "may expect DOMAIN\\user instead of the email address), an account that needs an app password, or a "
            "shared mailbox, which cannot sign in itself."
        )
    return (
        "Check the username (usually the full email address) and the password; accounts with two-step "
        "verification need an app password."
    )


def describe_smtp_failure(
    exc: BaseException,
    *,
    stage: str,
    host: str,
    port: int,
    use_ssl: bool,
    use_tls: bool,
    timeout: int,
    probe_ports: Callable[[], list[int]] | None = None,
) -> ConnectionCheckError:
    """Turn whatever `SMTPClient._connect` raised during `stage` into a ConnectionCheckError.

    `probe_ports` is called only when the port itself does not answer; it returns the
    other submission ports that do, so the message can point at the right one.
    """
    where = f"{host}:{port}"

    def failure(code: str, summary: str, hint: str = "", response: str = "") -> ConnectionCheckError:
        return ConnectionCheckError(
            summary, protocol="smtp", stage=stage, code=code, host=host, port=port, hint=hint, server_response=response
        )

    def reply() -> str:
        return f"{exc.smtp_code} {_server_text(exc.smtp_error)}"  # type: ignore[attr-defined]

    if stage == "connect":
        ssl_stalled = use_ssl and isinstance(exc, TimeoutError) and "handshake" in str(exc)
        if isinstance(exc, ssl.SSLError) or ssl_stalled:
            return failure(
                "ssl_mismatch",
                f"{where} did not answer with SSL ({_ssl_reason(exc)}).",
                "This port most likely expects STARTTLS: turn 'Use SSL' off and keep 'Use TLS' on.",
            )
        unreachable = _unreachable(exc, label="SMTP", host=host, port=port, timeout=timeout)
        if unreachable:
            code, summary = unreachable
            if code == "dns":
                return failure(code, summary, "Check the host name for typos.")
            return failure(code, summary, _ports_hint(port, probe_ports() if probe_ports else None))
        if isinstance(exc, smtplib.SMTPConnectError):
            return failure(
                "greeting_rejected",
                f"The server at {where} turned the connection away: {reply()}.",
                "Its administrator can tell why (address blocked, too many connections).",
                reply(),
            )
        if isinstance(exc, smtplib.SMTPServerDisconnected):
            return failure(
                "no_greeting",
                f"{where} accepted the connection but sent no SMTP greeting.",
                "Check that this is the mail server's SMTP port."
                if use_ssl
                else "If this is an SSL port (usually 465), turn 'Use SSL' on.",
            )
        if isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException):
            return failure("connect_failed", f"Could not reach {where}: {_server_text(exc.strerror or exc)}.")

    if stage == "starttls":
        if isinstance(exc, smtplib.SMTPNotSupportedError):
            return failure(
                "starttls_unsupported",
                f"The server at {where} does not offer STARTTLS.",
                "Use its SSL port (usually 465) with 'Use SSL' on; turn 'Use TLS' off only if the server has no "
                "encryption at all.",
            )
        if isinstance(exc, ssl.SSLError):
            return failure(
                "tls_failed",
                f"TLS negotiation with {where} failed ({_ssl_reason(exc)}).",
                "Try the SSL port (usually 465) with 'Use SSL' on, or ask the mail server's administrator.",
            )

    if stage == "auth":
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            return failure(
                "auth_rejected",
                f"The server at {where} rejected the username or password: {reply()}.",
                _auth_hint(reply()),
                reply(),
            )
        # smtplib raises these before sending anything: the server advertises no AUTH, or none it can use.
        refused_by_server = (smtplib.SMTPResponseException, smtplib.SMTPServerDisconnected)
        if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, refused_by_server):
            if not (use_ssl or use_tls):
                hint = (
                    "Most servers allow logging in only over an encrypted connection: turn 'Use TLS' on "
                    "(or 'Use SSL' for port 465)."
                )
            elif port == 25:
                hint = "Port 25 is normally for mail between servers: use the submission port, usually 587."
            else:
                hint = "Ask the mail server's administrator to allow authenticated sending (SMTP AUTH) on this port."
            return failure(
                "auth_unsupported", f"The server at {where} does not offer a login this connector can use.", hint
            )

    if isinstance(exc, smtplib.SMTPResponseException):
        return failure("server_error", f"The server at {where} answered with an error: {reply()}.", "", reply())
    step = {"connect": "connecting", "starttls": "starting TLS", "auth": "logging in"}.get(stage, stage)
    return failure(
        "failed", f"The connection to {where} failed while {step}: {_server_text(exc) or type(exc).__name__}."
    )


def describe_imap_failure(
    exc: BaseException,
    *,
    stage: str,
    host: str,
    port: int,
    use_ssl: bool,
    timeout: int,
) -> ConnectionCheckError:
    """Turn whatever `IMAPClient._connect` raised during `stage` into a ConnectionCheckError."""
    where = f"{host}:{port}"

    def failure(code: str, summary: str, hint: str = "", response: str = "") -> ConnectionCheckError:
        return ConnectionCheckError(
            summary, protocol="imap", stage=stage, code=code, host=host, port=port, hint=hint, server_response=response
        )

    def reply() -> str:
        return _server_text(exc.args[0] if exc.args else "")

    if stage == "connect":
        if isinstance(exc, ssl.SSLError):
            return failure(
                "ssl_mismatch",
                f"{where} did not answer with SSL ({_ssl_reason(exc)}).",
                f"Turn 'IMAP Use SSL' off if the server uses a port without SSL (usually 143). {_SEND_ONLY_HINT}",
            )
        unreachable = _unreachable(exc, label="IMAP", host=host, port=port, timeout=timeout)
        if unreachable:
            return failure(*unreachable, _IMAP_ADDRESS_HINT)
        if isinstance(exc, IMAP_PROTOCOL_ERROR):
            return failure(
                "no_greeting", f"{where} did not answer like an IMAP server ({reply()}).", _IMAP_ADDRESS_HINT
            )
        if isinstance(exc, OSError):
            return failure(
                "connect_failed", f"Could not reach {where}: {_server_text(exc.strerror or exc)}.", _IMAP_ADDRESS_HINT
            )

    if stage == "auth" and isinstance(exc, IMAP_PROTOCOL_ERROR):
        return failure(
            "auth_rejected",
            f"The IMAP server at {where} rejected the username or password: {reply()}.",
            "Check that IMAP access is turned on for the mailbox; accounts with two-step verification need an "
            "app password.",
            reply(),
        )

    step = {"connect": "connecting", "auth": "logging in"}.get(stage, stage)
    return failure(
        "failed", f"The connection to {where} failed while {step}: {_server_text(exc) or type(exc).__name__}."
    )


# ── Live mailbox ──


class MailFolderNotFoundError(PermanentProviderError):
    """The folder does not exist, or is not one of the account's own folders."""


class MailMessageNotFoundError(PermanentProviderError):
    """The message (or one of its attachments) is no longer in the folder."""


class MailTooBigError(PermanentProviderError):
    """The message is larger than a live read brings over."""


class MailSearchNotSupportedError(UnsupportedFeatureError):
    """The server cannot search for this text."""
