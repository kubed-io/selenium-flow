"""The Captured tab's API: console, network, a request, its body, the live tail,
and the capture fields of a workspace row."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.core.actions import BODY_CAP
from kubed.selenium_flow.http.admin import capture as admin_capture
from kubed.selenium_flow.workspace import sessions

from .capture_events import done, log, nav_started, req, settled
from .conftest import TOKEN
from .fakes import TOKEN_SESSION, seated

pytestmark = pytest.mark.unit

AUTH = {"Authorization": f"Bearer {TOKEN}"}


class SilentGrid:
    """A Grid that fails the test if anything is put to it."""

    def __getattr__(self, name):
        def ask(*args, **kwargs):
            raise AssertionError(f"the Grid was asked: {name}")

        return ask


# The key of the session `ws`'s admin routes and unnamed calls reach: its head,
# `default`, the one `fed` seats.
WS = "ws/default"


def feed(capture, *events, workspace=WS):
    for method, params in events:
        capture.ingest(workspace, "s1", method, params)


@pytest.fixture
def server(data_server):
    data_server.workspaces.actions.grid = SilentGrid()
    data_server.actions.grid = data_server.workspaces.actions.grid
    return data_server


def fail_in(server, workspace):
    """``workspace``'s session key has attached and seen a failed request."""
    server.capture.attached(workspace, "s1", "chrome", "top-1", again=False)
    feed(
        server.capture,
        nav_started("https://a.test/"),
        log("Uncaught TypeError", level="error", type="javascript"),
        req("r1", "https://a.test/api", initiator="fetch"),
        done("r1", 500),
        workspace=workspace,
    )
    asyncio.run(settled(server.capture, "s1"))


@pytest.fixture
def fed(server):
    """Workspace `ws` captures, holds no live browser, and has seen a failure."""
    seated(server.workspaces.store, "ws", settings={"capture": True})
    fail_in(server, WS)
    return server


@pytest.fixture
def plain(server):
    seated(server.workspaces.store, "plain", settings={})


@pytest.fixture
def admin_app(server):
    return server.mcp.server.http_app()


@pytest.fixture
def admin_client(admin_app):
    return TestClient(admin_app)


def test_captured_console_reads_the_buffer_and_mints_a_signed_tail(admin_client, fed):
    r = admin_client.get(
        "/admin/workspaces/ws/console?level=error&session=default", headers=AUTH
    )
    assert (
        r.status_code == 200 and r.json()["entries"][0]["text"] == "Uncaught TypeError"
    )
    tail = r.json()["tail_url"]
    # Always naming its session, so it opens that one whichever heads the list.
    assert (
        tail.startswith("/admin/workspaces/ws/tail?session=default&exp=")
        and "&sig=" in tail
    )


def test_network_lists_one_request_and_opens_it(admin_client, fed):
    listing = admin_client.get(
        "/admin/workspaces/ws/network?filter=failed&session=default", headers=AUTH
    ).json()
    assert [r["id"] for r in listing["requests"]] == ["1.1"] and "tail_url" in listing
    one = admin_client.get(
        "/admin/workspaces/ws/network/1.1?session=default", headers=AUTH
    )
    assert one.status_code == 200 and one.json()["id"] == "1.1"


@pytest.mark.parametrize(
    "path",
    [
        "console?pages=9",
        "console?pages=x",
        "console?level=bogus",
        "network?pages=0",
        "network?filter=bogus",
        "network/9.9",
    ],
)
def test_a_bad_query_or_unknown_id_is_400(admin_client, fed, path):
    assert (
        admin_client.get(
            f"/admin/workspaces/ws/{path}{'&' if '?' in path else '?'}session=default",
            headers=AUTH,
        ).status_code
        == 400
    )


def test_every_captured_route_is_behind_the_admin_door(admin_client, fed):
    for path in (
        "/admin/workspaces/ws/console",
        "/admin/workspaces/ws/network",
        "/admin/workspaces/ws/network/1.1?session=default",
    ):
        assert admin_client.get(path).status_code == 401
    assert (
        admin_client.post(
            "/admin/workspaces/ws/network/1.1/body?session=default"
        ).status_code
        == 401
    )
    assert (
        admin_client.get(
            "/admin/workspaces/ws/tail?kind=console&session=default"
        ).status_code
        == 401
    )


def test_a_tail_link_for_one_workspace_does_not_open_another(admin_client, fed):
    signed = admin_client.get(
        "/admin/workspaces/ws/console?session=default", headers=AUTH
    ).json()["tail_url"]
    other = signed.replace("/workspaces/ws/", "/workspaces/them/")
    assert admin_client.get(other).status_code == 401


def test_a_tail_path_quotes_the_key():
    assert admin_capture.tail_path("a b/c") == "/admin/workspaces/a%20b%2Fc/tail"


