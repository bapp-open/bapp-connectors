"""Emails come from anybody: one of them must not take the mailbox down, stall it or leak."""

import smtplib
import time
import traceback

import pytest

from bapp_connectors.core.errors import ConnectorError
from bapp_connectors.providers.email.smtp.errors import IMAPFetchError, MailMessageNotFoundError

from .fake_imap import Folder, Session
from .live_support import adapter_for, mail

NESTED = b"(" * 600 + b")" * 600


def nested_multipart(depth):
    head = b"Subject: adanc\nMessage-ID: <h@x>\n"
    opening = b"".join(b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i) for i in range(depth))
    return head + opening + b"Content-Type: text/plain\n\nx\n"


HOSTILE = {
    "idna subject": b"Subject: =?idna?q?salut?=\nMessage-ID: <h@x>\n\nx",
    "idna sender": b"From: =?idna?q?salut?= <a@x.test>\nMessage-ID: <h@x>\n\nx",
    "undefined charset": b"Subject: =?undefined?q?x?=\nMessage-ID: <h@x>\n\nx",
    "nul in charset": b"Subject: =?a\x00b?q?x?=\nMessage-ID: <h@x>\n\nx",
    "nested comments": b"From: a@x.test " + NESTED[:900] + b"\n " + NESTED[900:] + b"\nMessage-ID: <h@x>\n\nx",
    "surrogate subject": b"Subject: =?utf-7?q?+2AA-?=\nMessage-ID: <h@x>\n\nx",
    "idna body": b"Message-ID: <h@x>\nContent-Type: text/plain; charset=idna\n\nx.\xff.y",
    "surrogate body": b"Message-ID: <h@x>\nContent-Type: text/plain; charset=utf-7\n\n+2AA-",
    "surrogate file name": (b"Message-ID: <h@x>\nContent-Type: application/pdf\n"
                            b"Content-Disposition: attachment; filename*=utf-7''%2B2AA-\n\nx"),
    "deep multipart": nested_multipart(1000),
}


@pytest.mark.parametrize("raw", HOSTILE.values(), ids=HOSTILE)
def test_a_hostile_email_spoils_neither_the_list_nor_the_session(serve, monkeypatch, raw):
    monkeypatch.setattr("tests.email.smtp.fake_imap._structure", lambda raw: '("text" "plain" NIL NIL)')
    inbox = Folder()
    for content in (mail("Bun", id="<b@x>").as_bytes(), raw):
        inbox.add(content)
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        page = box.page("INBOX")
        assert [m.uid for m in page.messages] == ["2", "1"]
        assert page.messages[1].subject == "Bun"
        page.model_dump_json()
        box.conversation(["INBOX"], "<h@x>")
        try:
            box.get("INBOX", "2").model_dump_json()
        except ConnectorError:
            pass
        assert box.get("INBOX", "1").subject == "Bun"


