"""IMAP folder names: decoding, roles, and which folders belong to the account itself."""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from typing import TYPE_CHECKING

from bapp_connectors.core.dto import MailFolder

if TYPE_CHECKING:
    from bapp_connectors.core.dto import FolderRole

#: RFC 6154 special-use attributes.
_ROLE_BY_FLAG: dict[str, FolderRole] = {
    "\\sent": "sent",
    "\\drafts": "drafts",
    "\\trash": "trash",
    "\\junk": "junk",
    "\\archive": "archive",
}
#: Top-level names, lower case and without diacritics, for servers that send no attributes.
_ROLE_BY_NAME: dict[str, FolderRole] = {
    name: role
    for role, names in {
        "sent": ("sent", "sent items", "sent mail", "sent messages", "trimise", "elemente trimise", "mesaje trimise"),
        "drafts": ("drafts", "draft", "ciorne", "schite"),
        "trash": ("trash", "deleted", "deleted items", "deleted messages", "bin", "cos", "cos de gunoi", "gunoi",
                  "elemente sterse", "sterse"),
        "junk": ("junk", "junk email", "junk e-mail", "junk mail", "spam", "bulk mail"),
        "archive": ("archive", "archives", "arhiva"),
    }.items()
    for name in names
}
#: Where servers put other people's folders; used on top of what NAMESPACE says.
_FOREIGN_ROOTS = ("shared folders", "other users", "public folders", "#shared", "#public", "#users")

_LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\) (?P<delimiter>NIL|"(?:[^"\\]|\\.)*") (?P<name>.*)', re.DOTALL)
_NAMESPACE_TOKEN = re.compile(r'\(|\)|NIL|"((?:[^"\\]|\\.)*)"', re.IGNORECASE)


def decode_utf7(name: str) -> str:
    """Modified UTF-7 (RFC 3501 §5.1.3) to text; a name that is not valid stays as it is."""

    def decode(match: re.Match[str]) -> str:
        if not match[1]:
            return "&"
        encoded = match[1].replace(",", "/")
        return base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True).decode("utf-16-be")

    try:
        return re.sub(r"&([^-]*)-", decode, name)
    except (binascii.Error, ValueError):
        return name


def _unquote(value: bytes) -> str:
    if len(value) > 1 and value.startswith(b'"') and value.endswith(b'"'):
        value = re.sub(rb"\\(.)", rb"\1", value[1:-1])
    return value.decode("utf-8", errors="replace")


def parse_list(data: list) -> list[tuple[set[str], str, str]]:
    """(flags in lower case, delimiter, name) for each folder of a LIST answer."""
    found = []
    for item in data:
        literal = None
        if isinstance(item, tuple):  # a name sent as a literal
            item, literal = item
        match = _LIST_LINE.match(item or b"")
        if match is None:
            continue
        delimiter = "" if match["delimiter"].upper() == b"NIL" else _unquote(match["delimiter"])
        name = literal.decode("utf-8", errors="replace") if literal is not None else _unquote(match["name"])
        found.append(({flag.lower() for flag in match["flags"].decode("ascii", "replace").split()}, delimiter, name))
    return found


def parse_namespace(answer: str) -> tuple[list[str], list[str]]:
    """(the account's own prefixes, other people's and shared prefixes) from a NAMESPACE answer."""
    groups: list[list[str]] = []
    depth = 0
    expect_prefix = False
    for match in _NAMESPACE_TOKEN.finditer(answer):
        token = match[0]
        if token == "(":
            depth += 1
            if depth == 1:
                groups.append([])
            expect_prefix = depth == 2
        elif token == ")":
            depth -= 1
        elif depth == 0:  # NIL: no namespace of this kind
            groups.append([])
        elif expect_prefix:
            groups[-1].append(re.sub(r"\\(.)", r"\1", match[1] or ""))
            expect_prefix = False
    groups += [[]] * 3
    return groups[0], [prefix for prefix in groups[1] + groups[2] if prefix]


def _is_foreign(name: str, delimiter: str, prefixes: list[str]) -> bool:
    path = (name + delimiter).casefold()
    if any(path.startswith(prefix.casefold()) for prefix in prefixes):
        return True
    return bool(delimiter) and path.split(delimiter)[0] in _FOREIGN_ROOTS


def _plain(label: str) -> str:
    decomposed = unicodedata.normalize("NFKD", label)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold().strip()


def own_folders(listed: list[tuple[set[str], str, str]], foreign_prefixes: list[str]) -> list[MailFolder]:
    """The folders that can be opened and are the account's own, in the server's order."""
    folders: list[MailFolder] = []
    taken: set[str] = set()
    for flags, delimiter, name in listed:
        if flags & {"\\noselect", "\\nonexistent"} or _is_foreign(name, delimiter, foreign_prefixes):
            continue
        is_inbox = name.upper() == "INBOX"
        parts = name.split(delimiter) if delimiter else [name]
        if len(parts) > 1 and parts[0].upper() == "INBOX":
            parts = parts[1:]  # many servers keep every folder under INBOX
        role = "inbox" if is_inbox else next((_ROLE_BY_FLAG[flag] for flag in sorted(flags) if flag in _ROLE_BY_FLAG), "")
        if role in taken:
            role = ""
        taken.add(role)
        folders.append(MailFolder(name=name, label=decode_utf7(parts[-1]), role=role, depth=len(parts) - 1))
    for index, folder in enumerate(folders):
        role = _ROLE_BY_NAME.get(_plain(folder.label), "") if not folder.role and not folder.depth else ""
        if role and role not in taken:
            taken.add(role)
            folders[index] = folder.model_copy(update={"role": role})
    return folders
