"""`await_control`: wait for the person to hand back, and hear what they did
(spec 2026-10-27-live-control, rulings 4, 6, 8, 15-17, 29-31, R1-R6).

Through a real `fastmcp.Client` on the server (in memory, and over streamable
HTTP where the headers matter) and through the ASGI app for the long poll.
Every conversation is bounded, so a wait that never ends fails by name.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request
from fastmcp_tasks import call_tool_task

from kubed.selenium_flow import faults
from kubed.selenium_flow.core.capabilities import ENDPOINTS
from kubed.selenium_flow.flows.document import InvalidFlow, step_schemas, validate
from kubed.selenium_flow.http import answer as answer_module
from kubed.selenium_flow.live.control import (
    ENDED,
    NOBODY,
    STILL,
    STOPPING,
    await_control,
)
from kubed.selenium_flow.mcp import clients as clients_module
from kubed.selenium_flow.mcp import waiting
from kubed.selenium_flow.principal import Principal
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace import locks

from .conftest import TOKEN, calling_as
from .fakes import held, loaded, record_of, seated, shared_of, untabbed

pytestmark = pytest.mark.unit

GRID = "g1"
SOON = 5
# As the pages are heard: raw, credentials and all, oldest first.
PAGES = [
    {"url": "https://u:pw@idp.example/login?code=s3cret#top", "title": "Sign in"},
    {"url": "https://u:pw@app.example/home?tab=2", "title": "Home"},
]
VISITED = [
    {"url": "https://idp.example/login", "title": "Sign in"},
    {"url": "https://app.example/home?tab=2", "title": "Home"},
]
OUTLINE = {
    "url": "https://app.example/home?tab=2",
    "title": "Home",
    "count": 1,
    "total": 1,
    "elements": [{"role": "button", "name": "Go", "css": "#go"}],
}
HISTORY = [{"origin": "https://a.test", "url": "https://a.test/", "at": 1.0}]
HHMM = r"\d\d:\d\d"
# The session a caller naming `w1` and no session reaches: its own, `default`.
W1 = "w1/default"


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
        raise AssertionError("await_control opened a browser")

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


def cancelled(server, monkeypatch) -> asyncio.Event:
    """Set once a wait for the hand-back is cancelled. A task's status says
    ``cancelled`` a moment before the worker cancels the coroutine running it."""
    event = asyncio.Event()
    wait = server.controls.wait

    async def waiting(workspace, timeout):
        try:
            return await wait(workspace, timeout)
        except asyncio.CancelledError:
            event.set()
            raise

    monkeypatch.setattr(server.controls, "wait", waiting)
    return event


def answered_at_once(server, monkeypatch) -> list[str]:
    """The kind of each wait for the hand-back, failing any wait that suspends.

    A wait that finishes on its first step never gave the loop away, so it
    answered at once however slow the runner is."""
    kinds = []
    wait = server.controls.wait

    async def at_once(workspace, timeout):
        step = wait(workspace, timeout)
        try:
            step.send(None)
        except StopIteration as done:
            kinds.append(done.value.kind)
            return done.value
        step.close()
        raise AssertionError("the wait for the hand-back suspended")

    monkeypatch.setattr(server.controls, "wait", at_once)
    return kinds


def hand_back(tunnel):
    tunnel.mode = "watch"
    tunnel.on_mode()


async def hold(server, who="alex"):
    return await asyncio.to_thread(held, server.tunnels, W1, who, "control", GRID)


def legacy(server):
    return Client(server.mcp.server, mode="legacy")


# ---- the blocking path -----------------------------------------------------


async def test_it_returns_with_the_summary_the_moment_the_person_hands_back(
    server, named, monkeypatch
):
    tunnel = await hold(server)
    began = entered(server, monkeypatch)
    async with asyncio.timeout(SOON), legacy(server) as client:
        call = asyncio.create_task(client.call_tool("await_control"))
        await began.wait()
        await asyncio.sleep(0.05)
        assert not call.done()
        hand_back(tunnel)
        result = await call
        # Said by this answer, so the next result has nothing to add. (The
        # client's exit stops the server, which forgets every hand-back.)
        assert server.controls.notice(W1) is None
    summary = result.structured_content
    assert summary["handed_back"] is True and summary["ended"] is False
    control = summary["control"]
    assert control["who"] == ["alex"]
    assert isinstance(control["held_for"], int) and control["held_for"] >= 0
    assert {"since", "until"} <= set(control)
    assert summary["page"] == {"url": OUTLINE["url"], "title": "Home"}
    assert summary["visited"] == VISITED
    assert summary["dropped"] == 0
    assert summary["outline"] == {
        "count": 1, "total": 1, "elements": OUTLINE["elements"],
    }
    assert re.fullmatch(
        rf"alex handed back at {HHMM} UTC after \d+s; .+", summary["message"]
    )
    assert "visited" in summary["message"]
    # Ruling 29: nothing to History, and the page was read, not reopened.
    assert shared_of(server.store, "w1").history == HISTORY
    assert server.browser.read == [GRID] and server.browser.opened == 0


def test_a_hand_back_keeps_the_tab_moves_its_read_followed(server, monkeypatch):
    follows = iter([
        {},
        {
            "opened": [{"tab": "t2", "url": "https://pay.example.test/?k=s3cret"}],
            "closed": ["t3"],
            "tab": "t2",
            "url": OUTLINE["url"],
            "title": "Home",
            "in_frame": False,
        },
    ])
    monkeypatch.setattr(
        server.actions, "check_tabs", lambda sid: next(follows, {})
    )
    summary = server.workspaces.handed_back(W1, None)
    assert summary["tab"] == "t2"
    assert summary["opened"] == [
        {"tab": "t2", "url": "https://pay.example.test/?k=s3cret"}
    ]
    assert summary["closed"] == ["t3"]
    assert summary["page"] == {"url": OUTLINE["url"], "title": "Home"}


def test_a_hand_back_with_no_tab_move_says_none(server):
    summary = server.workspaces.handed_back(W1, None)
    assert not {"tab", "opened", "closed"} & set(summary)


async def test_the_blocking_call_sends_progress_and_answers_at_the_cap(
    server, named, monkeypatch
):
    await hold(server, who="admin")
    monkeypatch.setattr(server.settings.live, "await_cap", 0.2)
    seen = []

    async def progressed(progress, total, message):
        seen.append((progress, total, message))

    async with asyncio.timeout(SOON), legacy(server) as client:
        result = await client.call_tool("await_control", progress_handler=progressed)
        # Still held: the episode is the person's, not the waiter's.
        assert server.controls.notice(W1)["state"] == "held"
    summary = result.structured_content
    assert summary["handed_back"] is False and summary["ended"] is False
    assert summary["message"] == "still in a person's control; call again."
    assert summary["message"] == STILL.format(who="a person")
    assert summary["control"]["who"] == ["a person"]
    assert "page" not in summary and "outline" not in summary
    assert seen, "no progress was sent"
    assert seen[0][1] == pytest.approx(0.2)
    assert "a person" in seen[0][2]


async def test_the_notice_never_rewrites_its_answer(server, named, monkeypatch):
    """`Notices` would add the held notice to a cap's answer and replace its
    own ``control``: await_control says control itself."""
    await hold(server)
    monkeypatch.setattr(server.settings.live, "await_cap", 0.2)
    async with asyncio.timeout(SOON), legacy(server) as client:
        result = await client.call_tool("await_control")
    control = result.structured_content["control"]
    assert "hint" not in control and control["state"] == "held"
    assert [c.text for c in result.content if c.type == "text"] == [
        result.content[0].text
    ]
    assert "has control of this browser" not in result.content[0].text


async def test_nobody_in_control_answers_at_once(server, named, monkeypatch):
    waits = answered_at_once(server, monkeypatch)
    async with asyncio.timeout(SOON), legacy(server) as client:
        result = await client.call_tool("await_control")
    assert waits == ["nobody"]
    summary = result.structured_content
    assert summary["handed_back"] is False and summary["control"] is None
    assert summary["page"] == {"url": OUTLINE["url"], "title": "Home"}
    assert summary["message"] == NOBODY
    assert NOBODY == "nobody has control of this browser: carry on."
    assert shared_of(server.store, "w1").history == HISTORY


async def test_a_held_notice_is_said_by_await_control(server, named):
    server.store.update(
        W1, lambda r: replace(r, reopened={"browser": GRID, "cause": "reaped", "report": None}))
    async with asyncio.timeout(SOON), legacy(server) as client:
        result = await client.call_tool("await_control")
    assert result.structured_content["reopened"] == {
        "cause": "reaped", "message": faults.REOPENED["reaped"]}
    assert record_of(server.store, "w1").reopened == {}


async def test_an_unsaid_hand_back_is_returned_once(server, named):
    tunnel = await hold(server)
    hand_back(tunnel)
    async with asyncio.timeout(SOON), legacy(server) as client:
        first = await client.call_tool("await_control")
        assert server.controls.notice(W1) is None
        second = await client.call_tool("await_control")
    assert first.structured_content["handed_back"] is True
    assert first.structured_content["control"]["who"] == ["alex"]
    assert second.structured_content["handed_back"] is False
    assert second.structured_content["message"] == NOBODY


async def test_a_browser_that_ended_is_said_not_reopened(server, named, monkeypatch):
    await hold(server)
    began = entered(server, monkeypatch)
    async with asyncio.timeout(SOON), legacy(server) as client:
        call = asyncio.create_task(client.call_tool("await_control"))
        await began.wait()
        server.browser.alive.clear()
        server.controls.ended(GRID)  # `session.ended`
        result = await call
    summary = result.structured_content
    assert summary["handed_back"] is True and summary["ended"] is True
    assert "page" not in summary and "outline" not in summary
    assert summary["message"] == ENDED.format(who="alex")
    assert summary["message"] == (
        "the browser ended while alex had control: call open_session."
    )
    assert server.browser.opened == 0 and server.browser.read == []


# ---- as a task ---------------------------------------------------------------


async def test_a_tasks_client_gets_a_task_and_the_summary_at_the_hand_back(
    server, named, monkeypatch
):
    tunnel = await hold(server)
    began = entered(server, monkeypatch)
    # The cap is the blocking path's: a task waits until the hand-back.
    monkeypatch.setattr(server.settings.live, "await_cap", 0.2)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        task = await call_tool_task(client, "await_control")
        await began.wait()
        await asyncio.sleep(0.4)
        assert (await task.status()).status == "working"
        assert task.create_result.poll_interval_ms == 1000
        hand_back(tunnel)
        result = await task.result()
    assert result.structured_content["handed_back"] is True
    assert result.structured_content["visited"] == VISITED


async def test_a_cancelled_wait_leaves_the_episode_holding(server, named, monkeypatch):
    tunnel = await hold(server)
    stopped = cancelled(server, monkeypatch)
    began = entered(server, monkeypatch)
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        task = await call_tool_task(client, "await_control")
        await began.wait()
        await task.cancel()
        for _ in range(100):
            if (await task.status()).status == "cancelled":
                break
            await asyncio.sleep(0.02)
        assert (await task.status()).status == "cancelled"
        await stopped.wait()
        assert server.controls.notice(W1)["state"] == "held"
        hand_back(tunnel)
        # Nobody heard it: the hand-back is still to be said.
        assert server.controls.notice(W1)["state"] == "handed_back"



async def test_a_hand_back_heard_by_a_wait_being_cancelled_is_still_to_be_said(
    server, monkeypatch
):
    """A task is marked cancelled before its coroutine is: a hand-back landing
    in between wakes the wait, and the cancel lands while the page is read."""
    tunnel = await hold(server)
    reading, release = threading.Event(), threading.Event()

    def outline(_sid, **_kw):
        reading.set()
        release.wait(SOON)
        return dict(OUTLINE)

    monkeypatch.setattr(server.actions, "outline", outline)
    async with asyncio.timeout(SOON):
        waiter = asyncio.create_task(
            await_control(server.controls, server.workspaces, W1, cap=None)
        )
        await asyncio.sleep(0)
        hand_back(tunnel)
        assert await asyncio.to_thread(reading.wait, SOON)
        waiter.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    assert server.controls.notice(W1)["state"] == "handed_back"

@contextmanager
def turn_held():
    """A call holding the session's turn on the lock, from another thread, as
    a long `assert` would. Taken once control is held: a grant waits for the
    calls that asked before it (ruling 14)."""
    holding, release = threading.Event(), threading.Event()

    def call():
        with locks.driving(GRID):
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    assert holding.wait(5), "the call never took its turn"
    try:
        yield
    finally:
        release.set()
        thread.join(5)


async def test_stopping_the_server_releases_a_waiting_task(server, named, monkeypatch):
    """Docket's worker waits for its running tasks at shutdown: the controls
    must let go of every waiter before it does, and the waiter must answer
    without reading the page - a read waits its turn behind the call holding
    the lock - or a stop hangs."""
    await hold(server)
    began = entered(server, monkeypatch)
    callers: list[str] = []
    real_stop = server.controls.stop

    def stop():
        callers.append(inspect.stack()[1].function)
        return real_stop()

    monkeypatch.setattr(server.controls, "stop", stop)
    async with asyncio.timeout(SOON):
        held_turn = turn_held()
        held_turn.__enter__()
        client = Client(server.mcp.server)
        await client.__aenter__()
        try:
            await call_tool_task(client, "await_control")
            await began.wait()
        finally:
            start = time.monotonic()
            try:
                await client.__aexit__(None, None, None)
            finally:
                stopped = time.monotonic() - start
                held_turn.__exit__(None, None, None)
    assert stopped < 2
    assert server.browser.read == []
    # Docket's worker drains only after `before_drain` let the waiters go.
    assert callers[0] == "release_waiters"


async def test_a_waiter_let_go_by_a_stop_says_so_and_reads_nothing(
    server, named, monkeypatch
):
    await hold(server)
    began = entered(server, monkeypatch)
    async with asyncio.timeout(SOON), legacy(server) as client:
        call = asyncio.create_task(client.call_tool("await_control"))
        await began.wait()
        with turn_held():
            server.controls.stop()
            result = await call
        server.controls.start()
    summary = result.structured_content
    assert summary["handed_back"] is False and summary["message"] == STOPPING
    assert summary["control"]["who"] == ["alex"]
    assert "page" not in summary and server.browser.read == []


async def test_a_page_that_cannot_be_read_is_said_and_the_hand_back_spent(
    server, named, monkeypatch, caplog
):
    def unreadable(sid, **_kw):
        raise RuntimeError(f"no page at https://app.example/secret on {sid}")

    monkeypatch.setattr(server.actions, "outline", unreadable)
    hand_back(await hold(server))
    caplog.set_level(logging.DEBUG)
    async with asyncio.timeout(SOON), legacy(server) as client:
        result = await client.call_tool("await_control")
        assert server.controls.notice(W1) is None  # said by this answer
    summary = result.structured_content
    assert summary["handed_back"] is True
    assert "app.example/secret" in summary["page_error"]
    assert "page" not in summary and "outline" not in summary
    assert summary["visited"] == VISITED
    assert summary["message"].startswith("alex handed back at ")
    logged = [
        r.getMessage() for r in caplog.records
        if r.name == "kubed.selenium_flow.workspace.workspaces"
    ]
    assert any("could not be read" in line for line in logged)
    for line in logged:
        assert GRID not in line and "app.example" not in line and "Home" not in line


# ---- the workspace, carried to the worker ------------------------------------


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


async def test_the_workspace_reaches_the_worker_from_the_query(server):
    """``?workspace=`` is lost to the worker (R3): it is carried in a private
    header set at submission, overwriting one the client sent (ruling 31)."""
    hand_back(await hold(server))
    async with over_http(
        server,
        "http://test/mcp?workspace=w1",
        headers={clients_module.CARRIED: "w2"},
    ) as client:
        task = await call_tool_task(client, "await_control")
        result = await task.result()
    summary = result.structured_content
    assert summary["handed_back"] is True
    assert summary["control"]["who"] == ["alex"]


async def test_x_workspace_reaches_the_worker(server):
    """Named at submission and carried, as Sf-Workspace is (ruling 9)."""
    hand_back(await hold(server, who="drk"))
    async with over_http(server, "http://test/mcp", headers={"X-Workspace": "w1"}) as client:
        task = await call_tool_task(client, "await_control")
        result = await task.result()
    assert result.structured_content["handed_back"] is True
    assert result.structured_content["control"]["who"] == ["drk"]


async def test_a_request_naming_two_workspaces_is_refused_at_submission(server):
    """The worker sees only headers: a task let through would take the header
    for an answer and drop the URL's name, where a request is refused."""
    async with over_http(
        server,
        "http://test/mcp?workspace=w1",
        headers={"Sf-Workspace": "w2"},
    ) as client:
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(client, "await_control")
        with pytest.raises(ToolError, match="name your workspace once"):
            await client.call_tool("await_control")


