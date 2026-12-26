"""The MCP door over real HTTP: a JWT beside the token, and who it says you are.

Through `server.mcp.server.http_app()` with FastMCP's own client, so the bearer
middleware, kubed-mcp's sign-in and its `principal()` all run as deployed. The
issuer's JWKS is fetched over loopback (tests/jwks.py).
"""

import json
import time

# mcp's own HTTP client (a required dependency of mcp>=2.0): the test talks to
# the app the way the real client does.
import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

from kubed.selenium_flow.server import SeleniumMCP

from .conftest import TOKEN
from .fakes import seated
from .jwks import AUDIENCE
from .test_http_answer import TREES

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def oidc_server(issuer):
    return SeleniumMCP(issuer.settings(TOKEN))


@pytest.fixture
def admin_server(issuer):
    return SeleniumMCP(issuer.settings(TOKEN, admin_roles=("admin",)))


def get(server, path, bearer):
    with TestClient(server.mcp.server.http_app()) as client:
        return client.get(path, headers={"Authorization": f"Bearer {bearer}"})


def status_of(server, bearer):
    with TestClient(server.mcp.server.http_app()) as client:
        return client.post(
            "/mcp", json=INIT, headers=ACCEPT | {"Authorization": f"Bearer {bearer}"}
        ).status_code


def test_a_jwt_opens_the_mcp_door(oidc_server, issuer):
    assert status_of(oidc_server, issuer.mint()) == 200


def _claims(issuer, **claims):
    base = {
        "iss": issuer.issuer,
        "aud": AUDIENCE,
        "roles": ["mcp"],
        "exp": int(time.time()) + 300,
    }
    return issuer.mint_raw(base | claims)


def test_the_token_still_opens_it(oidc_server):
    assert status_of(oidc_server, TOKEN) == 200


@pytest.mark.parametrize(("method", "path"), TREES)
def test_a_jwt_does_not_open_a_rest_route(oidc_server, issuer, method, path):
    """The round's boundary: the REST routes stay token-only."""
    with TestClient(oidc_server.mcp.server.http_app()) as client:
        answer = getattr(client, method)(
            path, json={}, headers={"Authorization": f"Bearer {issuer.mint()}"}
        )
    assert answer.status_code == 401


async def current(server, bearer, **headers):
    app = server.mcp.server.http_app()

    def factory(headers=None, timeout=None, auth=None, **kwargs):
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://test",
            headers=headers,
            timeout=timeout if timeout is not None else httpx2.Timeout(30),
            **kwargs,
        )

    transport = StreamableHttpTransport(
        "http://test/mcp",
        headers={"Authorization": f"Bearer {bearer}", "Sf-Workspace": "desk"} | headers,
        httpx_client_factory=factory,
    )
    async with app.router.lifespan_context(app), Client(transport) as client:
        result = await client.call_tool("read_resource", {"uri": "workspace://current"})
    return json.loads(result.content[0].text)


async def test_session_current_names_the_jwt_subject(oidc_server, issuer):
    status = await current(oidc_server, issuer.mint())
    assert status["principal"] == {"kind": "oidc", "subject": "6b0f", "username": "drk"}
    assert status["workspace"] == "desk"


async def test_session_current_names_the_admin_for_the_token(oidc_server):
    assert (await current(oidc_server, TOKEN))["principal"] == {"kind": "admin"}


async def test_a_sub_of_default_is_oidc_default_on_mcp(oidc_server, issuer):
    """Never `default`, the subject of a call with no principal (AUTH-56): it
    reads its own session, and is refused one `default` holds. With no username
    it has no own session by name, so it names each."""
    store = oidc_server.workspaces.store
    seated(store, "desk", "mine", holder="oidc:default")
    seated(store, "desk", "theirs", holder="default")
    bearer = _claims(issuer, sub="default")
    status = await current(oidc_server, bearer, **{"Sf-Session": "mine"})
    assert status["principal"] == {
        "kind": "oidc",
        "subject": "oidc:default",
        "username": None,
    }
    held = pytest.RaisesExc(ToolError, match="held by another caller")
    with pytest.RaisesGroup(held, flatten_subgroups=True):
        await current(oidc_server, bearer, **{"Sf-Session": "theirs"})


def test_an_admin_ui_jwt_opens_the_admin_api(admin_server, issuer):
    answer = get(admin_server, "/admin/workspaces", issuer.mint_admin())
    assert answer.status_code == 200
    # Signed with the server token, as ever: the stream does not need the JWT.
    assert "sig=" in answer.json()["events_url"]


def test_a_jwt_without_an_admin_role_is_told_so(admin_server, issuer):
    answer = get(admin_server, "/admin/workspaces", issuer.mint_admin(roles=("mcp",)))
    assert answer.status_code == 403
    assert answer.json() == {"error": "this sign-in does not hold an admin role"}


def test_another_clients_jwt_is_refused_on_the_admin_api(admin_server, issuer):
    answer = get(admin_server, "/admin/settings", issuer.mint_admin(azp="claude-code"))
    assert answer.status_code == 401
    assert answer.json() == {"error": "unauthorized"}


def test_the_event_stream_asks_the_same_door(admin_server, issuer):
    roleless = issuer.mint_admin(roles=("mcp",))
    assert get(admin_server, "/admin/events", roleless).status_code == 403


def test_the_token_still_opens_the_admin_api(admin_server):
    assert get(admin_server, "/admin/workspaces", TOKEN).status_code == 200


@pytest.mark.parametrize(("method", "path"), TREES)
def test_an_admin_ui_jwt_does_not_open_a_rest_route(admin_server, issuer, method, path):
    """The REST routes stay token-only, whoever the JWT is."""
    with TestClient(admin_server.mcp.server.http_app()) as client:
        answer = getattr(client, method)(
            path, json={}, headers={"Authorization": f"Bearer {issuer.mint_admin()}"}
        )
    assert answer.status_code == 401


def test_a_bare_token_opens_the_http_routes(admin_server):
    """FastMCP's bearer middleware runs on every route, and reads only `Bearer`:
    a bare token is still the Token door's and the admin door's (AUTH-2, AUTH-59)."""
    with TestClient(admin_server.mcp.server.http_app()) as client:
        bare = {"Authorization": TOKEN}
        assert client.get("/browser?workspace=w", headers=bare).status_code == 200
        assert client.get("/admin/workspaces", headers=bare).status_code == 200
