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
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from kubed.selenium_flow.live.tunnel import Tunnel
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace import locks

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

    def unreached(_sid):
        # A status read asks a live browser its frame, window and tabs. Failed
        # at once here, not after grid.invalid's DNS lookups and retries, which
        # a slow resolver stretches past SOONER.
        raise ConnectionError("this test reaches no Grid")

    monkeypatch.setattr(server.grid, "reconnect", unreached)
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


def hand_back(tunnel):
    tunnel.mode = "watch"
    tunnel.on_mode()


async def hold(server, who="alex"):
    return await asyncio.to_thread(held, server.tunnels, W1, who, "control", GRID)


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
            "holder": "person",
            "state": "requested",
            "who": ["alex"],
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


async def test_control_turns_to_agent_at_the_hand_back_and_says_nothing(server, named):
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
        server.store,
        "w1",
        "tester",
        session_id="g2",
        history=[*HISTORY, *visits(url, session="tester")],
    )
    server.browser.alive.add("g2")
    return await asyncio.to_thread(
        held, server.tunnels, TESTER, "alex", "control", "g2"
    )


async def test_a_named_session_answers_one_part(server, named):
    await tester(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        assert await read(client, "session://tester/url") == {
            "workspace": "w1",
            "url": "https://b.test/",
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


# ---- Task 3: the wait read (LIVE-44, Decided 3, 4, 8) --------------------------

SOONER = 1  # an answer at a change, or at a cut cap, comes this fast


def capped(monkeypatch, seconds: float):
    """Both libraries' ``wait_cap`` at ``seconds``, as kubed-mcp reads it: off
    the class, through its per-class cache, which forgets the old one."""
    from kubed.mcp import resources as kubed_resources

    from kubed.selenium_flow.mcp.libraries import SessionLibrary, WorkspaceLibrary

    for library in (WorkspaceLibrary, SessionLibrary):
        monkeypatch.setattr(library, "wait_cap", seconds)
        monkeypatch.delitem(kubed_resources._cache, library, raising=False)


async def waiting_on(server, key=W1):
    """Once a read is waiting for the session ``key``'s control to change."""
    for _ in range(SOON * 100):
        change = server.controls._changes.get(key)
        if change is not None and change.waiting:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"no read began to wait on {key}")


async def timed(awaitable):
    """What ``awaitable`` answers, and how long it took."""
    start = asyncio.get_running_loop().time()
    answer = await awaitable
    return answer, asyncio.get_running_loop().time() - start


async def test_a_wait_answers_at_the_hand_back(server, named):
    tunnel = await hold(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        call = asyncio.create_task(timed(read(client, f"{CONTROL}?wait=5s")))
        await waiting_on(server)
        await asyncio.sleep(0.2)
        assert not call.done()
        hand_back(tunnel)
        answer, took = await call
    assert answer == {"workspace": "w1", "control": AGENT}
    assert took < SOONER


async def test_a_wait_answers_when_requested_turns_to_held(server, named, monkeypatch):
    """Any change of the value ends a wait, the grant included (the
    controller's ruling on the issue's "when that changes")."""
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        asked = Asked(server, monkeypatch)
        call = asyncio.create_task(read(client, f"{CONTROL}?wait=5s"))
        await waiting_on(server)
        assert not call.done()
        await asked.grant()
        control = (await call)["control"]
    assert control["holder"] == "person" and control["state"] == "held"


async def test_a_wait_answers_at_a_withdrawn_request(server, named, monkeypatch):
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        asked = Asked(server, monkeypatch)
        call = asyncio.create_task(read(client, f"{CONTROL}?wait=5s"))
        await waiting_on(server)
        hand_back(asked.tunnel)
        assert (await call)["control"] == AGENT


async def test_a_wait_answers_when_the_browser_ends(server, named):
    await hold(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        call = asyncio.create_task(read(client, f"{CONTROL}?wait=5s"))
        await waiting_on(server)
        server.browser.alive.clear()
        server.controls.ended(GRID)  # `session.ended`
        assert (await call)["control"] == AGENT
    assert server.browser.opened == 0


async def test_with_nobody_in_control_a_wait_answers_at_once(server, named):
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        answer, took = await timed(read(client, f"{CONTROL}?wait=60s"))
        tester_answer, tester_took = await timed(
            read(client, "session://default/control?wait=60s")
        )
    assert answer == {"workspace": "w1", "control": AGENT}
    assert tester_answer == answer
    assert took < SOONER and tester_took < SOONER
    assert not server.controls._changes
    async with web(server) as client:
        response, took = await timed(
            client.get("/browser?wait=60s", headers={"Sf-Workspace": "w1"})
        )
    assert response.json()["control"] == AGENT and took < SOONER


async def test_a_wait_is_cut_to_the_cap(server, named, monkeypatch):
    capped(monkeypatch, 0.2)
    await hold(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        answer, took = await timed(read(client, f"{CONTROL}?wait=60s"))
    assert answer["control"]["state"] == "held"
    assert 0.2 <= took < SOONER
    # Nothing is left waiting once the cap ends the read.
    assert not server.controls._changes


async def test_a_wait_answers_at_the_server_stop_with_the_value_as_it_stands(
    server, named
):
    """Final review M2 (Q6): kubed-mcp records the stop at the signal, before
    the lifespan releases any episode, so a waiting read answers at once with
    the value as it then stands. Recorded as uvicorn's `handle_exit` does
    (kubed-mcp's `_stop_hook`): a SIGTERM to a process would need a Grid and a
    viewer in it to have a person in control."""
    await hold(server)
    episode = server.controls._episodes[W1]
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        call = asyncio.create_task(timed(read(client, f"{CONTROL}?wait=30s")))
        await waiting_on(server)
        server.mcp._stop.record()
        answer, took = await call
        assert server.controls._episodes[W1] is episode
    assert answer["control"]["holder"] == "person"
    assert answer["control"]["state"] == "held"
    assert took < SOONER


async def test_a_named_session_waits_on_its_own_episode(server, named):
    own = await hold(server)
    theirs = await tester(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        call = asyncio.create_task(read(client, "session://tester/control?wait=2s"))
        await waiting_on(server, TESTER)
        hand_back(own)
        await asyncio.sleep(0.2)
        assert not call.done()
        hand_back(theirs)
        assert (await call) == {"workspace": "w1", "control": AGENT}


async def test_a_wait_never_says_the_hand_back(server, named):
    tunnel = await hold(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        call = asyncio.create_task(read(client, f"{CONTROL}?wait=5s"))
        await waiting_on(server)
        hand_back(tunnel)
        await call
        # The summary is the next tool result's to say (Task 4), not the read's.
        assert not server.controls.quiet()
        assert W1 in server.controls._unsaid


OURS = {"_next_change", "_settled", "unshared", "until", "read"}


def ours() -> list[asyncio.Task]:
    """The tasks still running a wait's coroutines: kubed-mcp's or ours."""
    return [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__name__", "") in OURS
    ]


async def test_a_cancelled_wait_changes_nothing(server, named):
    tunnel = await hold(server)
    episode = server.controls._episodes[W1]
    gate = server.controls._gates[GRID]
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        # The server's own tasks start with its first request.
        await read(client, CONTROL)
        await asyncio.sleep(0.2)
        before = len(asyncio.all_tasks())
        call = asyncio.create_task(read(client, f"{CONTROL}?wait=10s"))
        await waiting_on(server)
        assert ours()
        await asyncio.sleep(0.1)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        for _ in range(SOON * 100):
            if not server.controls._changes and not ours():
                break
            await asyncio.sleep(0.01)
        # No waiter and no task is left behind ...
        assert not server.controls._changes and not ours()
        assert len(asyncio.all_tasks()) <= before
        # ... and the episode is the person's, as it was.
        assert server.controls._episodes[W1] is episode
        assert server.controls._gates[GRID] is gate
        assert episode.state == "held"
        hand_back(tunnel)
        assert W1 in server.controls._unsaid


async def test_a_wait_holds_no_thread_and_no_turn(server, named, monkeypatch):
    """While a call holds the session's turn and the worker pool has one
    thread, a waiting read leaves that thread to the others and answers at
    the hand-back."""
    tunnel = await hold(server)
    limiter = anyio.to_thread.current_default_thread_limiter()
    monkeypatch.setattr(limiter, "total_tokens", 1)
    holding, release = threading.Event(), threading.Event()

    def call():
        with locks.driving(GRID):
            holding.set()
            release.wait(SOON)

    turn = threading.Thread(target=call, daemon=True)
    turn.start()
    try:
        assert holding.wait(SOON), "the call never took its turn"
        async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
            waiting = asyncio.create_task(read(client, f"{CONTROL}?wait=5s"))
            await waiting_on(server)
            # The one thread is free: another read runs while this one waits.
            url, took = await timed(read(client, "workspace://current/url"))
            assert url["workspace"] == "w1" and took < SOONER
            assert limiter.borrowed_tokens == 0
            hand_back(tunnel)
            answer, took = await timed(waiting)
        assert answer["control"] == AGENT and took < SOONER
    finally:
        release.set()
        turn.join(SOON)


@pytest.mark.parametrize("value", ["abc", "-1", "1h", "99999999999", "", "0"])
async def test_any_wait_value_is_an_answer(server, named, value):
    """A value kubed-mcp cannot read is no wait, never an error (DLV-5).
    Under kubed-mcp's own cap, so one misread as a wait takes far longer."""
    await hold(server)
    async with asyncio.timeout(2 * SOON), Client(server.mcp.server) as client:
        answer, took = await timed(read(client, f"{CONTROL}?wait={value}"))
    assert answer["control"]["state"] == "held" and took < SOON
    await hold(server)  # the client's exit stopped the server, and released it
    async with web(server) as client:
        response, took = await timed(
            client.get(f"/browser?wait={value}", headers={"Sf-Workspace": "w1"})
        )
    assert response.status_code == 200, response.text
    assert response.json()["control"]["state"] == "held" and took < SOON


async def test_another_subjects_session_answers_its_miss_at_once(server, named):
    """Final review M6: a wait on a session another subject holds is the
    403's miss, at once, never a wait on that person's control."""
    from mcp.shared.exceptions import MCPError

    seated(server.store, "w1", "theirs", session_id="g3", holder="sub-b")
    server.browser.alive.add("g3")
    await asyncio.to_thread(held, server.tunnels, "w1/theirs", "alex", "control", "g3")
    async with asyncio.timeout(2 * SOON), Client(server.mcp.server) as client:
        start = asyncio.get_running_loop().time()
        with pytest.raises(MCPError, match="held by another caller"):
            await read(client, "session://theirs/control?wait=30s")
        took = asyncio.get_running_loop().time() - start
    assert took < SOONER
    assert not server.controls._changes


async def test_wait_on_another_part_is_a_miss(server, named):
    from mcp.shared.exceptions import MCPError

    await tester(server)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        for uri in (
            "workspace://current/url?wait=5s",
            "workspace://current?wait=5s",
            "session://tester/url?wait=5s",
        ):
            with pytest.raises(MCPError, match="a library address takes no query"):
                await read(client, uri)


async def test_the_waiting_items_are_listed_as_templates(server):
    async with Client(server.mcp.server) as client:
        templates = {t.uri_template for t in await client.list_resource_templates()}
    assert {
        "workspace://current/control{?wait}",
        "session://{name}/control{?wait}",
    } <= templates


async def test_get_browser_waits_like_the_resource(server):
    tunnel = await hold(server)
    async with web(server) as client:
        call = asyncio.create_task(
            client.get("/browser?wait=5s", headers={"Sf-Workspace": "w1"})
        )
        await waiting_on(server)
        await asyncio.sleep(0.2)
        assert not call.done()
        hand_back(tunnel)
        response = await call
    assert response.status_code == 200, response.text
    whole = response.json()
    assert whole["control"] == AGENT
    assert whole["workspace"] == "w1" and "live" in whole


async def test_get_browser_waits_up_to_the_cap(server, monkeypatch):
    capped(monkeypatch, 0.2)
    await hold(server)
    async with web(server) as client:
        response, took = await timed(
            client.get("/browser?wait=60s", headers={"Sf-Workspace": "w1"})
        )
    assert response.json()["control"]["state"] == "held"
    assert 0.2 <= took < SOONER
    assert not server.controls._changes


async def test_get_browser_answers_when_the_server_begins_to_stop(server):
    """kubed-mcp's stop event (`mcp.stopping`, set at the stop signal before
    uvicorn drains) answers an open wait, rather than holding the drain."""
    await hold(server)
    async with web(server) as client:
        call = asyncio.create_task(
            timed(client.get("/browser?wait=60s", headers={"Sf-Workspace": "w1"}))
        )
        await waiting_on(server)
        server.mcp.stopping.set()
        response, took = await call
    assert response.json()["control"]["state"] == "held"
    assert took < SOON
    assert not server.controls._changes


@pytest.mark.parametrize(
    "query",
    [
        "wait=5s",
        "wait=0&wait=60s",
        "wait=60s&wait=0",
        "wait=%33s",
        "wait=",
        "wait=&wait=5s",
        "wait=5s&wait",
    ],
)
def test_the_wait_selection_is_kubed_mcps(query):
    """Final review N1: the first ``wait=``, as sent, never percent-decoded."""
    from kubed.mcp._wait import wait_value as theirs

    from kubed.selenium_flow.http import wait

    assert wait.first(query) == theirs(query)


@pytest.mark.parametrize("query", ["wait=0&wait=5s", "wait=%33s"])
async def test_get_browser_reads_the_wait_kubed_mcp_reads(server, query):
    await hold(server)
    async with web(server) as client:
        response, took = await timed(
            client.get(f"/browser?{query}", headers={"Sf-Workspace": "w1"})
        )
    assert response.json()["control"]["state"] == "held" and took < SOONER


def test_no_wait_is_no_wait():
    from kubed.selenium_flow.http import wait

    assert wait.seconds(None) is None


# ---- Task 5: no tool or route waits for control (LIVE-45) -----------------------


async def test_no_tool_or_route_waits_for_control(server, named):
    from kubed.selenium_flow.core.capabilities import CAPABILITIES, Capability

    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        listed = {tool.name for tool in await client.list_tools()}
    assert listed and "await_control" not in listed
    async with web(server) as client:
        posted = await client.post(
            "/browser/await-control", headers={"Sf-Workspace": "w1"}
        )
    assert posted.status_code in (404, 405), posted.text
    assert "waits" not in Capability.__dataclass_fields__
    assert not any(hasattr(row, "waits") for row in CAPABILITIES)


async def test_a_flow_step_naming_await_control_is_an_unknown_tool(
    tmp_path, monkeypatch
):
    calling_as(monkeypatch, "w1")
    server = built(
        monkeypatch,
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}},
    )
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        saved = await client.call_tool(
            "save_flow",
            {"name": "wait", "steps": [{"tool": "await_control"}]},
            raise_on_error=False,
        )
    said = saved.content[0].text
    assert saved.is_error
    assert "there is no tool called 'await_control'" in said
    assert "is not a step" not in said


def test_live_await_cap_is_refused_in_a_config_file(tmp_path):
    from .fakes import loaded

    path = tmp_path / "c.yaml"
    path.write_text("live:\n  await_cap: 90\n")
    with pytest.raises(ValueError, match="await_cap"):
        loaded(["--config-file", str(path)], {})
    with pytest.raises(ValueError, match="--live-await-cap"):
        loaded(["--live-await-cap", "90"], {})


def test_live_await_cap_is_refused_in_the_environment():
    """Final review M4: the variable is refused as the file key and the flag
    are, never silently ignored."""
    from kubed.selenium_flow.config import ConfigError

    with pytest.raises(ConfigError) as caught:
        SeleniumMCP(
            argv=[],
            environ={"GRID_URL": "http://grid.invalid:4444", "LIVE_AWAIT_CAP": "90"},
        )
    text = str(caught.value)
    assert "(env LIVE_AWAIT_CAP): no item reads it any more; " in text
    assert "?wait=" in text


# ---- Task 6: no tool runs as an MCP task (PROT-42) ------------------------------

BEARER = {"Authorization": f"Bearer {TOKEN}"}


async def test_no_tool_runs_as_a_task(server, named):
    registered = await server.mcp.server.list_tools()
    assert registered
    for tool in registered:
        config = getattr(tool, "task_config", None)
        assert config is None or not config.supports_tasks(), tool.name
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        listed = await client.list_tools()
    for tool in listed:
        execution = getattr(tool, "execution", None)
        support = getattr(execution, "task_support", None) if execution else None
        assert support in (None, "forbidden"), (tool.name, support)


async def test_a_client_sent_carried_header_names_nothing(token_server):
    """A `sf-carried-*` header a client sends is no workspace, pin or
    principal: the call acts as its own request says."""
    forged = {
        "sf-carried-workspace": "w2",
        "sf-carried-session": "x",
        "sf-carried-principal": (
            '{"kind": "oidc", "subject": "sub-x", "username": "spoofed"}'
        ),
    }
    async with over_http(
        token_server, "http://test/mcp?workspace=w1", headers={**BEARER, **forged}
    ) as client:
        result = await client.call_tool("read_resource", {"uri": "workspace://current"})
    said = json.loads(result.content[0].text)
    assert said["workspace"] == "w1"
    # The token's own session, not the forged pin or the forged JWT's.
    assert said["session"] == "admin"
    assert "spoofed" not in result.content[0].text
    assert "sub-x" not in result.content[0].text


def test_no_text_a_model_reads_names_await_control():
    """`await_control` and `await-control` are gone from every file a model reads."""
    root = Path(__file__).resolve().parent.parent
    golden = root / "tests" / "golden"
    files = [root / "README.md"]
    files += [f for f in (root / "plugin").rglob("*") if f.is_file()]
    files += [
        f
        for pattern in ("plugin-*", "tools-*", "openapi*")
        for f in golden.glob(pattern)
    ]
    named = [
        str(f.relative_to(root))
        for f in files
        if re.search(r"await[_-]control", f.read_text(errors="ignore"))
    ]
    assert not named, named
    from kubed.selenium_flow.mcp import instructions

    assert not re.search(
        r"await[_-]control", json.dumps(vars(instructions), default=str)
    )