async def test_x_workspace_names_the_workspace_over_mcp(server):
    hand_back(await hold(server, who="drk"))
    async with over_http(server, "http://test/mcp", headers={"X-Workspace": "w1"}, mode="legacy") as client:
        assert await client.list_tools()
        result = await client.call_tool("await_control")
    assert result.structured_content["handed_back"] is True
    assert result.structured_content["control"]["who"] == ["drk"]


async def test_a_task_with_an_old_header_is_refused_at_submission(server):
    async with over_http(server, "http://test/mcp?workspace=w1", headers={"X-Browser": "chrome"}) as client:
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(client, "await_control")


async def test_the_carried_header_is_ignored_on_a_request(server):
    """Read only where there is no request: a client cannot name a workspace
    with it."""
    async with over_http(
        server,
        "http://test/mcp",
        headers={clients_module.CARRIED: "w1"},
        mode="legacy",
    ) as client:
        result = await client.call_tool("await_control", raise_on_error=False)
    assert result.is_error
    assert "name your workspace" in result.content[0].text


async def test_a_submission_naming_no_workspace_is_refused(server):
    """Refused at submission, as the tool would refuse it inline: a worker
    has nothing to say it with, and must never invent a name."""
    hand_back(await asyncio.to_thread(held, server.tunnels, "stdio/default", "alex", "control"))
    async with over_http(server, "http://test/mcp") as client:
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(client, "await_control")
        with pytest.raises(ToolError, match="name your workspace"):
            await client.call_tool("await_control")


