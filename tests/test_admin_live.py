"""The live view's way in: the mint, the signed socket, and what each refuses.

The hub is played by a scripted x11vnc on a `FakePeer` that runs on the
server's own event loop (Starlette's TestClient runs the app on a loop of its
own, in a thread), so the socket's whole road is walked without a Grid.
"""

import asyncio
import logging
import time
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from kubed.selenium_flow.http import links
from kubed.selenium_flow.http.admin import live as live_module
from kubed.selenium_flow.live.rfb import RFB_38
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace.store import Session

from .conftest import TOKEN
from .fakes import Clock, FakePeer, FocusedDriver, element, held, record_of, seated
from .test_live_tunnel import GRID_ID, vnc_node

pytestmark = pytest.mark.unit

AUTH = {"Authorization": f"Bearer {TOKEN}"}
SOCKET = "/admin/workspaces/w1/live/socket"
# The key of the session the socket opens with no `?session=`: the head of
# `w1`'s list, and what its link is signed over.
W1 = "w1/default"
SIGNED_OVER = live_module.socket_path(W1)


def signed(*args, **kw):
    """A link for `w1`'s head as the mint makes one: signed over its key,
    sent as the workspace and `?session=`."""
    return (
        f"{SOCKET}?session=default&"
        + links.sign(SIGNED_OVER, *args, **kw).partition("?")[2]
    )


def build(prefix="", token=TOKEN, password=None, **live):
    """A server with a browser in w1. ``password`` is live.password's
    reference, which only a config loaded from the environment can hold."""
    if password is None:
        settings = {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": token} if token else {},
            "server": {"route_prefix": prefix},
            "live": live,
        }
        server = SeleniumMCP(settings)
    else:
        assert not prefix and not live
        environ = {"GRID_URL": "http://grid.invalid:4444", "LIVE_PASSWORD": password}
        server = SeleniumMCP(
            argv=[], environ=environ | ({"AUTH_TOKEN": token} if token else {})
        )
    server.actions.grid.vnc_url = lambda sid: f"ws://hub.invalid/{sid}"
    # The Grid still lists the browser, so a tunnel's close asks nothing real.
    server.actions.grid.listing = lambda: (1, {GRID_ID: 300})
    store = server.workspaces.store
    seated(
        store,
        "w1",
        session_id=GRID_ID,
        opened_at=1_700_000_000.0,
        ran={"live_view": True},
    )
    seated(store, "idle", session_id="")
    seated(
        store,
        "novnc",
        session_id="g-other",
        ran={"live_view": False},
    )
    seated(
        store,
        "headless",
        session_id="g-headless",
        ran={"live_view": True},
        settings={"headless": True},
        set_by={"headless": "caller"},
    )
    return server


@pytest.fixture
def hub(monkeypatch):
    """`open_socket`, replaced by a hub that answers like x11vnc."""
    dialled = []

    async def dial(url, **_kw):
        dialled.append(url)
        peer = FakePeer()
        peer.node = asyncio.create_task(vnc_node(peer))
        return peer

    monkeypatch.setattr(live_module, "open_socket", dial)
    return dialled


@pytest.fixture
def server(hub):
    return build()


def mint(client):
    return client.get("/admin/workspaces/w1/live?session=default", headers=AUTH).json()[
        "url"
    ]


def test_the_mint_answers_a_signed_url_bound_to_the_admin(client):
    body = client.get("/admin/workspaces/w1/live?session=default", headers=AUTH).json()
    assert body["heartbeat"] == 10 and body["grace"] == 30
    assert body["url"].startswith(
        "/admin/workspaces/w1/live/socket?session=default&exp="
    )
    assert "by=admin" in body["url"]


def test_the_mint_is_behind_the_admin_door(client):
    assert client.get("/admin/workspaces/w1/live?session=default").status_code == 401


@pytest.mark.parametrize(
    "name, enabled, reason",
    [
        ("w1", False, "the live view is switched off"),
        ("idle", True, "this workspace has no browser open"),
        ("novnc", True, "this browser has no live view"),
        ("headless", True, "this browser is headless: it has no live view"),
    ],
)
def test_the_mint_refuses_with_404_and_a_reason(hub, name, enabled, reason):
    client = TestClient(build(enabled=enabled).mcp.server.http_app())
    answered = client.get(
        f"/admin/workspaces/{name}/live?session=default", headers=AUTH
    )
    assert answered.status_code == 404
    assert answered.json() == {"error": reason}


