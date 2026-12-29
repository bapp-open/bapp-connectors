"""`extra["sent_copy"]`: the copy in Sent, and what exactly happened to the email."""

import email
import smtplib
import ssl
from email import policy

import pytest

from bapp_connectors.core.dto import DeliveryStatus, MessageChannel, OutboundMessage

from .fake_imap import Folder
from .live_support import adapter_for

RFC_ID = "<send-1@example.test>"


class FakeSMTP:
    """Records what is handed over; `result` is raised or returned by sendmail."""

    result: object = {}
    login_error: Exception | None = None
    handed: list = []
    on_send = staticmethod(lambda raw: None)

    def __init__(self, *args, **kwargs): ...
    def starttls(self): ...
    def quit(self): ...

    def login(self, *args):
        if self.login_error:
            raise self.login_error

    def sendmail(self, sender, recipients, raw):
        raw = raw.encode() if isinstance(raw, str) else raw
        self.handed.append((sender, recipients, raw))
        self.on_send(raw)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def smtp(monkeypatch):
    fake = type("SMTP", (FakeSMTP,), {"handed": []})
    monkeypatch.setattr(smtplib, "SMTP", fake)
    monkeypatch.setattr("bapp_connectors.providers.email.smtp.sent_copy.WAIT_SECONDS", 0)
    return fake


@pytest.fixture
def boxes():
    return {"INBOX": Folder(), "Sent": Folder("\\Sent")}


def send(fake, *, credentials=None, **extra):
    return adapter_for(fake, **(credentials or {})).send(OutboundMessage(
        channel=MessageChannel.EMAIL, to="a@x.test", subject="Ofertă", body="Text ăîș",
        attachments=[{"filename": "a.pdf", "content": b"%PDF", "content_type": "application/pdf"}],
        extra={"rfc_message_id": RFC_ID, "cc": ["b@x.test"], "bcc": ["c@x.test"], "sent_copy": True, **extra},
    ))


def test_without_the_option_nothing_changes(serve, smtp, boxes):
    fake = serve(boxes)
    report = send(fake, sent_copy=False)
    assert (report.status, report.extra) == (DeliveryStatus.SENT, {"rfc_message_id": RFC_ID})
    assert fake.commands == [] and len(smtp.handed) == 1


def test_copy_has_the_same_message_id_and_content_and_is_read(serve, smtp, boxes):
    report = send(serve(boxes))
    assert (report.status, report.extra["outcome"], report.extra["sent_copy"]) == (DeliveryStatus.SENT, "sent", "saved")
    [copy] = boxes["Sent"].messages
    parsed = email.message_from_bytes(copy.raw, policy=policy.default)
    sent = email.message_from_bytes(smtp.handed[0][2], policy=policy.default)
    assert (parsed["Message-ID"], copy.flags) == (RFC_ID, {"\\Seen"})
    assert parsed.get_body().get_content() == sent.get_body().get_content()
    assert [a.get_content() for a in parsed.iter_attachments()] == [b"%PDF"]


def test_bcc_is_in_the_copy_and_not_in_what_recipients_get(serve, smtp, boxes):
    send(serve(boxes))
    assert smtp.handed[0][1] == ["a@x.test", "b@x.test", "c@x.test"]
    assert b"c@x.test" not in smtp.handed[0][2]
    assert email.message_from_bytes(boxes["Sent"].messages[0].raw)["Bcc"] == "c@x.test"


def test_copy_already_there_is_not_added_again(serve, smtp, boxes):
    smtp.on_send = staticmethod(lambda raw: boxes["Sent"].add(raw, "\\Seen") and None)
    assert send(serve(boxes)).extra["sent_copy"] == "existing"
    assert len(boxes["Sent"].messages) == 1


def test_a_server_that_saves_late_is_noticed(serve, smtp, boxes, monkeypatch):
    raw = []
    smtp.on_send = staticmethod(raw.append)
    monkeypatch.setattr("bapp_connectors.providers.email.smtp.sent_copy.time.sleep",
                        lambda seconds: boxes["Sent"].add(raw[0]))
    assert send(serve(boxes)).extra["sent_copy"] == "existing"
    assert len(boxes["Sent"].messages) == 1


@pytest.mark.parametrize("answer", ["NO over quota", "BAD no"])
def test_failed_append_is_still_sent(serve, smtp, boxes, answer):
    fake = serve(boxes)
    fake.answers["APPEND"] = answer
    report = send(fake)
    assert (report.status, report.extra["sent_copy"]) == (DeliveryStatus.SENT, "failed")


