"""Control read off the context: `workspace://current/control` and its kin
(#281, LIVE-44 to LIVE-46, WS-91, WS-92).

Through a real `fastmcp.Client` on the server (in memory, and over streamable
HTTP where the headers matter) and through the ASGI app for `GET /browser`.
Every conversation is bounded, so a wait that never ends fails by name.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from kubed.selenium_flow.live.tunnel import Tunnel
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import TOKEN, calling_as
from .fakes import FakePeer, held, seated, untabbed, visits

pytestmark = pytest.mark.unit

GRID = "g1"
SOON = 5
# As the pages are heard: raw, credentials and all, oldest first.
PAGES = [
    {"url": "https://u:pw@idp.example/login?code=s3cret#top", "title": "Sign in"},
    {"url": "https://u:pw@app.example/home?tab=2", "title": "Home"},
]
OUTLINE = {
    "url": "https://app.example/home?tab=2",
    "title": "Home",
    "count": 1,
    "total": 1,
    "elements": [{"role": "button", "name": "Go", "css": "#go"}],
}
HISTORY = [{"origin": "https://a.test", "url": "https://a.test/", "at": 1.0}]
ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
# The session a caller naming `w1` and no session reaches: its own, `default`.
W1 = "w1/default"
AGENT = {"holder": "agent"}
CONTROL = "workspace://current/control"


class Browser:
    """What the fakes saw: the live Grid ids and every page read."""

    def __init__(self):
        self.alive = {GRID}
        self.read: list[str] = []
        self.opened = 0


@pytest.fixture
def server(monkeypatch):
    return built(monkeypatch, {"grid": {"url": "http://grid.invalid:4444"}})


@pytest.fixture
def token_server(monkeypatch):
    """`server`, behind the server token."""
    return built(
        monkeypatch,
        {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}},
    )


def built(monkeypatch, settings):
    server = untabbed(SeleniumMCP(settings))
    browser = Browser()
    monkeypatch.setattr(server.grid, "is_alive", lambda sid: sid in browser.alive)

    def opened(*_args, **_kwargs):
        browser.opened += 1
        raise AssertionError("a read of control opened a browser")

    monkeypatch.setattr(server.grid, "open", opened)
    monkeypatch.setattr(
        server.actions,
        "outline",
        lambda sid, **_kw: browser.read.append(sid) or dict(OUTLINE),
    )

    async def followed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(server.monitor, "attach_here", followed)
    monkeypatch.setattr(
        server.pages, "listed", lambda _gid: ([dict(p) for p in PAGES], 0)
    )
    seated(server.store, "w1", session_id=GRID, history=list(HISTORY))
    server.browser = browser
    return server


@pytest.fixture
def named(monkeypatch):
    calling_as(monkeypatch, "w1")


def entered(server, monkeypatch) -> asyncio.Event:
    """Set once a wait for the hand-back has begun."""
    event = asyncio.Event()
    wait = server.controls.wait

    async def waiting(workspace, timeout):
        event.set()
        return await wait(workspace, timeout)

    monkeypatch.setattr(server.controls, "wait", waiting)
    return event


def hand_back(tunnel):
    tunnel.mode = "watch"
    tunnel.on_mode()


async def hold(server, who="alex"):
    return await asyncio.to_thread(held, server.tunnels, W1, who, "control", GRID)


def legacy(server):
    return Client(server.mcp.server, mode="legacy")


@asynccontextmanager
async def over_http(server, url, headers=None, mode="auto"):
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
        url, headers=headers or {}, httpx_client_factory=factory
    )
    async with (
        asyncio.timeout(SOON),
        app.router.lifespan_context(app),
        Client(transport, mode=mode) as client,
    ):
        yield client


@asynccontextmanager
async def web(server):
    app = server.mcp.server.http_app()
    async with (
        asyncio.timeout(SOON),
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        yield client


class Asked:
    """A request for control on this test's loop, its grant held back until
    ``grant`` is called: the pages are followed only then."""

    def __init__(self, server, monkeypatch, key=W1, grid=GRID, who="alex"):
        self.server = server
        self.key = key
        self.following = asyncio.Event()

        async def follow(*_args, **_kwargs):
            await self.following.wait()

        monkeypatch.setattr(server.monitor, "attach_here", follow)
        self.tunnel = Tunnel(FakePeer(), who=who, workspace=key, session="s", grace=1)
        server.tunnels.add(grid, self.tunnel)
        self.tunnel.mode = self.tunnel.on_ask()

    async def grant(self):
        episode = self.server.controls._episodes[self.key]
        self.following.set()
        await asyncio.wait({episode.pending})


async def read(client, uri: str) -> dict:
    return json.loads((await client.read_resource(uri))[0].text)


# ---- Task 1: control is a key of the context (WS-91, LIVE-46) ----------------


async def test_control_reads_agent_with_nobody_in_control(server, named):
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        assert await read(client, CONTROL) == {"workspace": "w1", "control": AGENT}
        assert (await read(client, "workspace://current"))["control"] == AGENT


async def test_control_reads_the_person_while_requested_then_held(
    server, named, monkeypatch
):
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        asked = Asked(server, monkeypatch)
        requested = (await read(client, CONTROL))["control"]
        assert requested.pop("since") and requested == {
            "holder": "person", "state": "requested", "who": ["alex"],
        }
        await asked.grant()
        control = (await read(client, CONTROL))["control"]
    assert re.fullmatch(ISO, control.pop("since"))
    assert control == {"holder": "person", "state": "held", "who": ["alex"]}


async def test_control_reads_who_holds_after_hold(server, named):
    await hold(server, who="admin")
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        control = (await read(client, CONTROL))["control"]
    assert re.fullmatch(ISO, control.pop("since"))
    assert control == {"holder": "person", "state": "held", "who": ["a person"]}


async def test_control_turns_to_agent_at_the_hand_back_and_says_nothing(
    server, named
):
    tunnel = await hold(server)
    hand_back(tunnel)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        assert (await read(client, CONTROL))["control"] == AGENT
        # Read, never said: the summary is still the next result's to carry.
        assert not server.controls.quiet()


async def test_get_browser_carries_control(server):
    tunnel = await hold(server)
    async with web(server) as client:
        held_now = await client.get("/browser", headers={"Sf-Workspace": "w1"})
        hand_back(tunnel)
        after = await client.get("/browser", headers={"Sf-Workspace": "w1"})
    assert held_now.status_code == 200, held_now.text
    assert held_now.json()["control"]["holder"] == "person"
    assert held_now.json()["control"]["state"] == "held"
    assert after.json()["control"] == AGENT


async def test_control_never_opens_a_browser(server, named):
    server.browser.alive.clear()
    await hold(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        await read(client, CONTROL)
        await read(client, "workspace://current")
    assert server.browser.opened == 0


# ---- Task 2: session://{name}/{part} (WS-92) ----------------------------------

TESTER = "w1/tester"


async def tester(server, url="https://b.test/"):
    """The session `tester` of `w1` on ``url``, its browser `g2` live, a
    person holding it; the caller's own session is `w1/default`."""
    seated(
        server.store, "w1", "tester", session_id="g2",
        history=[*HISTORY, *visits(url, session="tester")],
    )
    server.browser.alive.add("g2")
    return await asyncio.to_thread(held, server.tunnels, TESTER, "alex", "control", "g2")


