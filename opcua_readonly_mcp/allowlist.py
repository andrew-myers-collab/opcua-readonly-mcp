"""Node ID parse, canonical form, and allow/deny match.

Canonical form is `nsu=<namespace uri>;<type>=<id>`. Patterns match the
canonical string with fnmatch.fnmatchcase. A caller node ID is never a
pattern, so a `*` in it is a literal character.
"""

import base64
import binascii
import re
import uuid
from dataclasses import dataclass
from fnmatch import fnmatchcase

from .config import ConfigError

NS0_URI = "http://opcfoundation.org/UA/"
MAX_ID_CHARS = 4096

_NODE_RE = re.compile(r"^(?:ns=(\d{1,5});|nsu=([^;]+);)?([isgb])=(.+)$", re.DOTALL)
_PATTERN_RE = re.compile(r"^nsu=([^;*?\[\]]+);([isgb])=(.+)$", re.DOTALL)


class BadNodeId(ValueError):
    """The text is not a valid node ID."""


@dataclass(frozen=True)
class NodeRef:
    """A node ID with a namespace index and a normalized identifier string."""
    ns: int
    idtype: str  # one of i, s, g, b
    ident: str


@dataclass(frozen=True)
class ParsedId:
    ns: int | None
    uri: str | None
    idtype: str
    ident: str


def _normalize(idtype, ident):
    if idtype == "i":
        if not ident.isdigit() or int(ident) > 0xFFFFFFFF:
            raise BadNodeId("numeric identifier must be 0..4294967295")
        return str(int(ident))
    if idtype == "g":
        try:
            return str(uuid.UUID(ident))
        except ValueError:
            raise BadNodeId("bad GUID identifier") from None
    if idtype == "b":
        try:
            return base64.b64encode(base64.b64decode(ident, validate=True)).decode("ascii")
        except (binascii.Error, ValueError):
            raise BadNodeId("bad base64 identifier") from None
    return ident


def parse(text):
    """Parse ns=, nsu=, or bare (namespace 0) node ID text. Raise BadNodeId."""
    if not isinstance(text, str) or not text or len(text) > MAX_ID_CHARS:
        raise BadNodeId("node ID must be a non-empty string")
    m = _NODE_RE.match(text)
    if not m:
        raise BadNodeId("node ID must look like ns=<n>;s=<id>, nsu=<uri>;s=<id>, or i=<n>")
    ns_text, uri, idtype, ident = m.groups()
    ns = int(ns_text) if ns_text is not None else (None if uri is not None else 0)
    return ParsedId(ns, uri, idtype, _normalize(idtype, ident))


class Policy:
    """Allow and deny patterns resolved against one server namespace array."""

    def __init__(self, allow, deny, namespaces):
        self.allow = list(allow)
        self.deny = list(deny)
        self.namespaces = list(namespaces)

    @classmethod
    def resolve(cls, settings, namespaces):
        """Check patterns and roots against the namespace array. Raise ConfigError."""
        for pattern in settings.allow + settings.deny:
            m = _PATTERN_RE.match(pattern)
            if not m:
                raise ConfigError("CFG002", f"bad pattern {pattern!r}: use nsu=<literal uri>;<type>=<pattern>")
            if m.group(1) not in namespaces:
                raise ConfigError("CFG003", f"namespace URI {m.group(1)!r} is not on the server")
        policy = cls(settings.allow, settings.deny, namespaces)
        for root in settings.roots:
            try:
                parsed = parse(root)
            except BadNodeId as exc:
                raise ConfigError("CFG002", f"bad root {root!r}: {exc}") from None
            if parsed.uri is not None and parsed.uri not in namespaces:
                raise ConfigError("CFG003", f"namespace URI {parsed.uri!r} is not on the server")
            ref = policy.to_ref(parsed)
            if ref is None:
                raise ConfigError("CFG002", f"bad root {root!r}: namespace index out of range")
            if not policy.allowed(ref):
                raise ConfigError("CFG005", f"root {root!r} is not allowed by the allowlist")
        return policy

    def to_ref(self, parsed):
        """Return a NodeRef, or None when the namespace is not on the server."""
        if parsed.uri is not None:
            if parsed.uri not in self.namespaces:
                return None
            return NodeRef(self.namespaces.index(parsed.uri), parsed.idtype, parsed.ident)
        if parsed.ns >= len(self.namespaces):
            return None
        return NodeRef(parsed.ns, parsed.idtype, parsed.ident)

    def lookup(self, text):
        """Parse caller text. Return NodeRef or None (unknown namespace). Raise BadNodeId."""
        return self.to_ref(parse(text))

    def canonical(self, ref):
        return f"nsu={self.namespaces[ref.ns]};{ref.idtype}={ref.ident}"

    def allowed(self, ref):
        """Deny wins over allow. Namespace 0 needs an explicit ns0 allow pattern."""
        if ref is None or ref.ns >= len(self.namespaces):
            return False
        name = self.canonical(ref)
        if any(fnmatchcase(name, p) for p in self.deny):
            return False
        # Pattern URIs are literal, so only a pattern that names the ns0 URI can match ns0.
        return any(fnmatchcase(name, p) for p in self.allow)

    def as_dict(self):
        return {"allow": list(self.allow), "deny": list(self.deny)}
