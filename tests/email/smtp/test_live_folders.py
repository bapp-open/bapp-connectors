import pytest

from bapp_connectors.core.capabilities import LiveMailboxCapability
from bapp_connectors.core.errors import AuthenticationError, ConfigurationError
from bapp_connectors.providers.email.smtp.errors import MailFolderNotFound

from .fake_imap import FakeIMAP, Folder
from .live_support import adapter_for, mail


@pytest.fixture
def serve():
    started = []

    def start(folders, **options):
        started.append(FakeIMAP(folders, **options))
        return started[-1]

    yield start
    for fake in started:
        fake.close()


def listed(fake, **options):
    with adapter_for(fake).open_mailbox() as box:
        return box.folders(**options)


def roles(fake):
    return {folder.name: folder.role for folder in listed(fake)}


def test_roles_from_special_use_flags_win_over_names(serve):
    fake = serve({"INBOX": Folder(), "Sent": Folder(), "Elemente expediate": Folder("\\HasNoChildren \\Sent")})
    assert roles(fake) == {"INBOX": "inbox", "Sent": "", "Elemente expediate": "sent"}


@pytest.mark.parametrize(("name", "role"), [
    ("INBOX.Sent", "sent"), ("INBOX.Sent Items", "sent"), ("INBOX.Trimise", "sent"),
    ("INBOX.Co&Ahk- de gunoi", "trash"), ("INBOX.Trash", "trash"), ("INBOX.Deleted Items", "trash"),
    ("INBOX.Ciorne", "drafts"), ("INBOX.Drafts", "drafts"), ("INBOX.Junk Email", "junk"), ("INBOX.spam", "junk"),
    ("INBOX.Archive", "archive"), ("INBOX.Arhiv&AQM-", "archive"), ("INBOX.Clienti.Trimise", ""),
])
def test_roles_from_names_when_the_server_has_no_flags(serve, name, role):
    assert roles(serve({"INBOX": Folder(), name: Folder()}, delimiter="."))[name] == role


def test_label_is_decoded_from_modified_utf7(serve):
    folder = listed(serve({"INBOX": Folder(), "INBOX.Co&Ahk- &- altele": Folder()}, delimiter="."))[1]
    assert (folder.name, folder.label, folder.depth) == ("INBOX.Co&Ahk- &- altele", "Coș & altele", 0)


def test_depth_counts_parents(serve):
    folders = listed(serve({"INBOX": Folder(), "Clienti": Folder(), "Clienti/2026": Folder()}))
    assert [(f.label, f.depth) for f in folders] == [("INBOX", 0), ("Clienti", 0), ("2026", 1)]


def test_noselect_folders_are_left_out(serve):
    assert list(roles(serve({"INBOX": Folder(), "[Gmail]": Folder("\\Noselect")}))) == ["INBOX"]


SHARED = "Shared Folders/office@example.test/INBOX"


def test_other_users_and_shared_namespaces_are_left_out(serve):
    fake = serve({"INBOX": Folder(), "Comune": Folder(), "Comune/x": Folder(), "Altii/dan": Folder()},
                 namespace='(("" "/")) (("Altii/" "/")) (("Comune/" "/"))')
    assert list(roles(fake)) == ["INBOX"]


def test_shared_prefix_is_left_out_without_namespace_support(serve):
    fake = serve({"INBOX": Folder(), SHARED: Folder(), "Other Users/dan": Folder(), "Shared Folders 2": Folder()})
    assert list(roles(fake)) == ["INBOX", "Shared Folders 2"]


@pytest.mark.parametrize("name", [SHARED, "Nimic"])
def test_unknown_or_shared_folder_is_refused(serve, name):
    fake = serve({"INBOX": Folder(), SHARED: Folder()})
    with adapter_for(fake).open_mailbox() as box, pytest.raises(MailFolderNotFound):
        box.page(name)
    assert not {"SELECT", "EXAMINE"} & set(fake.verbs())


def test_unread_counts(serve):
    inbox = Folder()
    inbox.add(mail().as_bytes())
    inbox.add(mail().as_bytes(), "\\Seen")
    assert listed(serve({"INBOX": inbox}), with_unread=True)[0].unread == 1


def test_folder_with_role(serve):
    with adapter_for(serve({"INBOX": Folder(), "Trimise": Folder()})).open_mailbox() as box:
        assert box.folder_with_role("sent").name == "Trimise"
        assert box.folder_with_role("archive") is None


def test_one_login_for_all_commands(serve):
    fake = serve({"INBOX": Folder()})
    with adapter_for(fake).open_mailbox() as box:
        box.folders(with_unread=True)
        box.folders()
    assert (fake.logins, fake.logouts, fake.verbs().count("LIST")) == (1, 1, 1)


def test_session_closes_after_an_error(serve):
    fake = serve({"INBOX": Folder()})
    with pytest.raises(RuntimeError), adapter_for(fake).open_mailbox():
        raise RuntimeError
    assert fake.logouts == 1


def test_wrong_password_raises_authentication_error(serve):
    adapter = adapter_for(serve({"INBOX": Folder()}), password="wrong")
    with pytest.raises(AuthenticationError), adapter.open_mailbox():
        pass


def test_send_only_connection_has_no_mailbox(serve):
    adapter = adapter_for(serve({"INBOX": Folder()}), imap_enabled="false")
    with pytest.raises(ConfigurationError):
        adapter.open_mailbox()


def test_the_provider_declares_the_capability(serve):
    adapter = adapter_for(serve({}))
    assert isinstance(adapter, LiveMailboxCapability)
    assert LiveMailboxCapability in adapter.manifest.capabilities
