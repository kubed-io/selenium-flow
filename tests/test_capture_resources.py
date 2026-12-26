"""`workspace://console` and `workspace://network`, narrowed by path: one rule -
they read what capture kept, and never open or ask a browser."""

import json

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError

from kubed.selenium_flow.capture import OFF
from kubed.selenium_flow.mcp import resources
from kubed.selenium_flow.workspace import sessions

from .capture_events import done, log, nav_started, req, settled
from .conftest import NAMED, NAMED_KEY, calling_as
from .fakes import seated

pytestmark = pytest.mark.unit


class SilentGrid:
    """A Grid that records any question put to it."""

    def __init__(self):
        self.calls = []

    def is_alive(self, session_id):  # what `workspace://current` peeks with
        return True

    def __getattr__(self, name):
        def ask(*args, **kwargs):
            self.calls.append(name)
            raise AssertionError(f"the Grid was asked: {name}")

        return ask


@pytest.fixture
def server(data_server, monkeypatch):
    data_server.workspaces.actions.grid = SilentGrid()
    calling_as(monkeypatch, NAMED)
    return data_server


def capturing(server):
    """The named workspace holds a captured browser that has seen a failure."""
    seated(server.workspaces.store, NAMED, session_id="s1", settings={"capture": True})
    capture = server.capture
    capture.attached(NAMED_KEY, "s1", "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://a.test/"),
        log("boom", level="error"),
        req("r1", "https://a.test/api", initiator="fetch"),
        done("r1", 500),
    ):
        capture.ingest(NAMED_KEY, "s1", method, params)


async def read(server, uri):
    async with Client(server.mcp.server) as c:
        return json.loads((await c.read_resource(uri))[0].text)


async def test_the_path_forms_are_served(server):
    async with Client(server.mcp.server) as c:
        listed = {str(r.uri) for r in await c.list_resources()}
        templates = {t.uri_template for t in await c.list_resource_templates()}
    assert {
        "workspace://console",
        "workspace://network",
        "workspace://network/failed",
        "workspace://network/xhr",
    } <= listed
    assert {
        "workspace://console/{level}",
        "workspace://console/{level}/{pages}",
        "workspace://network/{filter}/{pages}",
        "workspace://network/{id}",
    } <= templates
    # Capture narrows by path, never by a query (CAP-44).
    assert not any(
        "{?" in t
        for t in templates
        if t.startswith(("workspace://console", "workspace://network"))
    )


async def test_each_answers_off_when_capture_is_not_on(server):
    for uri in (
        "workspace://console",
        "workspace://console/error",
        "workspace://network",
        "workspace://network/failed",
    ):
        assert await read(server, uri) == OFF, uri
    assert await read(server, "workspace://network/1.1") == OFF


async def test_the_console_passes_level_and_pages_through(server):
    capturing(server)
    await settled(server.capture, "s1")
    assert [
        e["text"] for e in (await read(server, "workspace://console"))["entries"]
    ] == ["boom"]
    narrowed = await read(server, "workspace://console/error/2")
    assert [e["text"] for e in narrowed["entries"]] == ["boom"]
    assert (await read(server, "workspace://console/warn"))["entries"] == []


async def test_pages_out_of_range_is_refused_naming_the_range(server):
    capturing(server)
    with pytest.raises(MCPError, match="1 to 5"):
        await read(server, "workspace://console/all/9")
    with pytest.raises(MCPError, match="1 to 5"):
        await read(server, "workspace://network/all/9")


BAD_READS = [
    ("workspace://console/all/9", "1 to 5"),
    ("workspace://console/all/x", "1 to 5"),
    ("workspace://console/bogus", "level is one of"),
    ("workspace://network/all/0", "1 to 5"),
    ("workspace://network/bogus/1", "filter is one of"),
    ("workspace://network/9.9", "workspace://network lists them"),
]


@pytest.mark.parametrize(("uri", "says"), BAD_READS)
async def test_a_bad_argument_is_invalid_params_not_an_internal_error(
    server, uri, says
):
    """The caller's mistake, like every other bad argument: -32602, never
    -32603, which tells a client the server broke (spotless 3)."""
    from mcp_types import INVALID_PARAMS

    capturing(server)
    with pytest.raises(MCPError, match=says) as refused:
        await read(server, uri)
    assert refused.value.error.code == INVALID_PARAMS


@pytest.mark.parametrize(("uri", "says"), BAD_READS)
async def test_a_bad_argument_through_read_resource_says_the_same(server, uri, says):
    from fastmcp.exceptions import ToolError

    capturing(server)
    async with Client(server.mcp.server) as c:
        with pytest.raises(ToolError, match=says) as refused:
            await c.call_tool("read_resource", {"uri": uri})
    assert "refused its arguments" not in str(refused.value)


async def test_the_network_lists_a_request_and_one_opens(server):
    capturing(server)
    await settled(server.capture, "s1")
    listing = await read(server, "workspace://network/failed")
    row = listing["requests"][0]
    assert row["id"] == "1.1" and row["status"] == 500
    one = await read(server, "workspace://network/1.1")
    assert one["id"] == "1.1"


async def test_an_unknown_request_names_the_listing(server):
    capturing(server)
    with pytest.raises(MCPError, match="workspace://network"):
        await read(server, "workspace://network/9.9")


async def test_reading_asks_the_grid_nothing(server):
    capturing(server)
    await settled(server.capture, "s1")
    for uri in (
        "workspace://console",
        "workspace://network",
        "workspace://network/1.1",
    ):
        await read(server, uri)
    assert server.workspaces.actions.grid.calls == []