def test_the_socket_is_routed_and_mounted_with_the_prefix(hub):
    routes = build(prefix="/flow").mcp.server.http_app().routes
    found = [r for r in routes if r.name == "admin_live_socket"]
    assert len(found) == 1 and isinstance(found[0], WebSocketRoute)
    assert found[0].path == "/flow/admin/workspaces/{key}/live/socket"


def test_a_minted_link_opens_the_view_in_watch(client, hub):
    with client.websocket_connect(mint(client)) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}
    assert hub == [f"ws://hub.invalid/{GRID_ID}"]


def closed_with(client, url, **kw):
    with (
        pytest.raises(WebSocketDisconnect) as gone,
        client.websocket_connect(url, **kw) as ws,
    ):
        ws.receive_json()
    return gone.value


@pytest.mark.parametrize("change", ["by=drk", "sig=00", "no query"])
def test_an_altered_or_missing_link_closes_4401(client, change):
    url = mint(client)
    if change == "no query":
        url = url.split("?")[0] + "?session=default"  # named, but unsigned
    else:
        name, value = change.split("=")
        pairs = [
            (k, value if k == name else v) for k, v in parse_qsl(urlsplit(url).query)
        ]
        url = url.split("?")[0] + "?" + "&".join(f"{k}={v}" for k, v in pairs)
    gone = closed_with(client, url)
    assert (gone.code, gone.reason) == (4401, "unauthorized")


def test_an_expired_link_closes_4401_saying_so(client):
    url = signed(TOKEN, 60, now=time.time() - 3600, by="admin")
    gone = closed_with(client, url)
    assert (gone.code, gone.reason) == (4401, live_module.EXPIRED)


@pytest.fixture
def clock(monkeypatch):
    """The links module's clock, held by hand; the global ``time.time`` is untouched."""
    clock = Clock()
    monkeypatch.setattr(links, "time", SimpleNamespace(time=clock))
    return clock


def minted(client, clock) -> str:
    """A live link minted through the endpoint, its expiry 60 seconds after ``clock.now``."""
    url = mint(client)
    assert int(dict(parse_qsl(urlsplit(url).query))["exp"]) == int(clock.now) + 60
    return url


def test_a_live_link_signed_61_seconds_ago_is_refused(client, hub, clock):
    url = minted(client, clock)
    clock.now += 61
    gone = closed_with(client, url)
    assert (gone.code, gone.reason) == (4401, live_module.EXPIRED)


def test_a_live_link_signed_60_seconds_ago_still_opens_the_view(client, hub, clock):
    url = minted(client, clock)
    clock.now += 60
    with client.websocket_connect(url) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}


def test_a_live_link_signed_59_seconds_ago_opens_the_view(client, hub, clock):
    url = minted(client, clock)
    clock.now += 59
    with client.websocket_connect(url) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}


def test_an_admin_header_opens_the_socket_without_a_link(client):
    with client.websocket_connect(SOCKET + "?session=default", headers=AUTH) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}


def test_the_socket_refuses_4004_once_the_browser_has_gone(client, server):
    url = mint(client)
    seated(server.workspaces.store, "w1", session_id="")
    gone = closed_with(client, url)
    assert (gone.code, gone.reason) == (4004, live_module.NO_BROWSER)


@pytest.mark.parametrize(
    "name, enabled, reason",
    [
        ("w1", False, "the live view is switched off"),
        ("idle", True, "this workspace has no browser open"),
        ("novnc", True, "this browser has no live view"),
        ("headless", True, "this browser is headless: it has no live view"),
    ],
)
def test_a_4004_refusal_is_a_refused_audit_line(hub, caplog, name, enabled, reason):
    client = TestClient(build(enabled=enabled).mcp.server.http_app())
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        gone = closed_with(
            client,
            f"/admin/workspaces/{name}/live/socket?session=default",
            headers=AUTH,
        )
    assert (gone.code, gone.reason) == (4004, reason)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        f"live: refused admin the live view of {name} (a session): {reason}"
    ]


