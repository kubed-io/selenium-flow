"""A session's key, and the name a caller's own session has.

A workspace holds an ordered list of sessions, each its own browser (WS-81).
The store keys a session's record by ``<workspace>/<name>``, ``default``
included, and a workspace's own record by its name. A name holds no ``/``
(``names.NAME``), so a session's key can never be a workspace's.
"""

from __future__ import annotations

import re

from kubed.mcp.auth import Principal

from ..names import valid_name
from ..principal import ADMIN_SUBJECT, NO_SUBJECT, subject_of

# The name of the session a caller with no principal (auth off, stdio) has as
# its own (WS-82). An ordinary name: it says nothing of a place in the list.
DEFAULT = "default"
# What `own_name` says when a JWT gives no name a session can have.
OWN_UNNAMED = (
    "your token gives no name a session can have: pass session=<name>, or pin "
    "one with Sf-Session or ?session="
)
# What a session's key joins its workspace and name with.
SEP = "/"
# Names that read a resource (`workspace://current`, `session://downloads`) or
# that a `session://` URI used to start with (`names.MOVED`), so a session
# called one would be unaddressable.
RESERVED = frozenset(
    {"current", "downloads", "console", "network", "files", "site-data"}
)


def key_of(workspace: str, name: str) -> str:
    """The store key of the session ``name`` in ``workspace``."""
    return f"{workspace}{SEP}{name}"


def split(key: str) -> tuple[str, str]:
    """``(workspace, name)`` of a key; a workspace's own is ``(key, "")``."""
    workspace, _, name = key.partition(SEP)
    return workspace, name


def logged(key: str) -> str:
    """How a log line names the key ``key``: its workspace, and that it is a
    session's, never the session's name, which may be a username or a token's
    subject (WS-82)."""
    workspace, name = split(key)
    return f"{workspace} (a session)" if name else workspace


# A `session://<name>…` URI: the name may be a username or a token's subject,
# so a log line, and an error text (which is logged), shows `session://…`. Left
# as is: a reserved word as written, lower-case and followed by `/`, `?`, `#`
# or the end (`session://downloads…` is the caller's own; the others are roots
# that moved, `names.MOVED`), since a session is named case-sensitively and
# `Downloads` or `downloads-2` is a name; and a placeholder an error text
# writes, `session://{name}` or `session://<session>`, which no name starts
# with.
_STOP = "/?#\\s'\"`"
_WORDS = "|".join(re.escape(word) for word in sorted(RESERVED))
SESSION_NAME = re.compile(
    rf"(?i:session)://(?![{{<])(?!(?:{_WORDS})(?![^{_STOP}]))[^{_STOP}]+"
)


def nameless(text: str) -> str:
    """``text`` with the name of any `session://<name>` URI in it masked."""
    return SESSION_NAME.sub("session://…", text)


def valid_session_name(name) -> str:
    """``name`` if it can name a session, else raise ``ValueError``."""
    text = valid_name(name, "session name")
    if text in RESERVED:
        raise ValueError(f"{text!r} cannot name a session: choose another name")
    return text


# What a session's state is read under: `workspace://<path>` the caller's own,
# `session://<name>/<path>` any session by name.
STATE = ("console", "network", "site-data")
DOWNLOADS = "downloads"


def pointer(acted: str, own: str, path: str) -> str:
    """Where ``path`` (``console/error``, ``network/3.7``, ``site-data``,
    ``downloads/a.pdf``) of the session ``acted`` is read by a caller whose own
    session is ``own``: ``workspace://<path>`` (``session://downloads…`` for
    downloads) when they are one, else ``session://<name>/<path>``."""
    if acted != own:
        return f"session://{split(acted)[1]}/{path}"
    downloads = path == DOWNLOADS or path.startswith(DOWNLOADS + "/")
    return f"session://{path}" if downloads else f"workspace://{path}"


def control_address(acted: str, own: str | None, *, wait: str | None = None) -> str:
    """Where the session ``acted``'s control is read by a caller whose own
    session is ``own`` (None: the caller's own): ``workspace://current/control``
    for its own, else ``session://<name>/control``; with ``?wait=`` when
    ``wait`` is given (LIVE-24, LIVE-26)."""
    query = f"?wait={wait}" if wait else ""
    if own is None or acted == own:
        return f"workspace://current/control{query}"
    return f"session://{split(acted)[1]}/control{query}"


def repointed(uri, acted: str, own: str):
    """``uri``, a pointer into the caller's own session's state, made to point
    into ``acted`` instead (`pointer`); anything else as it is."""
    if not isinstance(uri, str) or acted == own:
        return uri
    for root, roots in (("workspace://", STATE), ("session://", (DOWNLOADS,))):
        path = uri[len(root) :] if uri.startswith(root) else ""
        if path.partition("/")[0].partition("?")[0] in roots:
            return pointer(acted, own, path)
    return uri


def own_name(principal: Principal | None) -> str:
    """The name a caller's own session has when the call names none.

    `DEFAULT` for no principal and ``admin`` for the token. A JWT's is the
    first of its username and its subject that can name a session and is
    neither of those two, so a JWT never takes the token's or no principal's
    own session, else ``ValueError(OWN_UNNAMED)``."""
    if principal is None:
        return DEFAULT
    if principal.kind == "token":
        return ADMIN_SUBJECT
    for candidate in (principal.username, subject_of(principal)):
        try:
            text = valid_session_name(candidate)
        except ValueError:
            continue
        if text in (ADMIN_SUBJECT, NO_SUBJECT):
            continue
        return text
    raise ValueError(OWN_UNNAMED)
