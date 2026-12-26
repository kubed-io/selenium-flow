"""Auth on both doors.

A token protects the MCP transport, the HTTP endpoints and the admin API alike,
while /health stays open so a kubelet can probe a pod that has no credentials.

This is the unit-level home for the credential check itself. That the endpoints
are actually wired to it is covered once, end to end, in test_routes.py — the
question there is whether the route is guarded, not how the comparison works.
"""

import asyncio
import gc
import logging
import secrets
import time

import pytest
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from starlette.requests import Request

from kubed.selenium_flow.config import AuthSettings, ConfigError
from kubed.selenium_flow.http import auth
from kubed.selenium_flow.principal import TOKEN as TOKEN_PRINCIPAL

from .conftest import TOKEN, configured
from .jwks import AUDIENCE

pytestmark = pytest.mark.unit


def _request(headers: dict) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw})


@pytest.mark.parametrize(
    "header",
    [
        f"Bearer {TOKEN}",
        # Some clients cannot express a scheme; the token alone is honoured.
        TOKEN,
        # Scheme matching is case-insensitive, per RFC 7235.
        f"bearer {TOKEN}",
    ],
)
def test_the_token_is_accepted_however_it_is_presented(header):
    assert auth.authorized(_request({"Authorization": header}), TOKEN)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic " + TOKEN},
        {"Authorization": "Bearer"},
        {"Authorization": ""},
        # A prefix of the real token must not pass — the check compares the
        # whole value, and this is the case a timing attack would be building
        # towards one byte at a time.
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
    ],
)
def test_everything_else_is_rejected(headers):
    assert not auth.authorized(_request(headers), TOKEN)


def test_a_non_ascii_bearer_is_refused_not_raised():
    """Starlette decodes headers as latin-1; a str compare_digest raises on that."""
    assert auth.authorized(_request({"Authorization": "Bearer tökén"}), TOKEN) is False


def test_no_token_configured_means_the_server_is_open():
    """A tokenless deployment is supported — a private network, or a sidecar.

    So this fails open by design, and the tokenless case is the one that must
    not accidentally start rejecting: `docker compose up` runs this way.
    """
    assert auth.authorized(_request({}), None)
    assert auth.authorized(_request({"Authorization": "Bearer anything"}), "")


# ---- the MCP door -------------------------------------------------------------


async def test_the_server_token_verifier_accepts_only_the_exact_token():
    verifier = auth.ServerTokenVerifier(TOKEN)
    token = await verifier.verify_token(TOKEN)
    assert token.principal == TOKEN_PRINCIPAL and token.client_id == auth.CLIENT_ID
    for wrong in ("", TOKEN[:-1], TOKEN + "x", "Bearer " + TOKEN, "tökén"):
        assert await verifier.verify_token(wrong) is None