@pytest.mark.parametrize("held", [None, "  \n"], ids=["missing", "blank"])
def test_an_unreadable_password_closes_with_kubed_mcps_error_then_is_read_again(
    hub, tmp_path, caplog, held
):
    vnc = tmp_path / "vnc"
    vnc.write_text("s3cret\n")  # a blank file at boot stops it (quick-mcp#274)
    server = build(password=f"file://{vnc}")
    vnc.unlink() if held is None else vnc.write_text(held)
    client = TestClient(server.mcp.server.http_app())
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        gone = closed_with(client, mint(client))
    assert (gone.code, gone.reason) == (4003, "the VNC password cannot be read")
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    [warned] = [m for m in said if m.startswith("live: the VNC password cannot be")]
    assert warned.startswith(
        "live: the VNC password cannot be read: live.password (env LIVE_PASSWORD): "
    )
    assert str(vnc) in warned and "s3cret" not in "\n".join(said)
    assert (
        "live: refused admin the live view of w1 (a session): "
        "the VNC password cannot be read"
    ) in said
    vnc.write_text("s3cret\n")  # put back: the next connect reads it
    with client.websocket_connect(mint(client)) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}


def test_a_refusal_is_logged_without_the_link(client, caplog):
    with caplog.at_level("INFO"):
        closed_with(client, SOCKET + "?session=default&exp=1&sig=00")
    text = caplog.text
    assert "refused" in text and "sig=00" not in text and GRID_ID not in text


def test_the_payload_says_whether_live_is_on(client):
    assert client.get("/admin/workspaces", headers=AUTH).json()["live_enabled"] is True


def test_the_payload_says_when_live_is_off(hub):
    client = TestClient(build(enabled=False).mcp.server.http_app())
    assert client.get("/admin/workspaces", headers=AUTH).json()["live_enabled"] is False


def test_an_unbound_link_never_opens_the_socket(client):
    gone = closed_with(
        client,
        SOCKET + "?session=default&" + links.sign(SOCKET, TOKEN, 60).partition("?")[2],
    )
    assert (gone.code, gone.reason) == (4401, "unauthorized")


def test_a_link_for_one_workspace_opens_no_other(client, server):
    seated(server.workspaces.store, "w2", session_id="g-2", ran={"live_view": True})
    url = mint(client).replace("/w1/", "/w2/")
    gone = closed_with(client, url)
    assert (gone.code, gone.reason) == (4401, "unauthorized")


def test_without_a_token_the_url_is_unsigned_and_the_viewer_is_open(
    hub, caplog, tmp_path
):
    password = tmp_path / "vnc"
    password.write_text("secret\n")
    client = TestClient(
        build(token=None, password=f"file://{password}").mcp.server.http_app()
    )
    url = client.get("/admin/workspaces/w1/live?session=default").json()["url"]
    assert url == SOCKET + "?session=default"
    with (
        caplog.at_level("INFO", logger="kubed.selenium_flow.live"),
        client.websocket_connect(url) as ws,
    ):
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}
        ws.receive_bytes()  # the greeting; noVNC answers it
        ws.send_bytes(RFB_38)
        assert ws.receive_bytes() == bytes([1, 1])
        ws.send_bytes(b"\x01")
        assert ws.receive_bytes() == bytes(4)
        ws.send_bytes(b"\x01")
        ws.receive_bytes()  # ServerInit: the line is written
    assert any("live: open opened" in r.getMessage() for r in caplog.records)


def test_a_forged_workspace_name_cannot_forge_a_log_line(client, caplog):
    path = "/admin/workspaces/x%0Alive:%20admin%20opened/live/socket?session=default"
    with caplog.at_level("INFO", logger="kubed.selenium_flow.live"):
        closed_with(client, path)
    records = [r for r in caplog.records if r.name == "kubed.selenium_flow.live"]
    assert len(records) == 1 and "\n" not in records[0].getMessage()


class Wire:
    """An ASGI send that fails as a dead transport does."""

    def __init__(self):
        self.sent = []

    async def receive(self):
        return {"type": "websocket.connect"}

    async def send(self, message):
        if message["type"] == "websocket.accept":
            return
        raise OSError("transport gone")


def dead_viewer():
    scope = {"type": "websocket", "path": "/", "headers": [], "query_string": b""}
    socket = WebSocket(scope, Wire().receive, Wire().send)
    socket.application_state = socket.client_state = __import__(
        "starlette.websockets", fromlist=["x"]
    ).WebSocketState.CONNECTED
    return live_module._Viewer(socket)


