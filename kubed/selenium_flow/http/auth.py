"""Who may come in: the server's token, and the doors that also take a JWT.

`authorized` checks the server's token for the routes that take nothing else:
the action endpoints and the secrets listing. The admin API and its event
stream ask `AdminDoor`: the token, or a JWT the admin UI signed in for with the
configured OIDC issuer, holding an admin role. `/mcp`'s verifiers are built here
too, and one `OidcVerifier` serves both doors.

`links.py` is the other half: a signed URL for something that cannot send a
header.
"""

from __future__ import annotations

import asyncio
import hmac
import inspect
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from kubed.mcp import Config
from kubed.mcp.auth import (
    AccessToken,
    AuthProvider,
    JWTVerifier,
    MultiAuth,
    Principal,
    TokenVerifier,
)
from starlette.requests import Request

from .. import config
from ..principal import ADMIN_SUBJECT, FROM_USERNAME, TOKEN, ours, roles_in

log = logging.getLogger(__name__)

BEARER = "bearer"


def presented(request: Request) -> str:
    """The credential this request is offering, as a bare string.

    Accepts ``Authorization: Bearer <token>`` and a bare ``Authorization:
    <token>``, which is what curl or an n8n credential field often sends.
    """
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == BEARER:
        return value.strip()
    return header.strip()


def authorized(request: Request, token: str | None) -> bool:
    """Whether ``request`` may proceed.

    No token configured is an open server, a supported deployment. The token
    is compared in constant time: ``==`` returns at the first differing byte,
    and its timing recovers a token a byte at a time.
    """
    if not token:
        return True
    return _same(presented(request), token)


def _same(given: str, token: str) -> bool:
    """Whether ``given`` is ``token``, in constant time. As bytes: a str
    compare_digest raises on non-ASCII, and a header arrives as latin-1."""
    return hmac.compare_digest(given.encode(), token.encode())


# ---- the MCP door: verifiers FastMCP runs on /mcp ----

# Clock skew the issuer and this server may disagree by, for `nbf`.
NBF_LEEWAY = 60

# The client id the server token reports as. Shown nowhere; FastMCP needs one.
CLIENT_ID = "selenium-flow"

# Seconds between JWKS fetch attempts. Without one, any bearer with an unknown
# kid is a GET to the issuer. Keycloak signs with a newly added key at once, so
# a rotation can cost up to one floor of refusals for the new kid.
JWKS_REFETCH_FLOOR = 60

# FastMCP 4.1 floors JWKS refreshes itself (`jwks_refresh_interval`), but fetches
# under a lock, unshielded: a first caller cancelled mid-fetch takes the fetch
# with it, and everyone waiting is refused for the whole interval. So that floor
# is set to 0 (its documented off) and `OidcVerifier._fetch_jwks` is the one
# floor. 4.0 has no such parameter, so it is passed only where it exists.
_TAKES_REFRESH_INTERVAL = (
    "jwks_refresh_interval" in inspect.signature(JWTVerifier.__init__).parameters
)


def _retrieve(fetch: asyncio.Future) -> None:
    """Read a fetch's exception, so one nobody awaited does not warn at GC."""
    if not fetch.cancelled():
        fetch.exception()


class PrincipalToken(AccessToken):
    """An access token that says who it is, so nothing re-reads its claims."""

    principal: Principal


class ServerTokenVerifier(TokenVerifier):
    """The server token on `/mcp`: the admin. Constant-time, unlike a dict lookup."""

    def __init__(self, token: str):
        super().__init__()
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if not _same(token, self._token):
            return None
        return PrincipalToken(
            token=token, client_id=CLIENT_ID, scopes=[], principal=TOKEN
        )


