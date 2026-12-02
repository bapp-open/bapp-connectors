"""Testul de conexiune SMTP spune CE a esuat, nu doar „authentication failed".

`SMTPClient.test_auth()` prindea orice exceptie si intorcea False, iar adaptorul
raspundea „SMTP authentication failed" si pentru un nume de server gresit, si
pentru un port inchis in firewall, si pentru SSL pus pe un port de STARTTLS.
Cine completa formularul cauta o parola gresita cand, de fapt, portul 587 nu
raspundea deloc din afara.

Acum fiecare pas (conectare, STARTTLS, autentificare) are mesajul lui, cu
raspunsul serverului citat si cu un indiciu despre ce trebuie schimbat.
Niciun test nu atinge reteaua.
"""

from __future__ import annotations

import imaplib
import smtplib
import socket
import ssl
from unittest.mock import MagicMock, patch

import pytest

from bapp_connectors.providers.email.smtp.adapter import SMTPEmailAdapter
from bapp_connectors.providers.email.smtp.client import IMAPClient, SMTPClient

CLIENT = "bapp_connectors.providers.email.smtp.client"
# Bound before the `net` fixture replaces `imaplib.IMAP4` with a mock.
IMAP_ERROR = imaplib.IMAP4.error
CREDS = {
    "host": "mail.example.test",
    "port": "587",
    "username": "office@example.test",
    "password": "s3cret-pass",
    "imap_enabled": "false",
}


@pytest.fixture
def net():
    """smtplib/imaplib/socket as seen by the client module, all faked."""
    with (
        patch(f"{CLIENT}.smtplib.SMTP") as smtp,
        patch(f"{CLIENT}.smtplib.SMTP_SSL") as smtp_ssl,
        patch(f"{CLIENT}.imaplib.IMAP4") as imap,
        patch(f"{CLIENT}.imaplib.IMAP4_SSL") as imap_ssl,
        patch(f"{CLIENT}.socket.create_connection") as probe,
    ):
        probe.side_effect = TimeoutError("timed out")
        yield MagicMock(smtp=smtp, smtp_ssl=smtp_ssl, imap=imap, imap_ssl=imap_ssl, probe=probe)


def run(net, **overrides):
    return SMTPEmailAdapter({**CREDS, **overrides}).test_connection()


# ── Connecting ──


def test_closed_port_is_not_reported_as_a_wrong_password(net):
    net.smtp.side_effect = TimeoutError("timed out")

    result = run(net)

    assert not result.success
    assert "authentication" not in result.message.lower()
    assert "mail.example.test:587" in result.message
    assert "30 s" in result.message
    assert "firewall" in result.message
    assert result.details["smtp"]["stage"] == "connect"
    assert result.details["smtp"]["code"] == "connect_timeout"


def test_closed_port_says_when_the_other_submission_port_is_closed_too(net):
    net.smtp.side_effect = TimeoutError("timed out")

    result = run(net)

    assert [call.args[0] for call in net.probe.call_args_list] == [("mail.example.test", 465)]
    assert "465" in result.message
    assert "administrator" in result.message


def test_closed_port_points_to_the_submission_port_that_answers(net):
    net.smtp_ssl.side_effect = ConnectionRefusedError(111, "Connection refused")
    net.probe.side_effect = None

    result = run(net, port="465", use_ssl="true")

    assert not result.success
    assert result.details["smtp"]["code"] == "connect_refused"
    assert "mail.example.test:465" in result.message
    assert "Port 587" in result.message
    assert "'Use TLS' on" in result.message
    net.probe.return_value.close.assert_called_once()


def test_unknown_host_is_a_dns_problem(net):
    net.smtp.side_effect = socket.gaierror(-2, "Name or service not known")

    result = run(net, host="mial.example.test")

    assert not result.success
    assert result.details["smtp"]["code"] == "dns"
    assert "mial.example.test" in result.message
    assert "DNS" in result.message
    net.probe.assert_not_called()


def test_ssl_on_a_starttls_port(net):
    net.smtp_ssl.side_effect = ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1035)")

    result = run(net, use_ssl="true")

    assert not result.success
    assert result.details["smtp"]["code"] == "ssl_mismatch"
    assert "turn 'Use SSL' off" in result.message