async def test_a_viewer_whose_transport_is_gone_raises_socket_closed_on_send():
    from kubed.selenium_flow.faults import SocketClosed

    with pytest.raises(SocketClosed):
        await dead_viewer().send("x")
    with pytest.raises(SocketClosed):
        await dead_viewer().send(b"x")


async def test_closing_a_viewer_whose_transport_is_gone_is_quiet():
    await dead_viewer().close(4000, "bye")


@pytest.mark.parametrize("failing", ["store", "door"])
def test_a_failure_after_accept_closes_1011_and_logs_its_type(
    hub, failing, caplog, monkeypatch
):
    server = build()
    client = TestClient(server.mcp.server.http_app())
    url = mint(client)
    if failing == "store":

        def boom(_key):
            raise RuntimeError("redis://user:pw@secret-host blew up")

        monkeypatch.setattr(server.workspaces.store, "get", boom)
        headers = {}
    else:

        async def admit(_request):
            raise RuntimeError("https://secret-host/jwks blew up")

        monkeypatch.setattr(server.admin_door, "admit", admit)
        url, headers = SOCKET + "?session=default", AUTH
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        gone = closed_with(client, url, headers=headers)
    assert (gone.code, gone.reason) == (1011, "the live view failed")
    assert "RuntimeError" in caplog.text and "secret-host" not in caplog.text


PASTE = "/admin/workspaces/w1/live/paste?session=default"


@pytest.fixture
def typing(server, monkeypatch):
    """The browser ``w1`` holds, as a driver whose focus is a textarea."""
    driver = FocusedDriver()
    driver.answers[:] = [element(driver.log)]
    grid = server.actions.grid
    monkeypatch.setattr(grid, "is_alive", lambda session_id: True)
    monkeypatch.setattr(grid, "reconnect", lambda session_id: driver)
    return driver


@pytest.mark.parametrize("mode", [None, "watch"])
def test_paste_needs_control(client, server, typing, mode):
    if mode:
        held(server.tunnels, W1, "admin", mode, GRID_ID)
    answered = client.post(PASTE, json={"text": "hello"}, headers=AUTH)
    assert answered.status_code == 409
    assert answered.json() == {"error": live_module.NEEDS_CONTROL}
    assert ("element", "send_keys", "hello") not in typing.log


def test_an_oidc_user_named_admin_cannot_paste_while_the_token_holder_has_control(
    client, server, typing, monkeypatch
):
    from kubed.mcp.auth import Principal

    async def admit(_request):
        return Principal("oidc", subject="s9", username="admin")

    held(server.tunnels, W1, "admin", "control", GRID_ID)
    monkeypatch.setattr(server.admin_door, "admit", admit)
    answered = client.post(PASTE, json={"text": "hello"}, headers=AUTH)
    assert answered.status_code == 409
    assert ("element", "send_keys", "hello") not in typing.log


def test_paste_in_control_types_and_audits_a_count(client, server, typing, caplog):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    with caplog.at_level(logging.DEBUG):
        answered = client.post(PASTE, json={"text": "hunter2"}, headers=AUTH)
    assert answered.status_code == 200 and answered.json() == {"typed": 7}
    assert ("element", "send_keys", "hunter2") in typing.log
    assert "pasted 7 characters into w1 (a session)" in caplog.text
    assert all("hunter2" not in r.getMessage() for r in caplog.records)
    assert "hunter2" not in repr(record_of(server.workspaces.store, "w1"))


def test_a_paste_reads_the_store_off_the_event_loop(
    client, server, typing, monkeypatch
):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    store = server.workspaces.store
    real = store.get
    on_loop = []

    def get(key):
        try:
            asyncio.get_running_loop()
            on_loop.append(key)
        except RuntimeError:
            pass  # a worker thread: no loop of its own
        return real(key)

    monkeypatch.setattr(store, "get", get)
    answered = client.post(PASTE, json={"text": "hi"}, headers=AUTH)
    assert answered.status_code == 200
    assert on_loop == []


