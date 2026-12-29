"""The whole live mailbox path against a real SMTP + IMAP server.

    docker compose -f docker-compose.test.yml up -d greenmail
    uv run --extra dev pytest tests/email/smtp/test_live_integration.py -m integration -v
"""

import contextlib
import imaplib
import socket
import uuid

import pytest

from bapp_connectors.core.dto import DeliveryStatus, MessageChannel, OutboundMessage
from bapp_connectors.providers.email.smtp.adapter import SMTPEmailAdapter

SMTP_PORT, IMAP_PORT = 13025, 13143


def _running() -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", IMAP_PORT), timeout=1):
        return True
    return False


pytestmark = [pytest.mark.integration, pytest.mark.skipif(not _running(), reason="greenmail is not running")]


def account(name):
    address = f"{name}@example.test"
    conn = imaplib.IMAP4("127.0.0.1", IMAP_PORT)
    conn.login(address, "secret")
    for folder in ("Sent", "Trash"):
        conn.create(folder)
    conn.logout()
    return SMTPEmailAdapter({
        "host": "127.0.0.1", "port": str(SMTP_PORT), "username": address, "password": "secret", "use_tls": "false",
        "imap_host": "127.0.0.1", "imap_port": str(IMAP_PORT), "imap_use_ssl": "false",
    })


def email_to(address, subject, **options):
    return OutboundMessage(channel=MessageChannel.EMAIL, to=address, subject=subject, body="Bună ziua, mănuși",
                           extra={"sent_copy": True, **options.pop("extra", {})}, **options)


def test_from_a_question_to_an_answer_and_to_the_trash():
    client, contact = account("client"), account("contact")
    token = uuid.uuid4().hex
    asked = client.send(email_to("contact@example.test", f"Ofertă {token}", attachments=[
        {"filename": "Listă.pdf", "content": b"%PDF-1", "content_type": "application/pdf"}]))
    assert (asked.status, asked.extra["outcome"], asked.extra["sent_copy"]) == (DeliveryStatus.SENT, "sent", "saved")
    root = asked.extra["rfc_message_id"]

    with contact.open_mailbox() as box:
        assert {"inbox", "sent", "trash"} <= {folder.role for folder in box.folders(with_unread=True)}
        row = next(m for m in box.page("INBOX", query=token).messages if m.rfc_message_id == root)
        assert row.subject == f"Ofertă {token}" and row.has_attachments and not row.is_read
        message = box.get("INBOX", row.uid)
        assert "mănuși" in message.text_body
        assert box.attachment("INBOX", row.uid, message.attachments[0].attachment_id).content == b"%PDF-1"
        assert not box.get("INBOX", row.uid).is_read
        box.set_seen("INBOX", row.uid, True)
        assert box.get("INBOX", row.uid).is_read

    answered = contact.send(email_to("client@example.test", f"Re: Ofertă {token}", reply_to=root))
    assert answered.extra["sent_copy"] == "saved"
    with contact.open_mailbox() as box:
        conversation = box.conversation(["INBOX", "Sent"], root)
        assert [m.folder for m in conversation] == ["INBOX", "Sent"]
        box.move("INBOX", row.uid, "Trash")
        assert box.find("INBOX", root) is None
        assert box.find("Trash", root)