async def test_a_worker_with_no_carried_name_is_unnamed_never_stdio(
    server, monkeypatch
):
    """Should a task ever reach its worker without the carried name, the
    snapshot's own Sf-Workspace does not name it and neither does stdio."""

    async def through(self, context, call_next):
        return await call_next(context)

    monkeypatch.setattr(clients_module.Carry, "on_call_tool", through)
    hand_back(await asyncio.to_thread(held, server.tunnels, "stdio/default", "alex", "control"))
    hand_back(await hold(server))
    async with over_http(
        server, "http://test/mcp", headers={"Sf-Workspace": "w1"}
    ) as client:
        task = await call_tool_task(client, "await_control")
        with pytest.raises(ToolError, match="name your workspace"):
            await task.result()
        assert server.controls.notice(W1)["state"] == "handed_back"


async def test_a_task_over_stdio_is_still_stdio(server):
    """No HTTP request behind the task at all: one process, one client, and
    the stdio name is right."""
    hand_back(await asyncio.to_thread(held, server.tunnels, "stdio/default", "alex", "control"))
    async with asyncio.timeout(SOON), Client(server.mcp.server) as client:
        result = await (await call_tool_task(client, "await_control")).result()
    assert result.structured_content["handed_back"] is True
    assert result.structured_content["control"]["who"] == ["alex"]


