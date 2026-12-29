"""Shared builders for the live mailbox tests."""

from __future__ import annotations

from email.message import EmailMessage

from bapp_connectors.providers.email.smtp.adapter import SMTPEmailAdapter

from .fake_imap import PASSWORD, FakeIMAP


def adapter_for(fake: FakeIMAP, **credentials) -> SMTPEmailAdapter:
    return SMTPEmailAdapter({
        "host": "127.0.0.1", "port": "1", "username": "contact@example.test", "password": PASSWORD,
        "imap_host": "127.0.0.1", "imap_port": str(fake.port), "imap_use_ssl": "false", **credentials,
    })


def mail(subject="Salut", *, id="<1@example.test>", sender="Ana <ana@client.test>", to="contact@example.test",
         reply_to_id="", references="", text="Text", date="Mon, 28 Dec 2026 10:00:00 +0200", **headers) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"], msg["Date"] = subject, sender, to, date
    if id:
        msg["Message-ID"] = id
    if reply_to_id:
        msg["In-Reply-To"] = reply_to_id
    if references:
        msg["References"] = references
    for name, value in headers.items():
        msg[name.replace("_", "-")] = value
    msg.set_content(text)
    return msg
