"""Reading a session: the context lists every session, `session://{name}` reads
a named one, and capture is kept and read per session (WS-89, WS-73, CAP-81)."""

from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError

from kubed.selenium_flow.workspace import sessions
from kubed.selenium_flow.workspace.store import MemoryStore
from kubed.selenium_flow.workspace.workspaces import CONTEXT_KEYS

from .capture_events import log, nav_started, settled
from .conftest import NAMED, NAMED_KEY, calling_as
from .fakes import record_of, seated, shared_of

pytestmark = pytest.mark.unit

A_SITE = "https://a.example.test/"
B_SITE = "https://b.example.test/"
TESTER = sessions.key_of(NAMED, "tester")


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class AliveGrid:
    """Every browser lives; nothing else is asked of it."""

    def is_alive(self, session_id):
        return True

    def files(self, session_id):
        return []


def visit(url, session):
    return {
        "origin": url.rstrip("/"),
        "url": url,
        "at": time.time(),
        "session": session,
    }


@pytest.fixture
def server(data_server, monkeypatch):
    """The named workspace with its default open on `A_SITE` and `tester` on
    `B_SITE`, both capturing."""
    data_server.workspaces.actions.grid = AliveGrid()
    clock = Clock()
    store = MemoryStore(clock=clock)
    data_server.workspaces.store = store
    data_server.clock = clock
    seated(
        store,
        NAMED,
        session_id="s1",
        settings={"capture": True},
        history=[visit(B_SITE, "tester"), visit(A_SITE, "default")],
    )
    seated(
        store,
        NAMED,
        "tester",
        session_id="s2",
        settings={"capture": True},
    )
    calling_as(monkeypatch, NAMED)
    return data_server


async def heard(server, key, session_id, text):
    """``text`` logged in ``session_id``, landed: with a data dir the catalogue
    is active, so capture holds the events until the scrubber's read lands."""
    capture = server.capture
    capture.attached(key, session_id, "chrome", f"top-{session_id}", again=False)
    for method, params in (nav_started("https://a.test/"), log(text, level="error")):
        capture.ingest(key, session_id, method, params)
    await settled(capture, session_id)


async def read(server, uri):
    async with Client(server.mcp.server) as c:
        return json.loads((await c.read_resource(uri))[0].text)


def test_the_context_lists_every_session_main_first(server):
    context = server.workspaces.describe(_caller())
    assert context["session"] == "default" and context["main"] is True
    assert [
        (s["name"], s["main"], s["live"], s["url"]) for s in context["sessions"]
    ] == [
        ("default", True, True, A_SITE),
        ("tester", False, True, B_SITE),
    ]
    assert {"session", "main", "sessions"} <= set(CONTEXT_KEYS)
    # The caller's own session describes itself, wherever it is pinned.
    there = server.workspaces.describe(_caller("tester"))
    assert (there["session"], there["main"], there["url"]) == ("tester", False, B_SITE)
    assert there["sessions"] == context["sessions"]
    part = server.workspaces.describe_part(_caller("tester"), "session")
    assert part == {"workspace": NAMED, "session": "tester"}


def stored(store):
    """Every record in full, by key."""
    return {
        **store.records(),
        **store.sessions_of(NAMED),
    }


def test_reading_the_context_makes_no_record_and_refuses_an_unopened_session(server):
    store = server.workspaces.store
    before = stored(store)
    with pytest.raises(ValueError, match="no such session"):
        server.workspaces.describe(_caller("typo"))
    assert stored(store) == before


async def test_reading_a_named_session_leaves_the_records_as_they_were(server):
    store = server.workspaces.store
    before = stored(store)
    await read(server, "session://tester")
    await read(server, "session://tester/console")
    assert stored(store) == before
    assert shared_of(store, NAMED).sessions == ["default", "tester"]


async def test_session_resource_reads_a_named_session(server):
    tester = await read(server, "session://tester")
    assert (tester["session"], tester["main"], tester["url"]) == (
        "tester",
        False,
        B_SITE,
    )
    default = await read(server, "session://default")
    assert (default["session"], default["main"], default["url"]) == (
        "default",
        True,
        A_SITE,
    )
    assert default["workspace"] == tester["workspace"] == NAMED
    # Downloads are a folder, read as its index (Decided 11).
    assert await read(server, "session://tester/downloads/_index.json") == []