async def test_current_carries_the_capture_fields(server):
    capturing(server)
    current = await read(server, "workspace://current")
    assert current["capture"] is True
    assert "capturing" in current and "captured" in current


async def test_the_capture_listings_say_they_outlive_the_browser(server):  # ruling 1
    async with Client(server.mcp.server) as c:
        listed = {str(r.uri): r.description for r in await c.list_resources()}
    for uri in ("workspace://console", "workspace://network", "workspace://current"):
        assert resources.CAPTURE_KEPT in listed[uri], uri


async def test_reading_the_old_console_uri_directly_names_where_it_went(server):
    async with Client(server.mcp.server) as c:
        with pytest.raises(
            Exception,
            match="`session://console/error` is now `workspace://console/error`",
        ):
            await c.read_resource("session://console/error")


# ---- narrowing is a path (CAP-44, WS-73) ------------------------------------

TESTER_KEY = sessions.key_of(NAMED, "tester")


def narrowable(server, key=NAMED_KEY, name=sessions.DEFAULT, session_id="s1"):
    """A captured browser on its second page. The first page logged an error;
    the second logged an error, a warning and an info line, and fetched three
    things: an API call that failed, an XHR poll that worked and a document
    that was not found."""
    seated(
        server.workspaces.store,
        NAMED,
        name,
        session_id=session_id,
        settings={"capture": True},
    )
    capture = server.capture
    capture.attached(key, session_id, "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://a.test/before"),
        log("earlier", level="error"),
        nav_started("https://a.test/"),
        log("boom", level="error"),
        log("careful", level="warn"),
        log("hello"),
        req("r1", "https://a.test/api", initiator="fetch"),
        done("r1", 500),
        req("r2", "https://a.test/poll", initiator="xmlhttprequest", dest=""),
        done("r2", 200),
        req("r3", "https://a.test/page", dest="document", initiator="other"),
        done("r3", 404, mime="text/html"),
    ):
        capture.ingest(key, session_id, method, params)


def texts(view):
    return [e["text"] for e in view["entries"]]


def urls(view):
    return [r["url"] for r in view["requests"]]


async def test_the_console_narrows_by_a_segment(server):
    narrowable(server)
    await settled(server.capture, "s1")
    assert texts(await read(server, "workspace://console/error")) == ["boom"]
    assert texts(await read(server, "workspace://console/warn")) == ["careful"]
    assert texts(await read(server, "workspace://console/all")) == [
        "hello",
        "careful",
        "boom",
    ]


async def test_pages_are_a_second_segment(server):
    narrowable(server)
    await settled(server.capture, "s1")
    assert texts(await read(server, "workspace://console/all/2")) == [
        "hello",
        "careful",
        "boom",
        "earlier",
    ]
    assert texts(await read(server, "workspace://console/error/2")) == [
        "boom",
        "earlier",
    ]
    assert texts(await read(server, "workspace://console/error/1")) == ["boom"]


async def test_the_network_narrows_by_failed_and_xhr(server):
    narrowable(server)
    await settled(server.capture, "s1")
    assert urls(await read(server, "workspace://network/failed")) == [
        "https://a.test/page",
        "https://a.test/api",
    ]
    xhr = urls(await read(server, "workspace://network/xhr"))
    assert "https://a.test/page" not in xhr and "https://a.test/api" in xhr
    assert urls(await read(server, "workspace://network/failed/2")) == [
        "https://a.test/page",
        "https://a.test/api",
    ]
    assert len(urls(await read(server, "workspace://network/all/1"))) == 3


async def test_a_request_id_is_still_a_request(server):
    narrowable(server)
    await settled(server.capture, "s1")
    listed = (await read(server, "workspace://network/failed"))["requests"][0]
    one = await read(server, f"workspace://network/{listed['id']}")
    assert (one["id"], one["url"]) == (listed["id"], "https://a.test/page")


async def test_a_session_narrows_the_same(server):
    seated(server.workspaces.store, NAMED, session_id="s1", settings={"capture": True})
    narrowable(server, TESTER_KEY, "tester", "s2")
    await settled(server.capture, "s2")
    assert texts(await read(server, "session://tester/console/error")) == ["boom"]
    assert texts(await read(server, "session://tester/console/all/2"))[-1] == "earlier"
    assert urls(await read(server, "session://tester/network/failed")) == [
        "https://a.test/page",
        "https://a.test/api",
    ]
    assert "https://a.test/page" not in urls(
        await read(server, "session://tester/network/xhr")
    )
    assert len(urls(await read(server, "session://tester/network/all/2"))) == 3
    listed = (await read(server, "session://tester/network/failed"))["requests"][0]
    one = await read(server, f"session://tester/network/{listed['id']}")
    assert one["uri"] == f"session://tester/network/{listed['id']}"


@pytest.mark.parametrize(
    ("uri", "says"),
    [
        ("workspace://console/loud", "all, error, warn"),
        ("workspace://console/all/9", "1 to 5"),
        ("workspace://network/bogus/1", "all, failed, xhr"),
        ("workspace://network/all/0", "1 to 5"),
        ("session://tester/console/loud", "all, error, warn"),
        ("session://tester/network/failed/9", "1 to 5"),
    ],
)
async def test_a_bad_level_or_page_names_the_values(server, uri, says):
    from mcp_types import INVALID_PARAMS

    narrowable(server)
    narrowable(server, TESTER_KEY, "tester", "s2")
    with pytest.raises(MCPError, match=says) as refused:
        await read(server, uri)
    assert refused.value.error.code == INVALID_PARAMS
    # The refusal names the path form, never a query.
    assert "?" not in refused.value.error.message
