import pytest

from bapp_connectors.providers.email.smtp.errors import MailSearchNotSupportedError

from .fake_imap import Folder
from .live_support import adapter_for, mail


def inbox_of(count):
    folder = Folder(uidvalidity=77)
    for number in range(1, count + 1):
        folder.add(mail(f"Email {number}", id=f"<{number}@example.test>").as_bytes())
    return folder


def uids(page):
    return [int(message.uid) for message in page.messages]


def test_newest_first_with_a_cursor(serve):
    with adapter_for(serve({"INBOX": inbox_of(120)})).open_mailbox() as box:
        first = box.page("INBOX")
        second = box.page("INBOX", before_uid=first.next_before_uid)
        third = box.page("INBOX", before_uid=second.next_before_uid)
    assert uids(first) == list(range(120, 70, -1))
    assert uids(second) == list(range(70, 20, -1))
    assert uids(third) == list(range(20, 0, -1))
    assert (first.uidvalidity, third.next_before_uid) == ("77", None)


def test_exactly_one_full_page_has_no_next(serve):
    with adapter_for(serve({"INBOX": inbox_of(50)})).open_mailbox() as box:
        assert box.page("INBOX").next_before_uid is None


def test_new_mail_between_pages_does_not_shift_the_next_page(serve):
    inbox = inbox_of(60)
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        first = box.page("INBOX")
        inbox.add(mail("Nou").as_bytes())
        assert uids(box.page("INBOX", before_uid=first.next_before_uid)) == list(range(10, 0, -1))


def test_limit_is_capped_at_50(serve):
    with adapter_for(serve({"INBOX": inbox_of(60)})).open_mailbox() as box:
        assert len(box.page("INBOX", limit=500).messages) == 50
        assert len(box.page("INBOX", limit=0).messages) == 1


def test_empty_folder(serve):
    with adapter_for(serve({"INBOX": Folder()})).open_mailbox() as box:
        assert box.page("INBOX").messages == []


def test_a_row_has_what_the_list_shows(serve):
    inbox = Folder()
    message = mail("Ofertă mănuși", id="<b@x>", sender='"Ionescu, Dan" <dan@client.test>', to="a@x.test, b@x.test",
                   reply_to_id="<a@x>", references="<root@x> <a@x>", Cc="c@x.test")
    message.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="o.pdf")
    inbox.add(message.as_bytes(), "\\Seen", "\\Flagged")
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        row = box.page("INBOX").messages[0]
    assert (row.subject, row.sender.name, row.sender.address) == ("Ofertă mănuși", "Ionescu, Dan", "dan@client.test")
    assert [a.address for a in row.to + row.cc] == ["a@x.test", "b@x.test", "c@x.test"]
    assert (row.rfc_message_id, row.in_reply_to, row.root_id) == ("<b@x>", "<a@x>", "<root@x>")
    assert row.is_read and row.is_flagged and row.has_attachments
    assert row.date.isoformat() == "2026-12-28T10:00:00+02:00"


def test_paperclip_for_inline_pdf_but_not_for_a_signature_image(serve):
    inbox = Folder()
    with_logo = mail("Logo")
    with_logo.set_content('<img src="cid:logo">', subtype="html")
    with_logo.add_related(b"png", maintype="image", subtype="png", cid="<logo>")
    with_pdf = mail("Pdf")
    with_pdf.add_attachment(b"%PDF", maintype="application", subtype="pdf", disposition="inline")
    for message in (mail("Simplu"), with_logo, with_pdf):
        inbox.add(message.as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        assert {m.subject: m.has_attachments for m in box.page("INBOX").messages} == {
            "Simplu": False, "Logo": False, "Pdf": True}


def test_deleted_messages_are_not_listed(serve):
    inbox = inbox_of(3)
    inbox.messages[1].flags.add("\\Deleted")
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        assert uids(box.page("INBOX")) == [3, 1]


def test_search_finds_text_with_diacritics(serve):
    inbox = inbox_of(3)
    inbox.add(mail("Ofertă mănuși").as_bytes())
    fake = serve({"INBOX": inbox})
    with adapter_for(fake).open_mailbox() as box:
        assert uids(box.page("INBOX", query="mănuși")) == [4]
    assert ("UID SEARCH", ["CHARSET", "UTF-8", "UNDELETED", "TEXT", "mănuși"]) in fake.commands


@pytest.mark.parametrize("query", ['a" ALL\r\nA1 LOGOUT', 'zăpadă" ALL\r\nA1 LOGOUT', "back\\slash", "{5}", "(x"])
def test_search_text_cannot_inject_a_command(serve, query):
    fake = serve({"INBOX": inbox_of(1)})
    with adapter_for(fake).open_mailbox() as box:
        assert box.page("INBOX", query=query).messages == []
        search = [args for verb, args in fake.commands if verb == "UID SEARCH"]
        assert len(search) == 1
        assert search[0][-1] == query.replace("\r\n", " ")
        assert fake.logouts == 0


def test_blank_search_is_the_whole_folder(serve):
    with adapter_for(serve({"INBOX": inbox_of(2)})).open_mailbox() as box:
        assert uids(box.page("INBOX", query="  \r\n")) == [2, 1]


def test_search_unsupported_charset_raises_mail_search_not_supported(serve):
    fake = serve({"INBOX": inbox_of(1)})
    fake.charsets = {"US-ASCII"}
    with adapter_for(fake).open_mailbox() as box, pytest.raises(MailSearchNotSupportedError):
        box.page("INBOX", query="mănuși")


def test_a_huge_folder_does_not_break_the_search(serve):
    inbox = Folder(extra_uids=list(range(1, 200_001)))
    inbox.add(mail("Ultimul").as_bytes())
    with adapter_for(serve({"INBOX": inbox})).open_mailbox() as box:
        page = box.page("INBOX")
    assert [m.subject for m in page.messages] == ["Ultimul"]
    assert page.next_before_uid == "199952"


def test_reading_never_marks_as_read(serve):
    fake = serve({"INBOX": inbox_of(2)})
    with adapter_for(fake).open_mailbox() as box:
        box.page("INBOX")
        box.page("INBOX", query="Email")
        box.conversation(["INBOX"], "<1@example.test>")
        box.find("INBOX", "<1@example.test>")
    assert not {"SELECT", "UID STORE"} & set(fake.verbs())
