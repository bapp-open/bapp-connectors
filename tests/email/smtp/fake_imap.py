"""An in-memory IMAP server on a real socket, so tests run the real imaplib.

Only what the live mailbox needs is implemented. `commands` holds every command as
(verb, arguments), so a test can check what was sent and not only what came back.
"""

from __future__ import annotations

import email
import re
import socketserver
import threading
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesHeaderParser

PASSWORD = "secret"
PRE_LOGIN = "IMAP4rev1 LITERAL+"  # like Dovecot: the full list comes only after login


@dataclass
class Message:
    uid: int
    raw: bytes
    flags: set[str] = field(default_factory=set)


@dataclass
class Folder:
    flags: str = "\\HasNoChildren"
    messages: list[Message] = field(default_factory=list)
    uidvalidity: int = 1
    extra_uids: list[int] = field(default_factory=list)  # found by SEARCH, without content

    def add(self, raw: bytes, *flags: str, uid: int | None = None) -> int:
        uid = uid or max([m.uid for m in self.messages] + self.extra_uids + [0]) + 1
        self.messages.append(Message(uid, raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"), set(flags)))
        return uid


class FakeIMAP:
    def __init__(self, folders: dict[str, Folder] | None = None, *, capabilities: str = "UIDPLUS MOVE",
                 namespace: str | None = None, delimiter: str = "/"):
        self.folders = folders if folders is not None else {"INBOX": Folder()}
        self.capabilities = capabilities + (" NAMESPACE" if namespace else "")
        self.namespace = namespace
        self.delimiter = delimiter
        self.commands: list[tuple[str, list[str]]] = []
        self.answers: dict[str, str] = {}  # verb -> tagged answer to give instead of doing it
        self.charsets = {"UTF-8", "US-ASCII"}
        self.logins = self.logouts = 0
        fake = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                Session(fake, self.rfile, self.wfile).run()

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()

    def verbs(self) -> list[str]:
        return [verb for verb, _ in self.commands]


def _tokens(parts: list[bytes]) -> list[str]:
    """Split a command into arguments; a literal is always one argument, a (list) stays whole."""
    out: list[str] = []
    for index, part in enumerate(parts):
        if index % 2:
            out.append(part.decode("utf-8", "replace"))
            continue
        text, pos = part.decode("utf-8", "replace"), 0
        while pos < len(text):
            char = text[pos]
            if char == " ":
                pos += 1
            elif char == '"':
                match = re.compile(r'"((?:[^"\\]|\\.)*)"').match(text, pos)
                out.append(re.sub(r"\\(.)", r"\1", match[1]))
                pos = match.end()
            elif char == "(":
                depth, end = 0, pos
                while True:
                    depth += {"(": 1, ")": -1}.get(text[end], 0)
                    end += 1
                    if not depth:
                        break
                out.append(text[pos:end])
                pos = end
            else:
                match = re.compile(r"[^ ]+").match(text, pos)
                out.append(match[0])
                pos = match.end()
    return out


def _quoted(value) -> str:
    return "NIL" if value is None else '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _structure(raw: bytes) -> str:
    return _bodystructure(email.message_from_bytes(raw))


def _bodystructure(part) -> str:
    if part.is_multipart() and part.get_content_maintype() == "multipart":
        return "(" + "".join(map(_bodystructure, part.get_payload())) + f' "{part.get_content_subtype()}" NIL NIL NIL)'
    name, disposition = part.get_param("name"), part.get_content_disposition()
    params = f'("name" {_quoted(name)})' if name else "NIL"
    filename = part.get_filename()
    if disposition:
        disposition = f'("{disposition}" ' + (f'("filename" {_quoted(filename)})' if filename else "NIL") + ")"
    return (f'("{part.get_content_maintype()}" "{part.get_content_subtype()}" {params} {_quoted(part["Content-ID"])} '
            f'NIL "7bit" 10 NIL {disposition or "NIL"} NIL NIL)')


class Session:
    def __init__(self, fake: FakeIMAP, rfile, wfile):
        self.fake, self.rfile, self.wfile = fake, rfile, wfile
        self.folder: Folder | None = None
        self.readonly = True

    def send(self, data: str | bytes):
        self.wfile.write((data.encode() if isinstance(data, str) else data) + b"\r\n")

    def run(self):
        self.send("* OK ready")
        while line := self.rfile.readline():
            parts = [line.rstrip(b"\r\n")]
            while match := re.search(rb"\{(\d+)\}$", parts[-1]):
                parts[-1] = parts[-1][: match.start()]
                self.send("+ go on")
                parts += [self.rfile.read(int(match[1])), self.rfile.readline().rstrip(b"\r\n")]
            tag, verb, *args = _tokens(parts)
            verb = verb.upper()
            if verb == "UID":
                verb = "UID " + args.pop(0).upper()
            self.fake.commands.append((verb, args))
            answer = self.fake.answers.get(verb) or getattr(self, verb.lower().replace(" ", "_"))(*args) or "OK done"
            self.send(f"{tag} {answer}")
            if verb == "LOGOUT":
                return

    # -- session --

    def capability(self):
        self.send(f"* CAPABILITY {PRE_LOGIN}" + (f" {self.fake.capabilities}" if self.fake.logins else ""))

    def login(self, _user, password):
        if password != PASSWORD:
            return "NO [AUTHENTICATIONFAILED] Invalid credentials"
        self.fake.logins += 1

    def logout(self):
        self.fake.logouts += 1  # before answering: the client goes on as soon as it reads the answer
        self.send("* BYE")

    def namespace(self):
        self.send(f"* NAMESPACE {self.fake.namespace}")

    # -- folders --

    def list(self, *_):
        for name, folder in self.fake.folders.items():
            self.send(f'* LIST ({folder.flags}) "{self.fake.delimiter}" {_quoted(name)}')

    def status(self, name, _items):
        folder = self.fake.folders[name]
        unseen = sum("\\Seen" not in message.flags for message in folder.messages)
        self.send(f"* STATUS {_quoted(name)} (UNSEEN {unseen})")

    def examine(self, name):
        return self.select(name, readonly=True)

    def select(self, name, readonly=False):
        if name not in self.fake.folders:
            return "NO no such mailbox"
        self.folder, self.readonly = self.fake.folders[name], readonly
        self.send(f"* {len(self.folder.messages)} EXISTS")
        self.send(f"* OK [UIDVALIDITY {self.folder.uidvalidity}] ok")
        return f"OK [{'READ-ONLY' if readonly else 'READ-WRITE'}] done"

    # -- messages --

    def uid_search(self, *args):
        args = list(args)
        if args[0].upper() == "CHARSET":
            if args[1] not in self.fake.charsets:
                return "NO [BADCHARSET (US-ASCII)] unsupported"
            args = args[2:]
        tests = []
        while args:
            tests.append(self._criterion(args))
        found = [m.uid for m in self.folder.messages if all(test(m) for test in tests)] + self.folder.extra_uids
        self.send("* SEARCH " + " ".join(map(str, sorted(found))))

    def _criterion(self, args):
        key = args.pop(0).upper()
        if key == "OR":
            left, right = self._criterion(args), self._criterion(args)
            return lambda m: left(m) or right(m)
        if key == "UNDELETED":
            return lambda m: "\\Deleted" not in m.flags
        if key == "HEADER":
            name, value = args.pop(0), args.pop(0)
            return lambda m: value.lower() in str(BytesHeaderParser().parsebytes(m.raw)[name] or "").lower()
        if key == "TEXT":
            value = args.pop(0).lower()
            return lambda m: value in self._text(m)
        raise AssertionError(f"unexpected search key {key}")

    @staticmethod
    def _text(message):
        parsed = email.message_from_bytes(message.raw, policy=policy.default)
        body = parsed.get_body(("plain", "html"))
        return f"{parsed['Subject']} {parsed['From']} {body.get_content() if body else ''}".lower()

    def _pick(self, uids):
        wanted = set(uids.split(","))
        return [(i, m) for i, m in enumerate(self.folder.messages, 1) if str(m.uid) in wanted]

    def uid_fetch(self, uids, items):
        for number, message in self._pick(uids):
            parsed = BytesHeaderParser().parsebytes(message.raw)
            out = [f"UID {message.uid}", f"FLAGS ({' '.join(sorted(message.flags))})"]
            if "RFC822.SIZE" in items:
                out.append(f"RFC822.SIZE {message.size if hasattr(message, 'size') else len(message.raw)}")
            if "BODYSTRUCTURE" in items:
                out.append(f"BODYSTRUCTURE {_structure(message.raw)}")
            line, literal = f"* {number} FETCH ({' '.join(out)}", None
            if fields := re.search(r"BODY\.PEEK\[(HEADER\.FIELDS \(([^)]*)\))\]", items):
                wanted = {name.lower() for name in fields[2].split()}
                head = "".join(f"{k}: {v}\r\n" for k, v in parsed.items() if k.lower() in wanted) + "\r\n"
                literal, line = head.encode("utf-8", "surrogateescape"), f"{line} BODY[{fields[1]}]"
            elif "BODY.PEEK[]" in items:
                literal, line = message.raw, f"{line} BODY[]"
            if literal is None:
                self.send(line + ")")
            else:
                self.send(f"{line} {{{len(literal)}}}".encode() + b"\r\n" + literal + b")")

    def uid_store(self, uids, op, flags):
        assert not self.readonly
        for _, message in self._pick(uids):
            names = set(flags.strip("()").split())
            message.flags = message.flags | names if op.startswith("+") else message.flags - names

    def uid_copy(self, uids, target):
        for _, message in self._pick(uids):
            self.fake.folders[target].add(message.raw, *message.flags)

    def uid_move(self, uids, target):
        self.uid_copy(uids, target)
        self.folder.messages = [m for m in self.folder.messages if str(m.uid) not in uids.split(",")]

    def uid_expunge(self, uids):
        self.folder.messages = [
            m for m in self.folder.messages if not ("\\Deleted" in m.flags and str(m.uid) in uids.split(","))
        ]

    def expunge(self):
        self.folder.messages = [m for m in self.folder.messages if "\\Deleted" not in m.flags]

    def append(self, name, *args):
        flags = args[0].strip("()").split() if args[0].startswith("(") else []
        self.fake.folders[name].add(args[-1].encode(), *flags)
