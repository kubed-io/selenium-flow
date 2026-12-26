"""Site data on both surfaces: the tool, the endpoint, and the two resources."""

import json

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

from kubed.selenium_flow.core import capabilities
from kubed.selenium_flow.core.actions import Actions
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.site_data import snapshot as site_data
from kubed.selenium_flow.workspace.store import Session
from kubed.selenium_flow.workspace.workspaces import Workspaces

from .conftest import NAMED, TOKEN, calling_as
from .fakes import TOKEN_SESSION, record_of, seated, untabbed, visits

pytestmark = pytest.mark.unit

SITE = "app.example.com"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def saved_record():
    data = {
        "cookies": [
            {"name": "sid", "value": "s3cret", "domain": SITE, "http_only": True},
            {"name": "theme", "value": "dark", "domain": SITE},
        ],
        "origins": {f"https://{SITE}": {"local": {"k": "v"}}},
        "session": {"origin": f"https://{SITE}", "items": {}},
        "saved_at": 1000.0,
    }
    return Session(site_data=data)


@pytest.fixture
def saved(server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    seated(
        server.workspaces.store,
        NAMED,
        record=saved_record(),
        history=visits(f"https://{SITE}/x"),
    )
    return server


async def read(server, uri):
    async with Client(server.mcp.server) as c:
        return json.loads((await c.read_resource(uri))[0].text)


async def test_save_site_data_is_a_tool_and_an_endpoint(server):
    async with Client(server.mcp.server) as c:
        names = {t.name for t in await c.list_tools()}
    assert "save_site_data" in names
    assert capabilities.ENDPOINTS["save-site-data"] == "save_site_data"


async def test_open_session_takes_restore_site_data(server):
    async with Client(server.mcp.server) as c:
        tool = next(t for t in await c.list_tools() if t.name == "open_session")
    assert tool.input_schema["properties"]["restore_site_data"]["default"] is True


async def test_the_resources_list_and_show_one_site_masking_httponly(saved):
    listing = await read(saved, "workspace://site-data")
    assert [s["site"] for s in listing["sites"]] == [SITE]
    assert listing["sites"][0]["cookies"] == 2
    one = await read(saved, f"workspace://site-data/{SITE}")
    values = {c["name"]: c["value"] for c in one["cookies"]}
    assert values == {"sid": "•••", "theme": "dark"}
    assert one["storage"] == [
        {
            "origin": f"https://{SITE}",
            "local_storage": {"k": "v"},
            "session_storage": {},
        }
    ]
    assert "pending" not in json.dumps([listing, one])
    with pytest.raises(Exception, match="workspace://site-data"):
        await read(saved, "workspace://site-data/nowhere.test")


async def test_the_http_routes_answer_the_same(saved):
    # The token's own session holds the same saved data as the default's.
    seated(
        saved.workspaces.store,
        NAMED,
        TOKEN_SESSION,
        record=saved_record(),
        history=visits(f"https://{SITE}/x"),
    )
    client = TestClient(saved.mcp.server.http_app())
    params = {"workspace": NAMED}
    listed = client.get("/site-data", headers=AUTH, params=params)
    one = client.get(f"/site-data/{SITE}", headers=AUTH, params=params)
    assert listed.json() == await read(saved, "workspace://site-data")
    assert one.json() == await read(saved, f"workspace://site-data/{SITE}")
    assert client.get("/site-data", params=params).status_code == 401
    missing = client.get("/site-data/nowhere.test", headers=AUTH, params=params)
    assert missing.status_code == 400
    assert "workspace://site-data" in missing.json()["error"]


def test_the_capture_never_leaves_the_server(monkeypatch):
    captured = {
        "cookies": [{"name": "a", "value": "1", "domain": SITE}],
        "origin": f"https://{SITE}",
        "local": {"k": "v"},
        "session": {},
    }
    monkeypatch.setattr(
        Actions,
        "save_site_data",
        lambda self, session_id, url=None: {
            "url": f"https://{SITE}/",
            "title": "t",
            site_data.CAPTURED: captured,
        },
    )
    monkeypatch.setattr(
        Workspaces, "resolved", lambda self, name, **kw: ("live-id", "chrome")
    )
    # After the patches: a route binds its action when the server is built.
    server = untabbed(
        SeleniumMCP(
            {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
        )
    )
    # The record names the browser `resolve` hands back, as it does for real:
    # a save is kept only by the browser that captured it.
    seated(
        server.workspaces.store,
        NAMED,
        TOKEN_SESSION,
        record=Session(session_id="live-id"),
        history=visits(f"https://{SITE}/"),
    )
    client = TestClient(server.mcp.server.http_app())
    response = client.post(
        "/browser/save-site-data", headers=AUTH, params={"workspace": NAMED}, json={}
    )
    body = response.json()
    assert response.status_code == 200, body
    assert site_data.CAPTURED not in body
    assert body["saved"] == {"cookies": 1, "sites": [f"https://{SITE}"], "skipped": []}
    assert body["uri"] == "workspace://site-data"


async def test_current_workspace_names_site_data(saved):
    current = await read(saved, "workspace://current")
    assert current["site_data"] == {"sites": 1, "uri": "workspace://site-data"}


def test_the_published_kept_shared_is_the_shape_returned():
    """Generated clients read the spec: `kept_shared` is a cookie's identity,
    not a bare name, so the published shape has to say so (Copilot, #49)."""
    from kubed.selenium_flow.spec.schemas import SITE_DATA_SCHEMAS

    items = SITE_DATA_SCHEMAS["SiteData"]["properties"]["kept_shared"]["items"]
    assert items["type"] == "object"
    assert set(items["required"]) == {"name", "domain", "path"}
    data = {
        "cookies": [
            {
                "name": "ab",
                "value": "1",
                "domain": ".example.com",
                "path": "/",
                "http_only": False,
                "secure": True,
                "same_site": "lax",
                "expiry": None,
            }
        ],
        "origins": {"https://app.example.com": {"local": {"k": "v"}}},
        "session": {},
        "saved_at": 0.0,
    }
    shared = site_data.site_view(data, "app.example.com")["kept_shared"]
    assert shared and set(shared[0]) == set(items["required"])


def _save_through_the_server(monkeypatch, channel, broken=None):
    """A save of a page with one visited site, over HTTP, on ``channel``."""
    from types import SimpleNamespace

    from kubed.selenium_flow.core.browser import Grid

    from .site_data_fakes import channels_for

    page = SimpleNamespace(current_url=f"https://{SITE}/", title="t")
    monkeypatch.setattr(Grid, "reconnect", lambda self, sid: page)
    monkeypatch.setattr(
        Workspaces, "resolved", lambda self, name, **kw: ("live-id", "chrome")
    )
    server = untabbed(
        SeleniumMCP(
            {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
        )
    )
    server.actions.channels = channels_for(channel, broken=broken)
    seated(
        server.workspaces.store,
        NAMED,
        TOKEN_SESSION,
        record=Session(),
        history=visits(f"https://{SITE}/"),
    )
    client = TestClient(server.mcp.server.http_app())
    response = client.post(
        "/browser/save-site-data", headers=AUTH, params={"workspace": NAMED}, json={}
    )
    return server, response


def test_save_with_bidi_unreachable_is_a_scrubbed_503(monkeypatch, caplog):
    """A dead BiDi route is a 503 saying what to do, not a 500 saying
    "socket is already closed." — and a Grid URL with userinfo, which the
    socket's own error quotes, never reaches the answer or a log line."""
    from kubed.selenium_flow.bidi import CHANNEL_DOWN, Channels

    from .fakes import FakeChannel

    server, response = _save_through_the_server(
        monkeypatch, FakeChannel(down={"storage.getCookies"})
    )
    assert response.status_code == 503, response.json()
    error = response.json()["error"]
    assert error.startswith("the browser's BiDi channel is unavailable")
    assert record_of(server.workspaces.store, NAMED, TOKEN_SESSION).site_data == {}

    url = "ws://user:pw@grid.invalid/session/x/se/bidi"

    def connect(where):
        raise OSError(f"[Errno 111] Connect call failed: {where} is closed")

    channels = Channels(lambda _sid: url, connect=connect)
    server, response = _save_through_the_server(monkeypatch, None)
    server.actions.channels = channels
    with caplog.at_level("DEBUG"):
        response = TestClient(server.mcp.server.http_app()).post(
            "/browser/save-site-data",
            headers=AUTH,
            params={"workspace": NAMED},
            json={},
        )
    assert response.status_code == 503, response.json()
    assert response.json()["error"] == CHANNEL_DOWN
    assert "pw" not in response.text and "user:" not in response.text
    assert "user:pw" not in caplog.text and "grid.invalid/session" not in caplog.text


def test_a_channel_that_will_not_open_is_a_503_and_saves_nothing(monkeypatch):
    from kubed.selenium_flow.bidi import CHANNEL_DOWN
    from kubed.selenium_flow.faults import BidiUnavailable

    server, response = _save_through_the_server(
        monkeypatch, None, broken=BidiUnavailable(CHANNEL_DOWN)
    )
    assert response.status_code == 503, response.json()
    assert record_of(server.workspaces.store, NAMED, TOKEN_SESSION).site_data == {}


def test_a_browser_that_refuses_the_cookie_read_is_a_503_too(monkeypatch):
    from .fakes import FakeChannel

    _, response = _save_through_the_server(
        monkeypatch, FakeChannel(refuse={"storage.getCookies"})
    )
    assert response.status_code == 503, response.json()


def test_an_unexpected_cookie_read_failure_stays_a_500(monkeypatch):
    """Only a BiDi channel that did not answer is a retryable 503; a bug or an
    unexpected return shape stays a 500, as errors.py rules (Copilot, #50)."""
    from .fakes import FakeChannel

    class Broken(FakeChannel):
        def _storage_getCookies(self, params):
            return {"cookie_jar": []}

    _, response = _save_through_the_server(monkeypatch, Broken())
    assert response.status_code == 500, response.json()


def test_the_listing_and_one_site_are_the_declared_shapes():
    from kubed.selenium_flow.spec.schemas import SITE_DATA_SCHEMAS

    data = {
        "cookies": [{"name": "sid", "value": "1", "domain": SITE, "path": "/"}],
        "origins": {f"https://{SITE}": {"local": {"k": "v"}}},
        "session": {"origin": f"https://{SITE}", "items": {"s": "1"}},
        "saved_at": 1.0,
    }
    declared = SITE_DATA_SCHEMAS["SiteList"]["properties"]
    listing = site_data.view(data)
    assert set(listing) == set(declared)
    assert set(listing["sites"][0]) == set(declared["sites"]["items"]["properties"])
    one = site_data.site_view(data, SITE)
    assert set(one) == set(SITE_DATA_SCHEMAS["SiteData"]["properties"])