async def test_a_good_jwt_becomes_an_oidc_principal(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    token = await verifier.verify_token(issuer.mint())
    assert token.principal.kind == "oidc"
    assert (token.principal.subject, token.principal.username) == ("6b0f", "drk")


@pytest.mark.parametrize(
    "overrides",
    [
        {"audience": "https://other.example.com"},
        {"issuer": "https://auth.example.com/realms/other"},
        {"expires_in_seconds": -60},
        {"claims": {"roles": ["viewer"]}},
        {"claims": {"roles": "mcp"}},
    ],
    ids=["audience", "issuer", "expired", "no-role", "roles-not-a-list"],
)
async def test_a_bad_jwt_is_refused(issuer, overrides):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    assert await verifier.verify_token(issuer.mint(**overrides)) is None


async def test_a_jwt_signed_by_another_key_is_refused(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    assert await verifier.verify_token(issuer.mint(keys=RSAKeyPair.generate())) is None


async def test_no_roles_configured_checks_none(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN, roles=()).oidc)
    assert await verifier.verify_token(issuer.mint(claims={"roles": []})) is not None


def _raw(issuer, **claims):
    base = {"sub": "6b0f", "iss": issuer.issuer, "aud": AUDIENCE, "roles": ["mcp"]}
    return issuer.mint_raw(base | claims)


async def test_a_jwt_valid_since_a_moment_ago_is_accepted(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    now = int(time.time())
    token = _raw(issuer, exp=now + 300, nbf=now - 5)
    assert await verifier.verify_token(token) is not None


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        (lambda now: {}, "exp"),
        # An hour ahead: past NBF_LEEWAY's minute, so a leeway grown to an hour fails.
        (lambda now: {"exp": now + 7200, "nbf": now + 3600}, "nbf"),
        (lambda now: {"exp": 2**40, "roles": ["viewer"]}, "role"),
    ],
    ids=["no-exp", "not-yet-valid", "no-role"],
)
async def test_our_refusals_are_logged_with_the_subject(issuer, caplog, claims, reason):
    """FastMCP logs its own iss/aud refusals; ours would otherwise be silent.

    FastMCP 4.2.1 refuses a future ``nbf`` itself, and logs it, before ours
    runs; ours stays for an older FastMCP. Either way the refusal is logged once.
    """
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    token = _raw(issuer, **claims(int(time.time())))
    fastmcp_log = logging.getLogger("fastmcp")
    fastmcp_log.addHandler(caplog.handler)
    try:
        with (
            caplog.at_level(logging.INFO, logger=auth.__name__),
            caplog.at_level(logging.INFO, logger="fastmcp"),
        ):
            assert await verifier.verify_token(token) is None
    finally:
        fastmcp_log.removeHandler(caplog.handler)
    ours = [r for r in caplog.records if r.name == auth.__name__]
    theirs = [
        r
        for r in caplog.records
        if r.name.startswith("fastmcp") and "rejected" in r.getMessage()
    ]
    if reason == "nbf" and not ours:
        [record] = theirs
        assert "nbf" in record.getMessage()
    else:
        [record] = ours
        assert reason in record.getMessage() and "6b0f" in record.getMessage()
    assert record.levelno == logging.INFO
    assert token not in caplog.text and issuer.issuer not in caplog.text