def test_a_bad_kind_is_400(admin_client, fed):
    assert (
        admin_client.get(
            "/admin/workspaces/ws/tail?kind=all&session=default", headers=AUTH
        ).status_code
        == 400
    )


def test_a_body_with_no_live_browser_is_404_and_opens_nothing(admin_client, fed):
    r = admin_client.post(
        "/admin/workspaces/ws/network/1.1/body?session=default", headers=AUTH
    )
    assert r.status_code == 404 and "no session is open" in r.json()["error"]


def test_the_no_session_and_bad_kind_statuses_are_errors_pys(
    admin_client, fed, monkeypatch
):
    """AGENTS: one place decides what a failure means, so neither route
    writes its own status."""
    from kubed.selenium_flow import errors
    from kubed.selenium_flow.faults import NotFound

    asked, real = [], errors.status_for
    monkeypatch.setattr(
        errors, "status_for", lambda exc: asked.append(exc) or real(exc)
    )
    assert (
        admin_client.post(
            "/admin/workspaces/ws/network/1.1/body?session=default", headers=AUTH
        ).status_code
        == 404
    )
    assert (
        admin_client.get(
            "/admin/workspaces/ws/tail?kind=all&session=default", headers=AUTH
        ).status_code
        == 400
    )
    assert [type(exc) for exc in asked] == [NotFound, ValueError]


def test_a_body_is_asked_of_the_live_browser(admin_client, fed, monkeypatch):
    asked = []
    monkeypatch.setattr(fed.workspaces, "browser", lambda key: "s1")
    monkeypatch.setattr(
        fed.actions,
        "network_body",
        lambda sid, id: asked.append((sid, id)) or {"body": "{}"},
    )
    r = admin_client.post(
        "/admin/workspaces/ws/network/1.1/body?session=default", headers=AUTH
    )
    assert (
        r.status_code == 200 and r.json() == {"body": "{}"} and asked == [("s1", "1.1")]
    )


def test_a_body_is_cut_at_its_cap_for_the_admin_too(admin_client, fed, monkeypatch):
    """The action returns a body whole, for the scrub; the admin route cuts it."""
    monkeypatch.setattr(fed.workspaces, "browser", lambda key: "s1")
    whole = {"text": "x" * (BODY_CAP + 10), "truncated": False}
    monkeypatch.setattr(fed.actions, "network_body", lambda sid, id: dict(whole))
    got = admin_client.post(
        "/admin/workspaces/ws/network/1.1/body?session=default", headers=AUTH
    ).json()
    assert got == {"text": "x" * BODY_CAP, "truncated": True}


def test_an_unknown_body_id_is_400(admin_client, fed, monkeypatch):
    monkeypatch.setattr(fed.workspaces, "browser", lambda key: "s1")
    r = admin_client.post(
        "/admin/workspaces/ws/network/9.9/body?session=default", headers=AUTH
    )
    assert r.status_code == 400 and "s1" not in r.text


# ---- the capability, once the browser has ended (spotless 1) -------------------


BODY_CLOSED = (
    "no session is open in this workspace; a body lives only as long as its browser"
)


def test_a_known_body_after_end_browser_is_404_over_http(admin_client, fed):
    """A body for a browser that has ended is a 404 naming why, never the
    "call open_session first" 400 — opening one cannot bring the body back."""
    # The token's own session saw the failure; the capture is keyed by it.
    seated(fed.workspaces.store, "ws", TOKEN_SESSION, settings={"capture": True})
    if (token_key := sessions.key_of("ws", TOKEN_SESSION)) != "ws":
        fail_in(fed, token_key)
    r = admin_client.post(
        "/browser/network-body",
        json={"id": "1.1"},
        headers={**AUTH, "Sf-Workspace": "ws"},
    )
    assert r.status_code == 404 and r.json()["error"] == BODY_CLOSED


def test_an_unknown_body_id_with_no_session_stays_400_over_http(admin_client, fed):
    seated(fed.workspaces.store, "ws", TOKEN_SESSION, settings={"capture": True})
    r = admin_client.post(
        "/browser/network-body",
        json={"id": "9.9"},
        headers={**AUTH, "Sf-Workspace": "ws"},
    )
    assert r.status_code == 400 and "open_session" in r.json()["error"]


async def test_a_known_body_after_end_browser_names_why_over_mcp(fed, monkeypatch):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from .conftest import calling_as

    calling_as(monkeypatch, "ws")
    async with Client(fed.mcp.server) as client:
        with pytest.raises(ToolError) as caught:
            await client.call_tool("network_body", {"id": "1.1"})
    assert BODY_CLOSED in str(caught.value) and "call open_session" not in str(
        caught.value
    )


