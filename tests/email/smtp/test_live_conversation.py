import pytest

from bapp_connectors.providers.email.smtp.live_mappers import root_id

from .fake_imap import Folder
from .live_support import adapter_for, mail


@pytest.mark.parametrize(("own", "parent", "references", "expected"), [
    ("<c>", "<b>", ["<a>", "<b>"], "<a>"), ("<c>", "<b>", [], "<b>"), ("<c>", "", [], "<c>"), ("", "", [], ""),
])
def test_root_id_prefers_references_then_in_reply_to_then_own_id(own, parent, references, expected):
    assert root_id(own, parent, references) == expected


def folders():
    inbox, sent = Folder(), Folder("\\Sent")
    inbox.add(mail("Cerere", id="<a@x>", date="Mon, 28 Dec 2026 08:00:00 +0000").as_bytes())
    inbox.add(mail("Re: Cerere", id="<c@x>", reply_to_id="<b@x>", references="<a@x> <b@x>",
                   date="Mon, 28 Dec 2026 10:00:00 +0000").as_bytes())
    inbox.add(mail("Altceva", id="<z@x>").as_bytes())
    sent.add(mail("Re: Cerere", id="<b@x>", reply_to_id="<a@x>", date="Mon, 28 Dec 2026 11:00:00 +0200").as_bytes())
    return {"INBOX": inbox, "Sent": sent}


def test_conversation_joins_inbox_and_sent_oldest_first(serve):
    with adapter_for(serve(folders())).open_mailbox() as box:
        found = box.conversation(["INBOX", "Sent", "INBOX"], "<a@x>")
    assert [(m.folder, m.rfc_message_id) for m in found] == [("INBOX", "<a@x>"), ("Sent", "<b@x>"), ("INBOX", "<c@x>")]


def test_conversation_drops_messages_that_only_contain_the_id(serve):
    boxes = folders()
    boxes["INBOX"].add(mail("Capcană", id="<1.<a@x>>").as_bytes())
    boxes["INBOX"].add(mail("Alt fir care îl amintește", id="<q@x>", references="<other@x> <a@x>").as_bytes())
    with adapter_for(serve(boxes)).open_mailbox() as box:
        assert len(box.conversation(["INBOX"], "<a@x>")) == 2


def test_message_without_a_date_does_not_break_the_order(serve):
    boxes = folders()
    boxes["INBOX"].add(mail("Fără dată", id="<d@x>", reply_to_id="<a@x>", date="ieri").as_bytes())
    with adapter_for(serve(boxes)).open_mailbox() as box:
        assert len(box.conversation(["INBOX"], "<a@x>")) == 3


def test_find(serve):
    boxes = folders()
    boxes["INBOX"].add(mail("Capcană", id="<prefix.z@x>").as_bytes())
    with adapter_for(serve(boxes)).open_mailbox() as box:
        assert box.find("INBOX", "<z@x>") == "3"
        assert box.find("INBOX", "z@x>") is None


def test_find_returns_none_when_missing(serve):
    fake = serve(folders())
    with adapter_for(fake).open_mailbox() as box:
        assert box.find("INBOX", "<nu@x>") is None
        searches = fake.verbs().count("UID SEARCH")
        assert box.find("INBOX", "") is None
        assert box.conversation(["INBOX"], "") == []
    assert fake.verbs().count("UID SEARCH") == searches


def test_every_row_tells_the_uidvalidity_of_its_folder(serve):
    """Rows of a conversation come from several folders, so the page cannot tell it for all of them."""
    boxes = folders()
    boxes["Sent"].uidvalidity = 9
    with adapter_for(serve(boxes)).open_mailbox() as box:
        found = box.conversation(["INBOX", "Sent"], "<a@x>")
        page = box.page("Sent")
    assert {(m.folder, m.uidvalidity) for m in found} == {("INBOX", "1"), ("Sent", "9")}
    assert [m.uidvalidity for m in page.messages] == [page.uidvalidity] == ["9"]