async def test_an_unreachable_jwks_refuses_without_raising(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    token = issuer.mint()
    issuer.close()
    assert await verifier.verify_token(token) is None


def _unknown_kid(issuer) -> str:
    return issuer.mint(kid=secrets.token_hex(8))


async def test_unknown_kids_fetch_the_jwks_once_per_floor(issuer, monkeypatch):
    """Any bearer reaches the verifier on any path, so a new kid must not mean a GET."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    tokens = [_unknown_kid(issuer) for _ in range(8)]
    # Concurrent, as a burst arrives: they share one fetch.
    results = await asyncio.gather(*(verifier.verify_token(t) for t in tokens))
    assert results == [None] * 8 and issuer.fetches == 1
    # The one fetch cached the real key, so a good token is unaffected.
    assert await verifier.verify_token(issuer.mint()) is not None
    # And the next unknown kid, inside the floor, is refused without one.
    assert await verifier.verify_token(_unknown_kid(issuer)) is None
    assert issuer.fetches == 1
    # Past the floor, a miss fetches again: the floor is the only thing holding it.
    monkeypatch.setattr(auth, "JWKS_REFETCH_FLOOR", 0)
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    for fetches in (2, 3):
        assert await verifier.verify_token(_unknown_kid(issuer)) is None
        assert issuer.fetches == fetches


async def test_a_cold_start_burst_waits_for_one_fetch(issuer):
    """A client's first connect is a burst: valid tokens wait for the fetch, not a 401."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    valid = [issuer.mint() for _ in range(5)]
    unknown = [_unknown_kid(issuer) for _ in range(5)]
    burst = [t for pair in zip(unknown, valid, strict=True) for t in pair]
    results = await asyncio.gather(*(verifier.verify_token(t) for t in burst))
    assert [r is not None for r in results] == [False, True] * 5
    assert issuer.fetches == 1


async def test_a_cancelled_first_caller_does_not_cost_the_rest_the_fetch(issuer):
    """The caller that started the fetch may go; the ones waiting on it still get it."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    issuer.gate.clear()
    try:
        first = asyncio.ensure_future(verifier.verify_token(issuer.mint()))
        while issuer.fetches == 0:
            await asyncio.sleep(0.01)
        rest = [
            asyncio.ensure_future(verifier.verify_token(issuer.mint()))
            for _ in range(4)
        ]
        await asyncio.sleep(0.05)
        first.cancel()
        await asyncio.sleep(0.05)
    finally:
        issuer.gate.set()
    results = await asyncio.gather(*rest)
    assert all(r is not None for r in results) and issuer.fetches == 1
    assert first.cancelled()


async def test_a_fetch_whose_caller_gave_up_still_serves_the_floor(issuer):
    """A client times out mid-fetch and retries: the GET it started answers the retry."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    issuer.gate.clear()
    try:
        first = asyncio.ensure_future(verifier.verify_token(issuer.mint()))
        while issuer.fetches == 0:
            await asyncio.sleep(0.01)
        first.cancel()
    finally:
        issuer.gate.set()
    # The shield kept the GET alive; nothing has cached what it brought back.
    await asyncio.wait([verifier._last_fetch])
    assert await verifier.verify_token(issuer.mint()) is not None
    assert issuer.fetches == 1


async def test_a_caller_cancelled_as_its_fetch_lands_does_not_cost_the_rest(issuer):
    """The tightest gap: done, and its caller cancelled, before that caller resumes.

    On 4.1 the waiters queue on FastMCP's lock rather than on the fetch, so the
    first of them arrives after the fetch is over, inside the floor.
    """
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    issuer.gate.clear()
    try:
        first = asyncio.ensure_future(verifier.verify_token(issuer.mint()))
        while issuer.fetches == 0:
            await asyncio.sleep(0.01)
        rest = [
            asyncio.ensure_future(verifier.verify_token(issuer.mint()))
            for _ in range(4)
        ]
        await asyncio.sleep(0.05)
        # Runs as the fetch completes, before `first` is woken with its result.
        verifier._last_fetch.add_done_callback(lambda _: first.cancel())
    finally:
        issuer.gate.set()
    results = await asyncio.gather(*rest)
    assert all(r is not None for r in results) and issuer.fetches == 1
    assert first.cancelled()


async def test_a_failed_shared_fetch_reaches_every_waiter(issuer, caplog):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    issuer.down = True
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        tokens = [issuer.mint() for _ in range(5)]
        results = await asyncio.gather(*(verifier.verify_token(t) for t in tokens))
        gc.collect()
        await asyncio.sleep(0)
    assert results == [None] * 5 and issuer.fetches == 1
    assert "never retrieved" not in caplog.text


async def test_a_failed_fetch_holds_the_floor_too(issuer):
    """A down issuer is not hammered: the attempt counts, not the success."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    issuer.down = True
    assert await verifier.verify_token(issuer.mint()) is None
    issuer.down = False
    assert await verifier.verify_token(issuer.mint()) is None
    assert issuer.fetches == 1


def test_the_provider_per_configuration(issuer):
    assert auth.provider(configured()) is None
    assert isinstance(
        auth.provider(configured(auth={"token": TOKEN})), auth.ServerTokenVerifier
    )
    both = auth.provider(issuer.settings(TOKEN))
    assert [type(v) for v in both.verifiers] == [
        auth.ServerTokenVerifier,
        auth.OidcVerifier,
    ]
    # No OAuth routes: the gateway and the issuer own discovery.
    assert both.get_routes("/mcp") == []


def test_the_provider_refuses_oidc_without_the_token(issuer):
    settings = issuer.settings(TOKEN).model_copy(update={"auth": AuthSettings()})
    with pytest.raises(ConfigError, match=r"auth\.token"):
        auth.provider(settings)


def test_a_token_turns_on_the_mcp_verifier(server):
    assert isinstance(server.mcp.server.auth, auth.ServerTokenVerifier)


def test_no_token_leaves_the_server_open(open_server):
    """`docker compose up` runs without a token on purpose."""
    assert open_server.mcp.server.auth is None
    assert open_server.auth_token is None


async def test_verify_jwt_checks_everything_but_the_role(issuer):
    """The admin door applies its own roles; `oidc.roles` is `/mcp`'s gate."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)  # roles: mcp
    admin_only = issuer.mint(claims={"roles": ["admin"]})
    assert await verifier.verify_token(admin_only) is None
    verified = await verifier.verify_jwt(admin_only)
    assert verified.principal.roles == ("admin",)
    assert verified.principal.username == "drk"


@pytest.mark.parametrize(
    "overrides",
    [
        {"audience": "https://other.example.com"},
        {"issuer": "https://auth.example.com/realms/other"},
        {"expires_in_seconds": -60},
    ],
    ids=["audience", "issuer", "expired"],
)
async def test_verify_jwt_still_refuses_a_bad_jwt(issuer, overrides):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    assert await verifier.verify_jwt(issuer.mint(**overrides)) is None


async def test_verify_jwt_still_refuses_a_jwt_without_exp(issuer):
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    assert await verifier.verify_jwt(_raw(issuer)) is None


def _bearer(value: str) -> Request:
    return _request({"Authorization": f"Bearer {value}"})


def _admin_door(issuer):
    return auth.doors(issuer.settings(TOKEN, admin_roles=("admin",))).admin


async def test_the_admin_door_on_an_open_server_admits_everyone():
    assert await auth.AdminDoor(None).admit(_request({})) is None


async def test_the_admin_door_admits_the_token_as_the_admin():
    assert await auth.AdminDoor(TOKEN).admit(_bearer(TOKEN)) == TOKEN_PRINCIPAL


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
async def test_the_admin_door_refuses_an_unknown_credential_with_a_401(headers):
    with pytest.raises(auth.Refused) as refused:
        await auth.AdminDoor(TOKEN).admit(_request(headers))
    assert (refused.value.status, refused.value.reason) == (401, "unauthorized")


async def test_an_admin_ui_jwt_holding_an_admin_role_is_the_admin(issuer):
    """No `mcp` role needed: `oidc.roles` is `/mcp`'s gate, not this one's."""
    principal = await _admin_door(issuer).admit(_bearer(issuer.mint_admin()))
    assert (principal.kind, principal.username) == ("oidc", "drk")


async def test_an_admin_ui_jwt_whose_sub_is_default_is_oidc_default(issuer):
    bearer = _bearer(issuer.mint_admin(claims={"sub": "default"}))
    principal = await _admin_door(issuer).admit(bearer)
    assert principal.subject == "oidc:default"


async def test_another_clients_jwt_is_a_401(issuer, caplog):
    """Claude Code's token may hold `admin` too; it was not minted for this UI."""
    bearer = issuer.mint_admin(azp="claude-code")
    with (
        caplog.at_level(logging.INFO, logger=auth.__name__),
        pytest.raises(auth.Refused) as refused,
    ):
        await _admin_door(issuer).admit(_bearer(bearer))
    assert refused.value.status == 401
    assert "not the admin UI's client" in caplog.text
    assert bearer not in caplog.text


async def test_an_admin_ui_jwt_without_an_admin_role_is_a_403(issuer):
    with pytest.raises(auth.Refused) as refused:
        await _admin_door(issuer).admit(_bearer(issuer.mint_admin(roles=("mcp",))))
    assert (refused.value.status, refused.value.reason) == (
        403,
        "this sign-in does not hold an admin role",
    )


async def test_without_a_client_id_a_jwt_never_opens_the_admin_api(issuer):
    door = auth.doors(issuer.settings(TOKEN)).admin
    with pytest.raises(auth.Refused) as refused:
        await door.admit(_bearer(issuer.mint_admin()))
    assert refused.value.status == 401


async def test_a_door_built_without_a_client_id_fails_closed(issuer):
    """By hand, past `doors()`: a JWT with no `azp` must not match `None`."""
    verifier = auth.OidcVerifier(issuer.settings(TOKEN).oidc)
    door = auth.AdminDoor(TOKEN, verifier, client_id=None, roles=("admin",))
    with pytest.raises(auth.Refused) as refused:
        await door.admit(_bearer(issuer.mint(claims={"roles": ["admin"]})))
    assert refused.value.status == 401


def test_both_doors_share_one_verifier(issuer):
    built = auth.doors(issuer.settings(TOKEN, admin_roles=("admin",)))
    assert built.admin._jwt is built.mcp.verifiers[1]


def test_the_doors_per_configuration():
    assert auth.doors(configured()).mcp is None
    token_only = auth.doors(configured(auth={"token": TOKEN}))
    assert isinstance(token_only.mcp, auth.ServerTokenVerifier)
    assert token_only.admin._jwt is None