def test_a_refused_paste_logs_no_text(client, server, typing, caplog):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    typing.answers[:] = []  # nothing has focus
    with caplog.at_level(logging.DEBUG):
        answered = client.post(PASTE, json={"text": "hunter2"}, headers=AUTH)
    assert answered.status_code == 400
    assert "nothing in the browser has focus" in answered.json()["error"]
    assert all("hunter2" not in r.getMessage() for r in caplog.records)


def test_paste_with_no_browser_is_404(client, server):
    held(server.tunnels, "idle/default", "admin", "control", "g-idle")
    answered = client.post(
        "/admin/workspaces/idle/live/paste?session=default",
        json={"text": "x"},
        headers=AUTH,
    )
    assert answered.status_code == 404


def test_a_paste_that_is_not_json_says_why(client, server, typing):
    answered = client.post(
        PASTE,
        content=b"{not json",
        headers={**AUTH, "Content-Type": "application/json"},
    )
    assert answered.status_code == 400
    assert answered.json()["error"] != live_module.PASTE_FAILED


def test_paste_is_behind_the_admin_door(client):
    assert client.post(PASTE, json={"text": "x"}).status_code == 401


@pytest.mark.parametrize("body", [[], "x", {}, {"text": 5}])
def test_paste_wants_text(client, server, typing, body):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    assert client.post(PASTE, json=body, headers=AUTH).status_code == 400


def test_an_oversize_paste_body_is_413(client, server, typing):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    big = "a" * (3 * 2**20)
    answered = client.post(PASTE, json={"text": big}, headers=AUTH)
    assert answered.status_code == 413
    assert answered.json() == {"error": "a JSON body is limited to 1 MiB"}


def test_a_driver_failure_is_logged_by_type_and_never_quoted(
    client, server, typing, caplog
):
    from selenium.common.exceptions import WebDriverException

    held(server.tunnels, W1, "admin", "control", GRID_ID)
    field = typing.answers[0]
    field.fail_on = {"send_keys": WebDriverException("could not type hunter2")}
    with caplog.at_level(logging.DEBUG):
        answered = client.post(PASTE, json={"text": "hunter2"}, headers=AUTH)
    assert answered.status_code >= 400
    assert answered.json() == {"error": live_module.PASTE_FAILED}
    assert "hunter2" not in answered.text
    assert all("hunter2" not in r.getMessage() for r in caplog.records)
    assert "WebDriverException" in caplog.text


def test_a_frame_the_driver_cannot_enter_says_our_sentence(client, server, typing):
    from selenium.common.exceptions import NoSuchFrameException

    held(server.tunnels, W1, "admin", "control", GRID_ID)
    typing.answers[:] = [element(typing.log, "object")]

    def refuse(target):
        raise NoSuchFrameException("driver words about the object")

    typing.switch_to.frame = refuse
    answered = client.post(PASTE, json={"text": "x"}, headers=AUTH)
    assert answered.json() == {"error": live_module.PASTE_FAILED}


def test_the_socket_asks_control_of_the_registry_and_leaving_hands_back(
    client, server, monkeypatch
):
    """The route's tunnel is wired to the server's `Controls`: with no call on
    the browser Control is requested, then granted without waiting for one, and
    the viewer leaving hands back."""

    async def dial(url, **_kw):
        peer = FakePeer()
        peer.node = asyncio.create_task(vnc_node(peer, password_asked=False))
        return peer

    monkeypatch.setattr(live_module, "open_socket", dial)
    with client.websocket_connect(mint(client)) as ws:
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}
        assert ws.receive_bytes() == RFB_38
        ws.send_bytes(RFB_38)
        assert ws.receive_bytes() == bytes([1, 1])
        ws.send_bytes(b"\x01")
        assert ws.receive_bytes() == bytes(4)
        ws.send_bytes(b"\x01")
        ws.receive_bytes()  # ServerInit: the tunnel pipes
        ws.send_json({"type": "mode", "mode": "control"})
        # Requested first: the grant waits for the pages to be followed, which
        # here (no monitor running) fails at once and grants all the same.
        assert ws.receive_json() == {"type": "mode", "mode": "requested"}
        assert ws.receive_json() == {"type": "mode", "mode": "control"}
        assert server.controls.controlling(W1, "admin")
        assert server.controls.refusal(GRID_ID, "navigate") is not None
    deadline = time.monotonic() + 2
    while server.controls.controlling(W1, "admin") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not server.controls.controlling(W1, "admin")
    assert server.controls.refusal(GRID_ID, "navigate") is None
    assert W1 in server.controls._unsaid


