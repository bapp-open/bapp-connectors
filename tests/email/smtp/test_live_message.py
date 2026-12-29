from email.message import EmailMessage

import pytest

from bapp_connectors.providers.email.smtp.errors import IMAPFetchError, MailMessageNotFoundError, MailTooBigError

from .fake_imap import Folder
from .live_support import adapter_for, mail


def one(message, *flags):
    folder = Folder(uidvalidity=9)
    folder.add(message if isinstance(message, bytes) else message.as_bytes(), *flags)
    return {"INBOX": folder}


def read(serve, message):
    with adapter_for(serve(one(message))).open_mailbox() as box:
        return box.get("INBOX", "1")


def test_text_html_flags_and_reply_to(serve):
    message = mail("Ofertă", text="Bună ziua", references="<r@x> <p@x>", Reply_To="Birou <birou@client.test>",
                   Bcc="ascuns@x.test")
    message.add_alternative("<p>Bună ziua</p>", subtype="html")
    fake = serve(one(message, "\\Flagged"))
    with adapter_for(fake).open_mailbox() as box:
        got = box.get("INBOX", "1")
    assert (got.text_body.strip(), got.html_body.strip()) == ("Bună ziua", "<p>Bună ziua</p>")
    assert (got.is_read, got.is_flagged, got.uidvalidity, got.references) == (False, True, "9", ["<r@x>", "<p@x>"])
    assert (got.reply_to[0].address, got.bcc[0].address) == ("birou@client.test", "ascuns@x.test")
    assert got.attachments == [] and not got.has_attachments
    assert not {"SELECT", "UID STORE"} & set(fake.verbs())


def test_inline_pdf_and_parts_without_disposition_are_attachments(serve):
    message = mail()
    message.add_attachment(b"%PDF-1", maintype="application", subtype="pdf", disposition="inline")
    message.add_attachment(b"PK", maintype="application", subtype="zip", filename="Listă prețuri.zip")
    del message.get_payload()[2]["Content-Disposition"]
    message.get_payload()[2].set_param("name", "date.zip")
    got = read(serve, message)
    assert [(a.filename, a.content_type, a.size, a.inline) for a in got.attachments] == [
        ("attachment-2.pdf", "application/pdf", 6, False), ("date.zip", "application/zip", 2, False)]
    assert got.has_attachments


def test_cid_image_is_inline_with_its_content_id(serve):
    message = mail()
    message.set_content('<img src="cid:logo@x">', subtype="html")
    message.add_related(b"png", maintype="image", subtype="png", cid="<logo@x>")
    message.add_related(b"poza", maintype="image", subtype="png", cid="<nefolosit@x>")
    got = read(serve, message)
    assert [(a.content_id, a.inline) for a in got.attachments] == [("logo@x", True), ("nefolosit@x", False)]
    assert got.has_attachments


def test_text_around_an_attachment_is_all_shown(serve):
    message = mail(text="Înainte")
    message.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="a.pdf")
    after = EmailMessage()
    after.set_content("După")
    message.attach(after)
    got = read(serve, message)
    assert got.text_body.split() == ["Înainte", "După"]
    assert [a.filename for a in got.attachments] == ["a.pdf"]


def test_forwarded_eml_is_one_attachment_and_its_text_is_not_the_body(serve):
    inner = mail("Factura 12", text="TEXT DIN INTERIOR")
    inner.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="factura.pdf")
    message = mail(text="Vezi mai jos")
    message.add_attachment(inner)
    fake = serve(one(message))
    with adapter_for(fake).open_mailbox() as box:
        got = box.get("INBOX", "1")
        content = box.attachment("INBOX", "1", got.attachments[0].attachment_id)
    assert got.text_body.strip() == "Vezi mai jos"
    assert [(a.filename, a.content_type) for a in got.attachments] == [("Factura 12.eml", "message/rfc822")]
    assert b"TEXT DIN INTERIOR" in content.content


def test_a_message_that_is_only_a_pdf(serve):
    raw = b"Subject: Scan\nContent-Type: application/pdf; name=scan.pdf\nContent-Transfer-Encoding: base64\n\nJVBERg==\n"
    got = read(serve, raw)
    assert (got.text_body, got.html_body, [a.filename for a in got.attachments]) == ("", "", ["scan.pdf"])


def test_unknown_charset_and_broken_headers_still_open(serve):
    raw = (b"Subject: Ofert\xe3\nFrom: \xe3 <a@x.test>\nDate: azi\nContent-Type: text/plain; charset=cp-999\n\nBun\xe3\n")
    got = read(serve, raw)
    assert got.text_body.startswith("Bun") and got.sender.address == "a@x.test" and got.date is None


def test_file_names_cannot_carry_a_path(serve):
    message = mail()
    message.add_attachment(b"x", maintype="application", subtype="pdf", filename="../../etc/a.pdf")
    assert read(serve, message).attachments[0].filename == "a.pdf"