async def test_every_task_tool_is_carried_and_no_tool_hears_a_client_s_header(server):
    """Which calls carry is read off each tool's own task config, so a task
    tool not marked `waits` cannot let a client's header into its worker; and
    the header a client sent is dropped from every call, task or not."""

    @server.mcp.tool(task=waiting.TASK)
    async def whose() -> dict:
        return {"workspace": clients_module.caller().name}

    @server.mcp.tool
    def heard() -> dict:
        return {"carried": get_http_request().headers.get(clients_module.CARRIED)}

    async with over_http(
        server,
        "http://test/mcp?workspace=w1",
        headers={clients_module.CARRIED: "w2"},
    ) as client:
        tasked = await (await call_tool_task(client, "whose")).result()
        plain = await client.call_tool("heard")
    assert tasked.structured_content == {"workspace": "w1"}
    assert plain.structured_content == {"carried": None}


# ---- the principal reaches the worker (WS-82, WS-84) ---------------------------

BEARER = {"Authorization": f"Bearer {TOKEN}"}
SPOOFED = '{"kind": "oidc", "subject": "sub-x", "username": "spoofed"}'
FIRST = Principal("oidc", subject="sub-a", username="first")


async def held_in(server, name, who="alex"):
    """Control held on ``w1``'s session ``name``, its browser live."""
    key = seated(server.store, "w1", name, session_id=GRID)
    return await asyncio.to_thread(held, server.tunnels, key, who, "control", GRID)