def test_plain_connection_to_an_ssl_port(net):
    net.smtp.side_effect = smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out")

    result = run(net, port="465", use_tls="false")

    assert not result.success
    assert result.details["smtp"]["code"] == "no_greeting"
    assert "turn 'Use SSL' on" in result.message


def test_server_that_turns_the_client_away_is_quoted(net):
    net.smtp.side_effect = smtplib.SMTPConnectError(554, b"5.7.1 Service unavailable; client host blocked")

    result = run(net)

    assert result.details["smtp"]["code"] == "greeting_rejected"
    assert "554 5.7.1 Service unavailable; client host blocked" in result.message


def test_unreachable_network_keeps_the_system_error(net):
    net.smtp.side_effect = OSError(101, "Network is unreachable")

    result = run(net)

    assert result.details["smtp"]["code"] == "connect_failed"
    assert "Network is unreachable" in result.message


# ── STARTTLS ──


def test_starttls_not_offered(net):
    net.smtp.return_value.starttls.side_effect = smtplib.SMTPNotSupportedError(
        "STARTTLS extension not supported by server."
    )

    result = run(net)

    assert not result.success
    assert result.details["smtp"]["stage"] == "starttls"
    assert result.details["smtp"]["code"] == "starttls_unsupported"
    assert "does not offer STARTTLS" in result.message
    net.smtp.return_value.login.assert_not_called()


def test_broken_tls_negotiation(net):
    net.smtp.return_value.starttls.side_effect = ssl.SSLError(
        1, "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE] handshake failure"
    )

    result = run(net)

    assert result.details["smtp"]["code"] == "tls_failed"
    assert "SSLV3_ALERT_HANDSHAKE_FAILURE" in result.message


# ── Login ──