@pytest.mark.parametrize("structure", ["(" * 1500 + ")" * 1500, "(broken"])
def test_a_strange_structure_costs_only_the_paperclip(serve, monkeypatch, structure):
    monkeypatch.setattr("tests.email.smtp.fake_imap._structure", lambda raw: structure)
    inbox = Folder()
    inbox.add(mail("Ciudat").as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        assert [(m.subject, m.has_attachments) for m in box.page("INBOX").messages] == [("Ciudat", False)]


def test_a_structure_over_the_line_limit(serve, monkeypatch):
    monkeypatch.setattr("imaplib._MAXLINE", 20_000)
    monkeypatch.setattr("tests.email.smtp.fake_imap._structure", lambda raw: "(" + '("a" "b")' * 5_000 + ")")
    inbox = Folder()
    inbox.add(mail("Multe parti").as_bytes())
    fake = serve({"INBOX": inbox})
    with adapter_for(fake).open_mailbox() as box:
        assert [m.subject for m in box.page("INBOX").messages] == ["Multe parti"]
        assert box.get("INBOX", "1").subject == "Multe parti"


def test_many_pictures_in_a_big_text_open_quickly(serve):
    parts = b"".join(b"--b\nContent-Type: image/png\nContent-ID: <i%d>\n\nx\n" % i for i in range(400))
    raw = (b"Content-Type: multipart/related; boundary=b\n\n--b\nContent-Type: text/html\n\n" + b"%41 cid:i7 " * 90_000
           + b"\n" + parts + b"--b--\n")
    inbox = Folder()
    inbox.add(raw)
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        started = time.perf_counter()
        message = box.get("INBOX", "1")
        assert time.perf_counter() - started < 3
    assert [a.content_id for a in message.attachments if a.inline] == ["i7"]


def test_a_document_is_never_hidden_as_inline(serve):
    message = mail()
    message.set_content('<img src="cid:img10"><a href="cid:doc">x</a>', subtype="html")
    message.add_related(b"%PDF", maintype="application", subtype="pdf", cid="<doc>", filename="contract.pdf")
    message.add_related(b"png", maintype="image", subtype="png", cid="<img1>")
    inbox = Folder()
    inbox.add(message.as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        got = box.get("INBOX", "1")
    assert [a.inline for a in got.attachments] == [False, False] and got.has_attachments


@pytest.mark.parametrize(("header", "address"), [
    ("Pop, Ion <ion@x.test>", "ion@x.test"), ("sef@firma.test <evil@x.test>", "evil@x.test"),
    ('"Pop, Ion" <ion@x.test>', "ion@x.test"), ("ion@x.test", "ion@x.test"), ("ion@x.test (Ion)", "ion@x.test"),
])
def test_the_sender_is_the_real_address(serve, header, address):
    inbox = Folder()
    inbox.add(f"From: {header}\nSubject: x\n\nx".encode())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        sender = box.page("INBOX").messages[0].sender
    assert sender.address == address
    if "evil" in address:
        assert "sef@firma.test" in sender.name


def test_private_text_never_reaches_an_error(serve, monkeypatch):
    def lying_fetch(self, uids, items):
        self.wfile.write(b"* 1 FETCH (UID 1 FLAGS () BODY[HEADER] {3}\r\nabc)\r\nParola mea este 1234\r\n")

    inbox = Folder()
    inbox.add(mail().as_bytes())
    fake = serve({"INBOX": inbox})
    term = "salariu-ana"
    fake.answers["UID SEARCH"] = f"BAD Unknown argument {term}"
    with adapter_for(fake).open_mailbox() as box, pytest.raises(ConnectorError) as caught:
        box.page("INBOX", query=term)
    assert term not in "".join(traceback.format_exception(caught.value))
    del fake.answers["UID SEARCH"]
    monkeypatch.setattr(Session, "uid_fetch", lying_fetch)
    with adapter_for(fake).open_mailbox() as box, pytest.raises(ConnectorError) as caught:
        box.page("INBOX")
    assert "1234" not in "".join(traceback.format_exception(caught.value))


def test_one_folder_that_cannot_be_counted_does_not_hide_the_others(serve):
    fake = serve({"INBOX": Folder()})
    fake.answers["STATUS"] = "BAD internal"
    with adapter_for(fake).open_mailbox() as box:
        assert [f.unread for f in box.folders(with_unread=True)] == [None]


def test_read_only_folder_is_a_refusal_not_a_lost_connection(serve, monkeypatch):
    monkeypatch.setattr(Session, "select", lambda self, name: Session.examine(self, name))
    monkeypatch.setattr(Session, "examine", lambda self, name: "OK [READ-ONLY] done")
    inbox = Folder()
    inbox.add(mail().as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box, pytest.raises(IMAPFetchError):
        box.set_seen("INBOX", "1", True)


def test_a_uid_from_before_a_server_rebuild_touches_nothing(serve):
    boxes = {"INBOX": Folder(uidvalidity=2), "Trash": Folder()}
    uid = str(boxes["INBOX"].add(mail().as_bytes()))
    with adapter_for(serve(boxes)).open_mailbox() as box:
        for call in (lambda v: box.get("INBOX", uid, uidvalidity=v),
                     lambda v: box.attachment("INBOX", uid, "x", uidvalidity=v),
                     lambda v: box.set_seen("INBOX", uid, True, uidvalidity=v),
                     lambda v: box.move("INBOX", uid, "Trash", uidvalidity=v)):
            with pytest.raises(MailMessageNotFoundError):
                call("1")
        assert box.get("INBOX", uid, uidvalidity="2").is_read is False
        box.move("INBOX", uid, "Trash", uidvalidity="2")
    assert len(boxes["Trash"].messages) == 1


def test_unreadable_reply_after_the_text_is_unknown():
    from bapp_connectors.providers.email.smtp.client import _submit_status

    assert _submit_status(smtplib.SMTPDataError(-1, b"?")) == "unknown"
    assert _submit_status(smtplib.SMTPDataError(552, b"no")) == "failed"