def test_no_sent_folder(serve, smtp):
    assert send(serve({"INBOX": Folder()})).extra["sent_copy"] == "no_folder"


def test_send_only_connection(serve, smtp, boxes):
    report = send(serve(boxes), credentials={"imap_enabled": "false"})
    assert (report.status, report.extra["sent_copy"]) == (DeliveryStatus.SENT, "no_folder")


REFUSED = {"b@x.test": (550, b"no such user")}


def test_one_refused_recipient_is_partial_and_keeps_the_copy(serve, smtp, boxes):
    smtp.result = REFUSED
    report = send(serve(boxes))
    assert (report.status, report.extra["outcome"], report.extra["sent_copy"]) == (
        DeliveryStatus.SENT, "partial", "saved")
    assert report.extra["refused_recipients"] == {"b@x.test": {"code": 550, "message": "no such user"}}


@pytest.mark.parametrize("error", [
    smtplib.SMTPRecipientsRefused(REFUSED), smtplib.SMTPSenderRefused(550, b"no", "x"),
    smtplib.SMTPDataError(552, b"too big"),
])
def test_all_refused_is_failed_without_a_copy(serve, smtp, boxes, error):
    smtp.result = error
    report = send(serve(boxes))
    assert (report.status, report.extra["outcome"]) == (DeliveryStatus.FAILED, "failed")
    assert boxes["Sent"].messages == [] and "sent_copy" not in report.extra


@pytest.mark.parametrize("error", [smtplib.SMTPServerDisconnected("gone"), TimeoutError("timed out")])
def test_connection_lost_during_data_is_unknown(serve, smtp, boxes, error):
    smtp.result = error
    report = send(serve(boxes))
    assert (report.status, report.extra["outcome"]) == (DeliveryStatus.FAILED, "unknown")
    assert boxes["Sent"].messages == [] and "sent_copy" not in report.extra


def test_lost_connection_but_found_in_sent_is_sent(serve, smtp, boxes):
    smtp.result = smtplib.SMTPServerDisconnected("gone")
    smtp.on_send = staticmethod(lambda raw: boxes["Sent"].add(raw) and None)
    report = send(serve(boxes))
    assert (report.status, report.error, report.extra["outcome"], report.extra["sent_copy"]) == (
        DeliveryStatus.SENT, "", "sent", "existing")


def test_login_or_connect_error_is_failed(serve, smtp, boxes):
    smtp.login_error = smtplib.SMTPAuthenticationError(535, b"bad")
    assert send(serve(boxes)).extra["outcome"] == "failed"
    smtp.login_error = TimeoutError("timed out")
    assert send(serve(boxes)).extra["outcome"] == "failed"
    assert smtp.handed == []


def test_invalid_header_is_failed_before_connecting(serve, smtp, boxes):
    report = send(serve(boxes), cc=["b@x.test\r\nBcc: z@x.test"])
    assert (report.status, report.extra["outcome"], smtp.handed) == (DeliveryStatus.FAILED, "failed", [])


def test_an_unexpected_error_after_sending_is_not_a_failed_send(serve, smtp, boxes, monkeypatch):
    monkeypatch.setattr("bapp_connectors.providers.email.smtp.live.ImapLiveMailbox.append",
                        lambda *args, **kwargs: 1 / 0)
    report = send(serve(boxes))
    assert (report.status, report.extra["outcome"], report.extra["sent_copy"]) == (
        DeliveryStatus.SENT, "sent", "failed")


def test_broken_tls_during_data_is_unknown(serve, smtp, boxes):
    smtp.result = ssl.SSLEOFError("EOF")
    assert send(serve(boxes)).extra["outcome"] == "unknown"


@pytest.mark.parametrize("sent_copy", [True, False])
def test_several_people_in_to(serve, smtp, boxes, sent_copy):
    send(serve(boxes), to=["a@x.test", "d@x.test"], sent_copy=sent_copy)
    _, recipients, raw = smtp.handed[0]
    assert recipients == ["a@x.test", "d@x.test", "b@x.test", "c@x.test"]
    assert email.message_from_bytes(raw)["To"] == "a@x.test, d@x.test"


def test_a_bcc_that_cannot_be_written_stops_before_sending(serve, smtp, boxes):
    report = send(serve(boxes), bcc=[" :"])
    assert (report.extra["outcome"], smtp.handed) == ("failed", [])