def test_rejected_password_quotes_the_server(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(
        535, b"5.7.3 Authentication unsuccessful [FR0P281CA0107.PROD.OUTLOOK.COM]"
    )

    result = run(net)

    assert not result.success
    assert result.details["smtp"]["stage"] == "auth"
    assert result.details["smtp"]["code"] == "auth_rejected"
    assert "rejected the username or password" in result.message
    assert "535 5.7.3 Authentication unsuccessful [FR0P281CA0107.PROD.OUTLOOK.COM]" in result.message
    assert result.details["smtp"]["server_response"].startswith("535 5.7.3")
    assert "shared mailbox" in result.message
    net.smtp.return_value.quit.assert_called_once()


def test_microsoft_365_with_smtp_auth_turned_off(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(
        535, b"5.7.139 Authentication unsuccessful, SmtpClientAuthentication is disabled for the Tenant."
    )

    result = run(net, host="smtp.office365.com")

    assert result.details["smtp"]["code"] == "auth_rejected"
    assert "Authenticated SMTP" in result.message


def test_account_that_needs_an_app_password(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(
        534, b"5.7.9 Application-specific password required. Learn more at\n5.7.9 https://support.example/x gsmtp"
    )

    result = run(net)

    assert "app password" in result.message
    assert "\n" not in result.message


def test_login_not_offered_before_encryption(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPNotSupportedError(
        "SMTP AUTH extension not supported by server."
    )

    result = run(net, use_tls="false")

    assert result.details["smtp"]["code"] == "auth_unsupported"
    assert "turn 'Use TLS' on" in result.message
    net.smtp.return_value.starttls.assert_not_called()


def test_login_not_offered_on_the_server_to_server_port(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPException("No suitable authentication method found.")

    result = run(net, port="25")

    assert result.details["smtp"]["code"] == "auth_unsupported"
    assert "587" in result.message


def test_the_password_never_reaches_the_message(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad credentials")

    result = run(net)

    assert CREDS["password"] not in result.message
    assert CREDS["password"] not in str(result.details)


def test_exchange_rejection_mentions_the_domain_login_form(net):
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.3 Authentication unsuccessful")

    result = run(net)

    assert "DOMAIN\\user" in result.message


# ── Sender ──


def test_a_login_name_that_is_not_an_address_needs_a_from_email(net):
    """Exchange local: se intra cu DOMENIU\\utilizator, iar fara From Email expeditorul ar fi chiar acel nume."""
    result = run(net, username="CORP\\office")

    assert not result.success
    assert result.details["smtp"]["stage"] == "sender"
    assert result.details["smtp"]["code"] == "sender_missing"
    assert "'From Email'" in result.message
    net.smtp.return_value.login.assert_called_once_with("CORP\\office", "s3cret-pass")


def test_a_login_name_that_is_not_an_address_works_with_a_from_email(net):
    result = run(net, username="CORP\\office", from_email="office@example.test")

    assert result.success
    assert result.message == "SMTP: OK"


def test_a_relay_without_login_or_sender_is_left_to_the_caller(net):
    """Fara utilizator si fara From Email expeditorul vine pe fiecare mesaj; testul nu are ce sa reproseze."""
    result = run(net, username="", password="")

    assert result.success
    net.smtp.return_value.login.assert_not_called()


# ── Success and IMAP ──


def test_success_logs_in_and_closes(net):
    result = run(net)

    assert result.success
    assert result.message == "SMTP: OK"
    assert result.details == {"smtp": {"ok": True}}
    net.smtp.assert_called_once_with("mail.example.test", 587, timeout=30)
    net.smtp.return_value.starttls.assert_called_once()
    net.smtp.return_value.login.assert_called_once_with("office@example.test", "s3cret-pass")
    net.smtp.return_value.quit.assert_called_once()
    net.probe.assert_not_called()


def test_imap_failure_is_described_and_smtp_success_stands(net):
    net.imap_ssl.side_effect = TimeoutError("timed out")

    result = run(net, imap_enabled="true")

    assert result.success
    assert result.message.startswith("SMTP: OK | IMAP: ")
    assert "mail.example.test:993" in result.message
    assert "turn 'IMAP (inbox)' off" in result.message
    assert result.details["smtp"] == {"ok": True}
    assert result.details["imap"]["code"] == "connect_timeout"


def test_imap_rejected_login_quotes_the_server(net):
    net.imap_ssl.return_value.login.side_effect = IMAP_ERROR(b"[AUTHENTICATIONFAILED] Invalid credentials")

    result = run(net, imap_enabled="true", imap_host="imap.example.test")

    assert result.success
    assert result.details["imap"]["stage"] == "auth"
    assert result.details["imap"]["code"] == "auth_rejected"
    assert "imap.example.test:993" in result.message
    assert "[AUTHENTICATIONFAILED] Invalid credentials" in result.message
    assert "b'" not in result.message


def test_imap_ok(net):
    result = run(net, imap_enabled="true")

    assert result.message == "SMTP: OK | IMAP: OK"
    assert result.details == {"smtp": {"ok": True}, "imap": {"ok": True}}
    net.imap_ssl.return_value.logout.assert_called_once()


# ── The boolean helpers keep their contract ──


def test_test_auth_still_answers_with_a_boolean(net):
    smtp = SMTPClient(host="mail.example.test", username="u", password="p")
    imap = IMAPClient(host="mail.example.test", username="u", password="p")
    assert smtp.test_auth() is True
    assert imap.test_auth() is True

    net.smtp.side_effect = TimeoutError("timed out")
    net.imap_ssl.side_effect = TimeoutError("timed out")
    assert smtp.test_auth() is False
    assert imap.test_auth() is False


def test_sending_still_raises_the_raw_transport_error(net):
    """Only the connection test rewords failures; `send_email` callers keep smtplib's own exceptions."""
    net.smtp.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad credentials")
    client = SMTPClient(host="mail.example.test", username="u", password="p")

    with pytest.raises(smtplib.SMTPAuthenticationError):
        client.send_email(to=["to@example.test"], subject="Hi", body="text")


def test_a_bug_in_the_check_is_reported_not_raised(net):
    adapter = SMTPEmailAdapter(dict(CREDS))
    with patch.object(adapter.client, "check", side_effect=RuntimeError("boom")):
        result = adapter.test_connection()

    assert not result.success
    assert result.message == "SMTP: boom"
    assert result.details["smtp"]["code"] == "failed"
