"""Who a verified caller is, in selenium-flow's words (AUTH-57).

The principal is kubed-mcp's `Principal`. Two kinds reach a caller, from the two
credentials `/mcp` accepts: the server token, which is the operator and so the
admin (`TOKEN`), and a JWT from the configured OIDC issuer, which is a subject.
Built by kubed-mcp's sign-in on `/mcp` (read by ``mcp/clients.py``) and by
the admin door in ``http/auth.py``, and carried on ``Caller``. A
principal decides two things only: the caller's own session, which a call that
names none acts in (`sessions.own_name`), and who holds a session, which no
other subject may use (`subject_of`, `Workspaces._holds`). `ours` is the one
place kubed-mcp's reading of a caller becomes selenium-flow's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from kubed.mcp.auth import Principal


def roles_in(claims: Mapping[str, Any], roles_claim: str) -> tuple[str, ...]:
    """The roles a token holds: ``roles_claim`` walked by dots, strings only.

    The one reading of the claim, shared by the role check and the principal so
    they cannot disagree. Anything that is not a list of strings holds none.
    """
    value: Any = claims
    for part in roles_claim.split("."):
        if not isinstance(value, Mapping):
            return ()
        value = value.get(part)
    if not isinstance(value, list):
        return ()
    return tuple(role for role in value if isinstance(role, str))


# The subject of the server token, and of a call that has no principal (a
# server with no token).
ADMIN_SUBJECT = "admin"
NO_SUBJECT = "default"
# What a JWT with no `sub` has in front of its `preferred_username` as a subject.
FROM_USERNAME = "preferred_username:"
# The subject kubed-mcp gives a caller on a server that checks none.
ANONYMOUS_SUBJECT = "anonymous"


# The subject of a JWT whose `sub` is `default`, so it is not no principal's.
OIDC_DEFAULT = f"oidc:{NO_SUBJECT}"

# The server token, on every door.
TOKEN: Principal = Principal("token", ADMIN_SUBJECT)


def ours(found: Principal | None) -> Principal | None:
    """``found`` as selenium-flow reads it: an anonymous caller is no principal
    (None), and a JWT whose `sub` is `default` is `OIDC_DEFAULT`, so it never
    shares the sessions of a call with no principal (WS-84). Anything else is
    returned as it is, and so is a principal already mapped."""
    if found is None or found.kind == "anonymous":
        return None
    if found.kind == "oidc" and found.subject == NO_SUBJECT:
        return replace(found, subject=OIDC_DEFAULT)
    return found


def subject_of(principal: Principal | None) -> str:
    """Who a call is, for deciding which session is whose.

    `NO_SUBJECT` for no principal, `ADMIN_SUBJECT` for the token, else the
    JWT's subject. An anonymous principal was not mapped by `ours`: it is
    refused, never read as `NO_SUBJECT`.
    """
    if principal is None:
        return NO_SUBJECT
    if principal.kind == "token":
        return ADMIN_SUBJECT
    if principal.kind == "anonymous":
        raise ValueError("an anonymous principal, not mapped by `ours`")
    return principal.subject


def status(principal: Principal | None) -> dict | None:
    """What `workspace://current` shows (AUTH-19). Roles are an input, not
    news."""
    if principal is None:
        return None
    if principal.kind == "token":
        return {"kind": "admin"}
    return {
        "kind": "oidc",
        "subject": subject_of(principal),
        "username": principal.username,
    }


def opener(principal: Principal | None) -> dict | None:
    """What a workspace keeps about who opened its browser (AUTH-20). Shown,
    never consulted."""
    if principal is None:
        return None
    kind = "admin" if principal.kind == "token" else "oidc"
    return {"kind": kind, "username": principal.username}