class OidcVerifier(JWTVerifier):
    """A JWT from the configured issuer: signature, iss, aud, exp, then a role.

    No routes: the gateway serves the protected-resource metadata and the issuer
    serves the rest. A missing role is a refusal like any other, so a 401.
    """

    def __init__(self, oidc: config.OidcSettings, *, http_client=None):
        # FastMCP's own floor off, so ours is the only one (see above).
        native = {"jwks_refresh_interval": 0} if _TAKES_REFRESH_INTERVAL else {}
        super().__init__(
            jwks_uri=oidc.jwks_uri,
            issuer=oidc.issuer,
            audience=oidc.audience,
            algorithm="RS256",
            http_client=http_client,
            **native,
        )
        self._roles = frozenset(oidc.roles)
        self._roles_claim = oidc.roles_claim
        self._floor = JWKS_REFETCH_FLOOR  # read once: the floor it was built with
        self._fetched_at: float | None = None
        self._last_fetch: asyncio.Future | None = None

    async def _fetch_jwks(self) -> dict[str, Any]:
        # JWTVerifier calls this on every cache miss and turns the ValueError
        # into a refusal. A burst awaits the one fetch in progress, and misses
        # inside the floor get its body back, so a valid token at cold start is
        # not refused. Shielded, so a caller's cancellation does not cancel the
        # fetch; kept, so a body its cancelled caller never cached still answers.
        fetch = self._last_fetch
        if fetch is not None and not fetch.done():
            return await asyncio.shield(fetch)
        now = time.monotonic()
        if self._fetched_at is not None and now - self._fetched_at < self._floor:
            if fetch and not fetch.cancelled() and fetch.exception() is None:
                return fetch.result()  # the floor's own body again: no GET
            raise ValueError(f"JWKS fetched under {self._floor}s ago")
        self._fetched_at = now
        self._last_fetch = fetch = asyncio.ensure_future(super()._fetch_jwks())
        fetch.add_done_callback(_retrieve)
        return await asyncio.shield(fetch)

    async def verify_jwt(self, token: str) -> PrincipalToken | None:
        """Signature, iss, aud, exp and nbf: everything but a role.

        The admin door asks this and applies its own roles; `/mcp` asks
        `verify_token`, which adds `oidc.roles`.
        """
        verified = await super().verify_token(token)
        if verified is None:
            return None
        claims = verified.claims
        # FastMCP checks `exp` only when present and never looks at `nbf`; a
        # token that never expires, or is not yet valid, is refused here.
        exp, nbf = claims.get("exp"), claims.get("nbf")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            _log_refusal("no numeric exp", claims)
            return None
        if nbf is not None and (
            isinstance(nbf, bool)
            or not isinstance(nbf, (int, float))
            or nbf > time.time() + NBF_LEEWAY
        ):
            _log_refusal("nbf not numeric or in the future", claims)
            return None
        if _reserved(claims.get("sub")):
            # It would be the token's, an anonymous caller's or a username's
            # subject, and pass the holder check on their sessions (WS-84).
            _log_refusal("sub is reserved", claims)
            return None
        principal = _principal(claims, self._roles_claim)
        if principal is None:
            # A session is held by its subject: a token with none is nobody's.
            _log_refusal("no sub or preferred_username", claims)
            return None
        return PrincipalToken(**verified.model_dump(), principal=principal)

    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await self.verify_jwt(token)
        if verified is None:
            return None
        if self._roles and not self._roles.intersection(verified.principal.roles):
            _log_refusal("no allowed role", verified.claims)
            return None
        return verified


def _reserved(sub) -> bool:
    """Whether a JWT's ``sub`` is a subject the server gives another caller, or
    kubed-mcp refuses: the token's, an anonymous caller's, or one made from a
    username (AUTH-57). A `default` is not: `principal.ours` maps it."""
    return isinstance(sub, str) and (
        sub in ("anonymous", ADMIN_SUBJECT) or sub.startswith(FROM_USERNAME)
    )