def test_the_captured_view_and_the_row_say_how_many_events_were_dropped(
    admin_client, fed
):
    fed.capture.lost(WS, "s1")
    for kind in ("console", "network"):
        assert (
            admin_client.get(
                f"/admin/workspaces/ws/{kind}?session=default", headers=AUTH
            ).json()["dropped"]
            == 1
        )
    [row] = admin_client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert row["captured"]["dropped"] == 1


def test_capture_off_reads_as_off(admin_client, plain):
    assert admin_client.get(
        "/admin/workspaces/plain/network?session=default", headers=AUTH
    ).json() == {"capture": False, "how": "open_session(capture=true)"}


def test_the_row_carries_capture_capturing_counts_and_ttl(admin_client, fed):
    [row] = admin_client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert (row["capture"], row["capture_ttl"]) == (True, 10_800)
    assert row["capturing"] is False
    assert set(row["captured"]) == {"console", "network", "errors", "failed_requests"}


def test_a_row_without_capture_says_so(admin_client, plain):
    [row] = admin_client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert (row["capture"], row["capturing"], row["captured"]) == (False, False, None)


class Events:
    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()
        self.lines: list[str] = []
        self.status = None

    def __aiter__(self):
        return self

    async def __anext__(self):
        return json.loads(await asyncio.wait_for(self.queue.get(), 5))


@asynccontextmanager
async def stream(app, target, headers=None):
    """One raw-ASGI SSE client: each `data:` line is parsed and queued."""
    path, _, query = target.partition("?")
    events, stop = Events(), asyncio.Event()

    async def receive():
        await stop.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            events.status = message["status"]
        elif message["type"] == "http.response.body":
            for line in message.get("body", b"").decode().splitlines():
                if line.startswith("data: "):
                    events.lines.append(line)
                    events.queue.put_nowait(line[len("data: ") :])

    task = asyncio.ensure_future(
        app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "root_path": "",
                "query_string": query.encode(),
                "headers": [
                    (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
                ],
                "client": ("127.0.0.1", 1),
                "server": ("test", 80),
            },
            receive,
            send,
        )
    )
    try:
        yield events
    finally:
        stop.set()
        await asyncio.wait_for(task, 5)


async def until(condition, seconds=5.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


async def test_the_tail_streams_rows(admin_app, fed):
    async with stream(
        admin_app, "/admin/workspaces/ws/tail?kind=network&session=default", AUTH
    ) as events:
        await until(lambda: fed.capture._tails)
        feed(
            fed.capture,
            req("r2", "https://a.test/api2", initiator="fetch"),
            done("r2", 500),
        )
        first = await anext(events)
        assert first["url"] == "https://a.test/api2" and first["kept"] is True


async def test_a_signed_link_opens_the_tail_without_a_header(admin_app, fed):
    signed = (
        TestClient(admin_app)
        .get("/admin/workspaces/ws/console?session=default", headers=AUTH)
        .json()["tail_url"]
    )
    async with stream(admin_app, signed + "&kind=console") as events:
        await until(lambda: fed.capture._tails)
        assert events.status == 200


async def test_the_tail_reports_drops(admin_app, fed):
    async with stream(
        admin_app, "/admin/workspaces/ws/tail?kind=console&session=default", AUTH
    ) as events:
        await until(lambda: fed.capture._tails)
        [sub] = fed.capture._tails[WS]
        sub.dropped = 3
        feed(fed.capture, log("later", level="error"))
        assert (await anext(events))["text"] == "later"
        assert await anext(events) == {"dropped": 3}


async def test_a_value_cannot_forge_a_frame(admin_app, fed):
    text = "x\n\ndata: forged"
    async with stream(
        admin_app, "/admin/workspaces/ws/tail?kind=console&session=default", AUTH
    ) as events:
        await until(lambda: fed.capture._tails)
        feed(fed.capture, log(text, level="error"))
        row = await anext(events)
        assert row["text"] == text
        await asyncio.sleep(0.05)
        assert len(events.lines) == 1


async def test_a_client_that_goes_leaves_no_subscription(admin_app, fed):
    async with stream(
        admin_app, "/admin/workspaces/ws/tail?kind=console&session=default", AUTH
    ):
        await until(lambda: fed.capture._tails)
    assert fed.capture._tails == {}
    assert not [t for t in asyncio.all_tasks() if "stream" in repr(t.get_coro())]


def test_a_raising_monitor_does_not_fail_the_list(admin_client, fed, monkeypatch):
    def broken(session_id):
        raise RuntimeError("monitor down")

    seated(fed.workspaces.store, "ws", session_id="s1", settings={"capture": True})
    monkeypatch.setattr(fed.workspaces.monitor, "capturing", broken)
    monkeypatch.setattr(
        fed.actions.grid, "sessions", lambda: [{"session_id": "s1"}], raising=False
    )
    monkeypatch.setattr(fed.actions.grid, "files", lambda sid: [], raising=False)
    [row] = admin_client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert row["live"] is True and row["capturing"] is False