async def test_a_named_session_answers_one_part(server, named):
    await tester(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        assert await read(client, "session://tester/url") == {
            "workspace": "w1", "url": "https://b.test/",
        }
        control = await read(client, "session://tester/control")
        own = await read(client, CONTROL)
    assert control["workspace"] == "w1"
    assert control["control"]["holder"] == "person"
    assert control["control"]["who"] == ["alex"]
    # The caller's own session is nobody's.
    assert own == {"workspace": "w1", "control": AGENT}


async def test_a_named_part_that_is_no_key_is_a_miss_listing_them(server, named):
    from mcp.shared.exceptions import MCPError

    from kubed.selenium_flow.workspace.workspaces import CONTEXT_KEYS

    await tester(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        with pytest.raises(MCPError) as missed:
            await read(client, "session://tester/nonsense")
    said = str(missed.value)
    assert "session://tester/nonsense" in said
    # The reason names no session (WS-82): the address it quotes is masked.
    assert "no part 'nonsense' in session://…" in said
    assert all(key in said for key in CONTEXT_KEYS)


async def test_a_name_with_no_session_is_a_miss(server, named):
    from mcp.shared.exceptions import MCPError

    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        with pytest.raises(MCPError, match="no such session"):
            await read(client, "session://ghost/url")
        with pytest.raises(MCPError, match="no such session"):
            await read(client, "session://ghost/control")
    # Reading makes no record (WS-73).
    assert server.store.get("w1/ghost") is None


async def test_a_moved_root_names_its_new_address(server, named):
    from mcp.shared.exceptions import MCPError

    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        with pytest.raises(MCPError, match="is now `workspace://current/url`"):
            await read(client, "session://current/url")


async def test_literal_paths_still_win(server, named, monkeypatch):
    await tester(server)
    monkeypatch.setattr(server.grid, "files", lambda _sid: [])
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        console = await read(client, "session://tester/console")
        sites = await read(client, "session://tester/site-data")
        downloads = (await client.read_resource("session://downloads/_index.md"))[0]
        theirs = (await client.read_resource("session://tester/downloads/_index.md"))[0]
    assert console["capture"] is False
    assert sites["uri"] == "session://tester/site-data"
    # Each folder's own index, listing its file template.
    assert downloads.text.startswith("session://downloads/{name}: ")
    assert theirs.text.startswith("session://tester/downloads/{file}: ")