async def test_the_tokens_task_waits_on_its_own_session(token_server):
    """The worker's token comes back without its principal: `Carry` carries
    it, so an unnamed task waits on `w1/admin`, and a copy the client sent is
    dropped."""
    hand_back(await held_in(token_server, "admin"))
    async with over_http(
        token_server,
        "http://test/mcp?workspace=w1",
        headers={**BEARER, clients_module.CARRIED_PRINCIPAL: SPOOFED},
    ) as client:
        result = await (await call_tool_task(client, "await_control")).result()
    assert result.structured_content["handed_back"] is True
    assert result.structured_content["control"]["who"] == ["alex"]


async def test_a_jwts_task_waits_on_its_own_session_and_may_name_it(
    token_server, monkeypatch
):
    """As a JWT's verifier would give it: its own name and its subject reach
    the worker, so it waits on `w1/first`, and naming that session is not
    refused as another subject's."""
    real = clients_module.principal

    def verified():
        try:
            get_http_request()
        except RuntimeError:
            return real()
        return FIRST

    monkeypatch.setattr(clients_module, "principal", verified)
    hand_back(await held_in(token_server, "first"))
    token_server.store.update("w1/first", lambda r: replace(r, holder="sub-a"))
    async with over_http(
        token_server, "http://test/mcp?workspace=w1", headers=BEARER
    ) as client:
        unnamed = await (await call_tool_task(client, "await_control")).result()
        hand_back(await held_in(token_server, "first", who="drk"))
        named = await (
            await call_tool_task(client, "await_control", {"session": "first"})
        ).result()
    assert unnamed.structured_content["control"]["who"] == ["alex"]
    assert named.structured_content["handed_back"] is True
    assert named.structured_content["control"]["who"] == ["drk"]