def _principal(claims: dict, roles_claim: str) -> Principal | None:
    """The principal a JWT's claims make, in selenium-flow's words: its `sub`,
    else `FROM_USERNAME` and its `preferred_username`, else None. The caller
    has refused a reserved `sub`."""
    sub = claims.get("sub")
    name = claims.get("preferred_username")
    if isinstance(sub, str) and sub:
        subject = sub
    elif isinstance(name, str) and name:
        subject = FROM_USERNAME + name
    else:
        return None
    return ours(
        Principal(
            "oidc",
            subject,
            name if isinstance(name, str) else None,
            roles_in(claims, roles_claim),
        )
    )


def _log_refusal(reason: str, claims: dict) -> None:
    # The subject only: FastMCP logs its own iss/aud refusals, and claims and
    # the token itself stay out of the log.
    log.info("JWT refused for sub %r: %s", claims.get("sub"), reason)


UNAUTHORIZED = "unauthorized"
NOT_ADMIN = "this sign-in does not hold an admin role"


class Refused(Exception):
    """The admin door's no: 401 for a credential it does not know, 403 for one it
    knows that is not enough."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


class AdminDoor:
    """Who may use the admin API and its event stream.

    The server token, as ever; and, when the admin UI signs in with OIDC
    (`oidc.client_id`), a JWT minted for that client holding one of
    `oidc.admin_roles`. The JWT check is `/mcp`'s own verifier minus its role,
    so `oidc.roles` does not apply here and one JWKS cache serves both.
    """

    def __init__(
        self,
        token: str | None,
        jwt: OidcVerifier | None = None,
        *,
        client_id: str | None = None,
        roles: Iterable[str] = (),
    ):
        self._token = token or None
        self._jwt = jwt
        self._client_id = client_id
        self._roles = frozenset(roles)

    async def admit(self, request: Request) -> Principal | None:
        """The admin this request is, None on an open server, or `Refused`."""
        if not self._token:
            return None
        bearer = presented(request)
        if _same(bearer, self._token):
            return TOKEN
        # No client to match is no JWT door: a JWT without `azp` must not match None.
        if self._jwt is None or not self._client_id or not bearer:
            raise Refused(401, UNAUTHORIZED)
        verified = await self._jwt.verify_jwt(bearer)
        if verified is None:
            raise Refused(401, UNAUTHORIZED)
        if verified.claims.get("azp") != self._client_id:
            _log_refusal("not the admin UI's client", verified.claims)
            raise Refused(401, UNAUTHORIZED)
        if not self._roles.intersection(verified.principal.roles):
            _log_refusal("no admin role", verified.claims)
            raise Refused(403, NOT_ADMIN)
        return verified.principal


@dataclass(frozen=True)
class Doors:
    """Both doors a server has, built from one verifier."""

    mcp: AuthProvider | None
    admin: AdminDoor


def doors(settings: Config, *, http_client=None) -> Doors:
    """`/mcp`'s verifiers and the admin door, sharing one `OidcVerifier`."""
    problem = config.oidc_problem(settings)
    if problem:
        raise config.ConfigError(problem)
    token = settings.auth.token.get_secret_value() if settings.auth.token else None
    if not token:
        return Doors(None, AdminDoor(None))
    server_token = ServerTokenVerifier(token)
    oidc = settings.oidc
    if not oidc.issuer:
        return Doors(server_token, AdminDoor(token))
    jwt = OidcVerifier(oidc, http_client=http_client)
    admin = AdminDoor(
        token,
        jwt if oidc.client_id else None,
        client_id=oidc.client_id,
        roles=oidc.admin_roles,
    )
    # The token first: a string compare, where a JWT costs a signature check.
    return Doors(MultiAuth(verifiers=[server_token, jwt]), admin)


def provider(settings: Config, *, http_client=None) -> AuthProvider | None:
    """What `/mcp` checks a bearer with: nothing, the token, or the token then a JWT."""
    return doors(settings, http_client=http_client).mcp