def left_line(client, monkeypatch, caplog) -> str:
    """Open the view through the handshake, leave, and return the audit line."""

    async def dial(url, **_kw):
        peer = FakePeer()
        peer.node = asyncio.create_task(vnc_node(peer, password_asked=False))
        return peer

    monkeypatch.setattr(live_module, "open_socket", dial)
    with (
        caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"),
        client.websocket_connect(mint(client)) as ws,
    ):
        assert ws.receive_json() == {"type": "mode", "mode": "watch"}
        assert ws.receive_bytes() == RFB_38
        ws.send_bytes(RFB_38)
        assert ws.receive_bytes() == bytes([1, 1])
        ws.send_bytes(b"\x01")
        assert ws.receive_bytes() == bytes(4)
        ws.send_bytes(b"\x01")
        ws.receive_bytes()  # ServerInit: the tunnel pipes
        # Leave, and wait for the line inside the session: leaving the block
        # cancels the app at once, and a cancelled teardown cannot ask the Grid.
        ws.close(1000)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            found = [
                m
                for m in caplog.messages
                if "left the live view of w1 (a session)" in m
            ]
            if found:
                return found[0]
            time.sleep(0.01)
    raise AssertionError("no audit line")


def test_leaving_a_browser_the_grid_no_longer_lists_says_the_browser_ended(
    client, server, monkeypatch, caplog
):
    """A node gone takes its browser off the listing: the page unmounts its
    pane, and the line says why rather than blaming the viewer."""
    monkeypatch.setattr(server.actions.grid, "listing", lambda: (1, {"g-other": 300}))
    line = left_line(client, monkeypatch, caplog)
    assert "the browser ended" in line and "the viewer closed" not in line
    assert GRID_ID not in caplog.text


def test_leaving_when_the_grid_lists_no_nodes_says_the_browser_ended(
    client, server, monkeypatch, caplog
):
    monkeypatch.setattr(server.actions.grid, "listing", lambda: (0, {}))
    assert "the browser ended" in left_line(client, monkeypatch, caplog)


def test_leaving_when_the_listing_fails_keeps_the_viewer_closed(
    client, server, monkeypatch, caplog
):
    def listing():
        raise ConnectionError(f"http://grid.invalid/{GRID_ID}")

    monkeypatch.setattr(server.actions.grid, "listing", listing)
    assert "the viewer closed" in left_line(client, monkeypatch, caplog)
    assert GRID_ID not in caplog.text


def test_leaving_a_browser_the_grid_still_lists_keeps_the_viewer_closed(
    client, monkeypatch, caplog
):
    assert "the viewer closed" in left_line(client, monkeypatch, caplog)


def test_a_paste_is_audited_even_when_the_store_fails_once_it_is_typed(
    client, server, typing, monkeypatch, caplog
):
    held(server.tunnels, W1, "admin", "control", GRID_ID)
    store = server.workspaces.store
    real_get, real_paste = store.get, server.workspaces.paste
    typed = []

    def paste(key, text):
        done = real_paste(key, text)
        typed.append(key)
        return done

    def get(key):
        if typed:
            raise RuntimeError("redis is down")
        return real_get(key)

    monkeypatch.setattr(server.workspaces, "paste", paste)
    monkeypatch.setattr(store, "get", get)
    with caplog.at_level(logging.INFO):
        answered = client.post(PASTE, json={"text": "hello"}, headers=AUTH)
    assert answered.status_code == 200
    assert "pasted 5 characters into w1 (a session)" in caplog.text


def test_a_paste_with_an_unreadable_start_time_types_nothing_and_says_so(
    client, server, typing, monkeypatch
):

    held(server.tunnels, W1, "admin", "control", GRID_ID)
    real = server.workspaces.store.get
    monkeypatch.setattr(
        server.workspaces.store,
        "get",
        lambda key: (
            replace(real(key), opened_at=float("nan"))
            if isinstance(real(key), Session)
            else real(key)
        ),
    )
    answered = client.post(PASTE, json={"text": "hello"}, headers=AUTH)
    assert answered.status_code >= 400
    assert ("element", "send_keys", "hello") not in typing.log