def test_attachment_content_matches_the_listed_id(serve):
    message = mail()
    for body in (b"unu", b"doi"):  # same name twice
        message.add_attachment(body, maintype="application", subtype="pdf", filename="a.pdf")
    with adapter_for(serve(one(message))).open_mailbox() as box:
        listed = box.get("INBOX", "1").attachments
        got = [box.attachment("INBOX", "1", a.attachment_id) for a in listed]
    assert [(a.content, a.filename, a.size) for a in got] == [(b"unu", "a.pdf", 3), (b"doi", "a.pdf", 3)]


def test_unknown_attachment_raises_not_found(serve):
    with adapter_for(serve(one(mail()))).open_mailbox() as box, pytest.raises(MailMessageNotFoundError):
        box.attachment("INBOX", "1", "nope")


@pytest.mark.parametrize("uid", ["2", "0", "1:*", "1,2", "x", ""])
def test_missing_or_malformed_uid_is_not_found(serve, uid):
    with adapter_for(serve(one(mail()))).open_mailbox() as box:
        for call in (lambda: box.get("INBOX", uid), lambda: box.set_seen("INBOX", uid, True)):
            with pytest.raises(MailMessageNotFoundError):
                call()


def test_message_over_40_mb_is_refused_before_download(serve):
    boxes = one(mail())
    boxes["INBOX"].messages[0].size = 40 * 1024 * 1024 + 1
    fake = serve(boxes)
    with adapter_for(fake).open_mailbox() as box, pytest.raises(MailTooBigError):
        box.get("INBOX", "1")
    assert not any("BODY" in " ".join(args) for _, args in fake.commands)


def test_set_seen_both_ways(serve):
    boxes = one(mail())
    with adapter_for(serve(boxes)).open_mailbox() as box:
        box.set_seen("INBOX", "1", True)
        assert box.get("INBOX", "1").is_read
        box.set_seen("INBOX", "1", False)
        assert not box.get("INBOX", "1").is_read


def test_set_seen_checks_the_server_answer(serve):
    fake = serve(one(mail()))
    fake.answers["UID STORE"] = "NO not allowed"
    with adapter_for(fake).open_mailbox() as box, pytest.raises(IMAPFetchError):
        box.set_seen("INBOX", "1", True)


def two_folders():
    inbox = Folder()
    inbox.add(mail("Unu").as_bytes())
    inbox.add(mail("Doi").as_bytes(), "\\Deleted")
    return {"INBOX": inbox, "Coș": Folder("\\Trash")}


@pytest.mark.parametrize(("capabilities", "verbs", "left"), [
    ("MOVE UIDPLUS", ["UID MOVE"], [2]),
    ("UIDPLUS", ["UID COPY", "UID STORE", "UID EXPUNGE"], [2]),
    ("", ["UID COPY", "UID STORE"], [1, 2]),
])
def test_move_never_removes_other_deleted_messages(serve, capabilities, verbs, left):
    boxes = two_folders()
    fake = serve(boxes, capabilities=capabilities)
    with adapter_for(fake).open_mailbox() as box:
        box.move("INBOX", "1", "Coș")
        assert box.page("INBOX").messages == []
        assert [m.subject for m in box.page("Coș").messages] == ["Unu"]
    assert [v for v in fake.verbs() if v in ("UID MOVE", "UID COPY", "UID STORE", "UID EXPUNGE", "EXPUNGE")] == verbs
    assert [m.uid for m in boxes["INBOX"].messages] == left


def test_failed_copy_never_deletes_the_original(serve):
    boxes = two_folders()
    fake = serve(boxes, capabilities="UIDPLUS")
    fake.answers["UID COPY"] = "NO over quota"
    with adapter_for(fake).open_mailbox() as box, pytest.raises(IMAPFetchError):
        box.move("INBOX", "1", "Coș")
    assert boxes["INBOX"].messages[0].flags == set()


def test_move_to_the_same_folder_does_nothing(serve):
    boxes = two_folders()
    with adapter_for(serve(boxes)).open_mailbox() as box:
        box.move("INBOX", "1", "INBOX")
    assert [m.uid for m in boxes["INBOX"].messages] == [1, 2]


def test_pictures_of_the_text_come_with_it_and_stay_out_of_logs(serve):
    message = mail()
    message.set_content('<img src="cid:logo">', subtype="html")
    message.add_related(b"\x89PNG-logo", maintype="image", subtype="png", cid="<logo>")
    message.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="a.pdf")
    inbox = Folder()
    inbox.add(message.as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        got = box.get("INBOX", "1")
    assert [(a.inline, a.content) for a in got.attachments] == [(True, b"\x89PNG-logo"), (False, b"")]
    assert "PNG-logo" not in repr(got)
    assert "content\":" not in got.model_dump_json()