async def test_session_name_resource_for_an_unknown_name_is_not_found(server):
    for uri in (
        "session://nobody",
        "session://nobody/console",
        "session://nobody/network",
        "session://nobody/downloads/_index.md",
    ):
        with pytest.raises(MCPError) as missing:
            await read(server, uri)
        # kubed-mcp's miss, with the reason (#280).
        assert missing.value.error.message == (
            f"Resource not found: {uri!r}: no such session in workspace "
            f"{NAMED!r}: workspace://current lists them"
        ), uri
    assert record_of(server.workspaces.store, NAMED, "nobody") is None


async def test_capture_is_kept_per_session(server):
    await heard(server, NAMED_KEY, "s1", "from the default")
    await heard(server, TESTER, "s2", "from tester")
    texts = lambda view: [e["text"] for e in view["entries"]]  # noqa: E731
    assert texts(await read(server, "workspace://console")) == ["from the default"]
    assert texts(await read(server, "session://tester/console")) == ["from tester"]
    assert texts(await read(server, "session://default/console")) == [
        "from the default"
    ]
    network = await read(server, "session://tester/network")
    assert network["requests"] == []
    narrowed = await read(server, "session://tester/console/error")
    assert texts(narrowed) == ["from tester"]
    assert (await read(server, "session://tester"))["captured"]["errors"] == 1
    assert (await read(server, "workspace://current"))["captured"]["errors"] == 1


async def test_a_sub_sessions_capture_lasts_as_its_record(server):
    await heard(server, TESTER, "s2", "from tester")
    capture = server.capture
    assert capture.counts(TESTER) is not None
    server.clock.now += 3601
    with pytest.raises(MCPError) as gone:
        await read(server, "session://tester/console")
    assert "no such session" in gone.value.error.message
    assert capture.counts(TESTER) is None, "the buffer goes with the record"
    await heard(server, NAMED_KEY, "s1", "default")
    server.workspaces.forget(NAMED)
    assert capture.counts(NAMED) is None
    assert record_of(server.workspaces.store, NAMED) is None


async def test_a_recreated_sub_session_starts_with_no_capture(server):
    await heard(server, TESTER, "s2", "old")
    server.clock.now += 3601
    server.workspaces.session_of(_caller(), "tester", opening=True)
    assert server.capture.counts(TESTER) is None


def test_site_data_orders_by_the_callers_sessions_own_history(server):
    from kubed.selenium_flow.mcp import resources

    store = server.workspaces.store
    jar = {
        "cookies": [
            {"name": "n", "value": "1", "domain": "a.example.test"},
            {"name": "n", "value": "1", "domain": "b.example.test"},
        ]
    }
    store.update(TESTER, lambda r: r.with_site_data(jar))
    store.update(NAMED_KEY, lambda r: r.with_site_data(jar))
    # The default went to a last: read as every session's, a would lead.
    store.update(
        NAMED,
        lambda r: replace(
            r,
            history=[visit(A_SITE, "default"), visit(B_SITE, "tester")],
        ),
    )

    def sites(session):
        listing = resources.site_listing(server.workspaces, _caller(session))
        return [row["site"] for row in listing["sites"]]

    assert sites("tester") == ["b.example.test", "a.example.test"]
    assert sites(None) == ["a.example.test", "b.example.test"]


def _caller(session=None):
    from kubed.selenium_flow.workspace.workspaces import Caller

    params = {"workspace": [NAMED]}
    if session:
        params["session"] = [session]
    return Caller.from_request(params, {})


async def test_a_named_sessions_console_and_network_honour_their_path(server):
    """The same narrowing and refusals as workspace://console and /network."""
    await heard(server, TESTER, "s2", "from tester")
    for tail, says in (
        ("console/bogus", "level is one of"),
        ("console/all/9", "1 to 5"),
        ("network/bogus/1", "filter is one of"),
        ("network/all/0", "1 to 5"),
    ):
        with pytest.raises(MCPError, match=says):
            await read(server, "session://tester/" + tail)
    errors = await read(server, "session://tester/console/error")
    assert [e["text"] for e in errors["entries"]] == ["from tester"]
    assert (await read(server, "session://tester/console/warn"))["entries"] == []
    assert "entries" in await read(server, "session://tester/console")
    assert "requests" in await read(server, "session://tester/network/failed")
    assert "requests" in await read(server, "session://tester/network")