async def test_a_carried_principal_the_client_sent_is_ignored(server):
    """On an open server nothing is carried: a worker given a client's copy
    would take another's subject."""

    @server.mcp.tool(task=waiting.TASK)
    async def who() -> dict:
        principal = clients_module.caller().principal
        return {"principal": principal.status() if principal else None}

    @server.mcp.tool
    def plain() -> dict:
        principal = clients_module.caller().principal
        return {"principal": principal.status() if principal else None}

    async with over_http(
        server,
        "http://test/mcp?workspace=w1",
        headers={clients_module.CARRIED_PRINCIPAL: SPOOFED},
    ) as client:
        tasked = await (await call_tool_task(client, "who")).result()
        inline = await client.call_tool("plain")
    assert tasked.structured_content == {"principal": None}
    assert inline.structured_content == {"principal": None}


# ---- the long poll -------------------------------------------------------------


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


async def test_the_long_poll_answers_the_same_summary(server, monkeypatch):
    tunnel = await hold(server)
    began = entered(server, monkeypatch)
    async with web(server) as client:
        call = asyncio.create_task(
            client.post("/browser/await-control", headers={"Sf-Workspace": "w1"})
        )
        await began.wait()
        await asyncio.sleep(0.05)
        assert not call.done()
        hand_back(tunnel)
        response = await call
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["handed_back"] is True and summary["ended"] is False
    assert summary["control"]["who"] == ["alex"]
    assert summary["visited"] == VISITED
    assert summary["page"] == {"url": OUTLINE["url"], "title": "Home"}
    assert "control of this browser" not in response.text  # no notice on HTTP
    assert shared_of(server.store, "w1").history == HISTORY


async def test_the_long_poll_answers_at_the_cap(server, monkeypatch):
    await hold(server)
    monkeypatch.setattr(server.settings.live, "await_cap", 0.2)

    def no_thread(*_args, **_kwargs):
        raise AssertionError("the long poll held a worker thread")

    # It waits on the loop: a long poll that held one of the forty worker
    # threads would starve every other call while it waited.
    monkeypatch.setattr(answer_module, "run_in_threadpool", no_thread)
    async with web(server) as client:
        response = await client.post(
            "/browser/await-control", headers={"Sf-Workspace": "w1"}
        )
    assert response.status_code == 200, response.text
    assert response.json()["handed_back"] is False
    assert response.json()["message"] == "still in alex's control; call again."


# ---- what it is not -------------------------------------------------------------


async def test_it_is_not_a_flow_step(server):
    tools = {}
    for name in sorted(set(ENDPOINTS.values())):
        tools[name] = (await server.mcp.get_tool(name)).parameters or {}
    document = {"description": "Wait", "steps": [{"tool": "await_control"}]}
    with pytest.raises(InvalidFlow, match="await_control is not a step") as refused:
        validate(document, step_schemas(tools))
    assert "A flow cannot wait for a person" in str(refused.value)
    assert "await_control" not in step_schemas(tools)


def test_the_cap_is_at_least_thirty():
    assert loaded([], {})[0].live.await_cap == 90
    assert loaded([], {"LIVE_AWAIT_CAP": "30"})[0].live.await_cap == 30
    with pytest.raises(ValueError, match=r"live\.await_cap"):
        loaded([], {"LIVE_AWAIT_CAP": "10"})
