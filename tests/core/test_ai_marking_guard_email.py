"""Guard on the ``@ai_method`` markers of the email providers.

An agent reads a whole mailbox with the company's credentials, so only the inbox
facade (``providers/email/inbox_ai.py``) is offered, never the raw clients: the IMAP
client takes UID sets (``1:*``) and returns ``email.message.Message`` objects, the
Gmail client returns raw payloads and can trash/relabel. Reads must not consume:
IMAP selects read-only (no ``\\Seen``), nothing calls ``mark_read``. Attachments are
metadata only. Send-only providers (Mailchimp, SES) offer nothing.
"""

from __future__ import annotations

import inspect
from datetime import date, datetime
from unittest.mock import MagicMock

import pytest

from bapp_connectors.core.ai import ai_methods
from bapp_connectors.core.dto import EmailDetail, EmailSummary, ProviderMeta
from bapp_connectors.core.errors import ValidationError
from bapp_connectors.providers.email.inbox_ai import GMAIL_MESSAGE_ID, IMAP_UID, InboxAiClient
from tests.core import ai_guard

FAMILY = "email"
EMAIL_PROVIDERS = ai_guard.family_providers(FAMILY)

_INBOX_READS = {
    "list_messages",  # adapter.fetch_messages, limit capped at 50, DTOs without provider_meta
    "get_message",  # adapter.get_message, id checked against the provider format
}
REVIEWED_READ_METHODS: dict[str, set[str]] = {
    "gmail": set(_INBOX_READS),
    "smtp": set(_INBOX_READS),
}

REVIEWED_READ_EXTRA: dict[tuple[str, str], dict[str, str]] = {}

# Mailbox names: Gmail maps them to a label id sent in the query string; IMAP quotes them.
REVIEWED_FREE_TEXT: set[tuple[str, str, str]] = {
    (provider, method, "folder") for provider in REVIEWED_READ_METHODS for method in _INBOX_READS
}

NOT_MARKED: dict[str, str] = {
    "mailchimp": "send-only (transactional API); nothing to read",
    "ses": "send-only; nothing to read",
}


def test_every_email_provider_is_reviewed_or_not_marked():
    ai_guard.check_family_coverage(FAMILY, REVIEWED_READ_METHODS, NOT_MARKED)


_CHECKED = [p for p in EMAIL_PROVIDERS if p not in NOT_MARKED]


@pytest.mark.parametrize("check", ai_guard.GENERIC_CHECKS, ids=lambda c: c.__name__)
@pytest.mark.parametrize("provider", _CHECKED)
def test_email_marks(provider, check):
    kwargs = {"free_text": REVIEWED_FREE_TEXT} if check is ai_guard.check_free_text_reviewed else {}
    check(FAMILY, provider, REVIEWED_READ_METHODS, REVIEWED_READ_EXTRA, **kwargs)


@pytest.mark.parametrize("provider", _CHECKED)
def test_ai_client_is_the_inbox_facade(provider):
    assert ai_guard.client_cls(FAMILY, provider) is InboxAiClient


def test_facade_has_no_unmarked_public_method():
    public = {n for n, v in vars(InboxAiClient).items() if not n.startswith("_") and callable(v)}
    assert public == set(ai_methods(InboxAiClient)) == _INBOX_READS
    assert all(info.kind == "read" for info in ai_methods(InboxAiClient).values())


def test_smtp_without_imap_offers_nothing():
    from bapp_connectors.core.registry import registry

    manifest = registry.get_manifest(FAMILY, "smtp")
    creds = ai_guard._dummy_credentials(manifest) | {"imap_enabled": "false"}
    with ai_guard.no_network():
        adapter = registry.create_adapter(FAMILY, "smtp", credentials=creds)
    assert adapter.get_ai_client() is None


@pytest.mark.parametrize("provider", _CHECKED)
def test_no_read_takes_a_host_url_or_token(provider):
    blocked = {"url", "host", "base_url", "path", "fields", "access_token", "token", "fmt", "attachment_id"}
    for name, fn, _info in ai_guard.read_methods(FAMILY, provider):
        assert not set(inspect.signature(fn).parameters) & blocked, name


# ── facade behaviour ──


def _summary(**kw):
    return EmailSummary(message_id="7", provider_meta=ProviderMeta(provider="x", raw_payload={"a": 1}), **kw)


def test_list_messages_caps_limit_and_passes_window():
    inbox = MagicMock()
    inbox.fetch_messages.return_value = [_summary()]
    result = InboxAiClient(inbox, IMAP_UID).list_messages(
        folder=" Sent ", since=date(2026, 11, 1), until=date(2026, 11, 2), limit=500
    )
    inbox.fetch_messages.assert_called_once_with(
        since=datetime(2026, 11, 1), until=datetime(2026, 11, 2), folder="Sent", limit=50
    )
    assert result[0].provider_meta is None
    inbox.mark_read.assert_not_called()


@pytest.mark.parametrize("bad", ["1:*", "1,2", "0", "-1", "", "12345678901", "../x", "abc"])
def test_get_message_refuses_non_uid_on_imap(bad):
    inbox = MagicMock()
    with pytest.raises(ValidationError):
        InboxAiClient(inbox, IMAP_UID).get_message(bad)
    inbox.get_message.assert_not_called()


@pytest.mark.parametrize("bad", ["18c/../x", "abc?x=1", "zz", ""])
def test_get_message_refuses_non_hex_on_gmail(bad):
    inbox = MagicMock()
    with pytest.raises(ValidationError):
        InboxAiClient(inbox, GMAIL_MESSAGE_ID).get_message(bad)
    inbox.get_message.assert_not_called()


@pytest.mark.parametrize("bad", ["INBOX\r\nA1 DELETE x", "x" * 201])
def test_folder_refuses_control_chars_and_long_names(bad):
    inbox = MagicMock()
    with pytest.raises(ValidationError):
        InboxAiClient(inbox, IMAP_UID).list_messages(folder=bad)
    inbox.fetch_messages.assert_not_called()


def test_get_message_drops_html_when_text_exists_and_provider_meta():
    inbox = MagicMock()
    inbox.get_message.return_value = EmailDetail(
        message_id="18c2f", text_body="hi", html_body="<p>hi</p>", provider_meta=ProviderMeta(provider="x")
    )
    detail = InboxAiClient(inbox, GMAIL_MESSAGE_ID).get_message("18c2f", folder="INBOX")
    assert detail.html_body == "" and detail.text_body == "hi" and detail.provider_meta is None
    inbox.get_message.assert_called_once_with("18c2f", folder="INBOX")


def test_get_message_keeps_html_when_no_text():
    inbox = MagicMock()
    inbox.get_message.return_value = EmailDetail(message_id="5", html_body="<p>hi</p>")
    assert InboxAiClient(inbox, IMAP_UID).get_message("5").html_body == "<p>hi</p>"


def test_imap_reads_select_readonly():
    """The facade relies on the IMAP client never setting \\Seen while reading."""
    from bapp_connectors.providers.email.smtp import client as imap_module

    for name in ("fetch_uids", "fetch_headers", "fetch_message"):
        src = inspect.getsource(getattr(imap_module.IMAPClient, name))
        assert "readonly=True" in src and "store" not in src, name
