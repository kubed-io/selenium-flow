"""The HTTP surface, driven through the real ASGI app."""

import jsonschema
import pytest
import requests
import urllib3.exceptions
from selenium.common.exceptions import (
    InvalidArgumentException,
    InvalidSelectorException,
    InvalidSessionIdException,
    JavascriptException,
    NoSuchElementException,
    SessionNotCreatedException,
    TimeoutException,
    WebDriverException,
)
from starlette.routing import Match
from starlette.testclient import TestClient

from kubed.selenium_flow import errors, faults, urls
from kubed.selenium_flow.core.browser import SHOWN_TIMEOUT
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.spec import schemas

from .conftest import TOKEN
from .fakes import seated

pytestmark = pytest.mark.unit

# The Grid address in these tests is unroutable, so any request that gets past
# validation dies trying to reach it. That is the sentinel for "the input was
# accepted": a 400 would mean the request itself was refused.
#
# It is 503 rather than 500 because an unreachable Grid is exactly what 503 is
# for — this server is fine, its dependency is not, and the caller should retry
# rather than change anything. Named so the distinction is stated once instead
# of being a bare number in eight assertions.
GRID_DOWN = 503


# Every request names its workspace the way the surface says to. It is a
# default header on the client rather than a keyword on each call, because it is
# a property of the caller, not of the request.
WORKSPACE = "desktop"


@pytest.fixture
def client(server, monkeypatch):
    monkeypatch.setattr(
        server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    return TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE})


@pytest.fixture
def open_client(open_server, monkeypatch):
    """A client with auth off, whose workspace already holds a browser.

    These tests are about this surface's own validation, so the browser is
    resolved out of the way: the Grid address is unroutable, and reaching it is
    the sentinel for "the input was accepted".
    """
    monkeypatch.setattr(
        open_server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    return TestClient(
        open_server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE}
    )


@pytest.mark.parametrize(
    ("probe", "status"),
    [("/health", 200), ("/started", 200), ("/ready", GRID_DOWN), ("/info", 200)],
)
def test_the_ops_endpoints_need_no_credentials(server, probe, status):
    """A kubelet has no token, so none of these may require one. `/ready` is the
    only one that asks the Grid, and the Grid is unroutable here. kubed-mcp's
    probes answer once the lifespan has started every component."""
    with TestClient(server.mcp.server.http_app()) as client:
        assert client.get(probe).status_code == status


def test_liveness_does_not_depend_on_the_grid(server):
    """The split Dr K asked for. A liveness probe that failed on a Grid outage
    would restart every replica for a fault in another service, which is why
    this cluster was probing `/openapi.json` instead."""
    with TestClient(server.mcp.server.http_app()) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/started").json() == {"status": "started"}


def test_readiness_is_the_one_that_asks_the_grid(server):
    """A server that cannot reach a Grid can accept a call and do nothing with
    it, so this is where a 503 belongs: out of the Service, still running."""
    with TestClient(server.mcp.server.http_app()) as client:
        response = client.get("/ready")
    assert response.status_code == GRID_DOWN
    assert response.json()["status"] == "failed"
    assert response.json()["components"]["grid"]["status"] == "failed"


def test_ready_reports_the_grid_as_a_component(server, monkeypatch):
    monkeypatch.setattr(
        server.actions.grid, "status", lambda *a, **k: {"value": {"ready": True}}
    )
    monkeypatch.setattr(server.actions.grid, "session_count", lambda: 3)
    with TestClient(server.mcp.server.http_app()) as client:
        ready = client.get("/ready")
        health = client.get("/health").json()
    assert ready.status_code == 200
    assert ready.json()["components"]["grid"] == {
        "status": "ok",
        "detail": "3 browsers on the Grid",
    }
    assert health["components"]["grid"] == {
        "grid": urls.public_url(server.actions.grid.url),
        "workspaces": "memory",
    }


def test_health_reports_the_version_info_reports(server):
    """kubed-mcp reads the version off the distribution the server names."""
    with TestClient(server.mcp.server.http_app()) as client:
        health = client.get("/health").json()
        info = client.get("/info").json()
    assert health["version"] == info["version"]
    assert health["version"] != "0.0.0"


def test_health_is_the_shape_the_document_publishes(server):
    """Every component `/health` reports is one the Health schema describes."""
    with TestClient(server.mcp.server.http_app()) as client:
        health = client.get("/health").json()
    assert health["components"]["store"] == {
        "engine": "memory",
        "prefix": server.mcp.store_prefix,
    }
    documented = schemas.HEALTH["properties"]["components"]["properties"]
    for key in ("grid", "store"):
        jsonschema.validate(health["components"][key], documented[key])


def _grid_node(availability=None, *, busy=0, free=0):
    """A node as `GET /status` lists it; without `availability` when None."""
    slots = [{"session": {"sessionId": f"browser-{n}"}} for n in range(busy)]
    node = {"slots": slots + [{"session": None}] * free}
    return node if availability is None else {"availability": availability, **node}


def _ready_with(server, monkeypatch, value):
    """`/ready`'s answer when the Grid's `/status` holds `value`."""
    monkeypatch.setattr(server.actions.grid, "status", lambda *a, **k: {"value": value})
    monkeypatch.setattr(server.actions.grid, "session_count", lambda: 1)
    with TestClient(server.mcp.server.http_app()) as client:
        return client.get("/ready")


@pytest.mark.parametrize(
    "nodes",
    [
        pytest.param([_grid_node("UP", busy=1)], id="up-and-full"),
        pytest.param([_grid_node(busy=1)], id="no-availability-and-full"),
        pytest.param(
            [_grid_node("DRAINING", busy=1, free=1)], id="draining-with-a-browser"
        ),
        pytest.param(
            [_grid_node("DOWN", busy=1), _grid_node("UP", busy=1)], id="one-down-one-up"
        ),
    ],
)
def test_a_grid_with_no_room_is_ready_while_a_node_serves(server, monkeypatch, nodes):
    """The Grid says `ready: false` once it has no room for a new browser. A
    503 then would cut callers off from the browsers they hold."""
    ready = _ready_with(server, monkeypatch, {"ready": False, "nodes": nodes})
    assert ready.status_code == 200
    assert ready.json()["components"]["grid"] == {
        "status": "ok",
        "detail": "1 browser on the Grid",
    }


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"ready": False}, id="nodes-not-listed"),
        pytest.param({"ready": False, "nodes": []}, id="no-nodes"),
        pytest.param(
            {"ready": False, "nodes": [_grid_node("DOWN", busy=1)]}, id="down"
        ),
        pytest.param(
            {"ready": False, "nodes": [_grid_node("DRAINING", free=1)]},
            id="draining-and-empty",
        ),
    ],
)
def test_a_grid_with_no_node_serving_fails_readiness(server, monkeypatch, value):
    ready = _ready_with(server, monkeypatch, value)
    assert ready.status_code == 503
    assert ready.json()["components"]["grid"] == {
        "status": "failed",
        "detail": "the Grid has no node up",
    }


def test_no_ops_endpoint_hands_out_the_grids_credentials(monkeypatch):
    """`GRID_URL` may carry userinfo, and these answer to anyone."""
    import requests

    from kubed.selenium_flow.server import SeleniumMCP

    grid = "http://user:hunter2@[fd00::1]:4444"
    server = SeleniumMCP({"grid": {"url": grid}})

    def quotes_the_url(
        **_options,
    ):  # a parse or proxy error, not the HTTPError already cut
        raise requests.exceptions.InvalidURL(f"Failed to parse: {grid}/status")

    monkeypatch.setattr(server.actions.grid, "status", quotes_the_url)
    with TestClient(server.mcp.server.http_app()) as client:
        for probe in ("/ready", "/health", "/info"):
            body = client.get(probe).text
            assert "hunter2" not in body and "user:" not in body, probe
        # Still a usable address: an IPv6 host keeps its brackets (Copilot, #35).
        assert client.get("/info").json()["grid"] == "http://[fd00::1]:4444"
        grid = client.get("/health").json()["components"]["grid"]["grid"]
        assert grid == "http://[fd00::1]:4444"


def test_readiness_asks_the_grid_off_the_event_loop(server, monkeypatch):
    """`requests` is synchronous and a Grid that has gone away blocks until it
    times out. On the event loop that stall takes `/health` down with it — the
    outage this liveness/readiness split exists to survive (Copilot, #35)."""
    import asyncio

    on_loop, asked = [], []

    def status(**options):
        asked.append(options)
        # Asked of the thread, not sniffio: `asyncio.to_thread` copies the
        # caller's context, sniffio's variable with it.
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return {"value": {"ready": True}}

    monkeypatch.setattr(server.actions.grid, "status", status)
    monkeypatch.setattr(server.actions.grid, "session_count", lambda: 0)
    with TestClient(server.mcp.server.http_app()) as client:
        assert client.get("/ready").status_code == 200
    assert on_loop == [False], "the Grid was dialled on the event loop"
    # Briefly and once: kubed-mcp gives up on a probe long before the 30 s default.
    assert asked == [{"timeout": SHOWN_TIMEOUT, "retry": False}]


def _on_the_loop() -> bool:
    import sniffio

    try:
        sniffio.current_async_library()
    except sniffio.AsyncLibraryNotFoundError:
        return False
    return True


def test_a_browser_action_runs_off_the_event_loop(server, monkeypatch):
    """A browser action is synchronous Selenium that can wait for minutes (an
    `assert` up to 900s). Run on the loop, it stalled every other request —
    MCP, the admin event stream and `/health` — until it finished."""
    seen = []

    def act(name, work, reshapes=False, **said):
        seen.append(_on_the_loop())
        return {"success": True}

    monkeypatch.setattr(server.workspaces, "act", act)
    client = TestClient(
        server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE}
    )
    response = client.post(
        "/browser/navigate",
        json={"url": "https://example.com"},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    assert seen == [False], "the browser was driven on the event loop"


def test_a_flow_run_runs_off_the_event_loop(server, monkeypatch):
    """A whole flow run is the longest synchronous call there is."""
    from kubed.selenium_flow.flows import api as flow_api

    seen = []

    def run_for(*args, **kwargs):
        seen.append(_on_the_loop())
        return {"success": True}

    monkeypatch.setattr(flow_api, "run_for", run_for)
    client = TestClient(
        server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE}
    )
    response = client.post(
        "/flows/login/runs", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 200, response.text
    assert seen == [False], "the flow ran on the event loop"


def test_the_probes_answer_when_the_grid_url_is_malformed():
    """An operator's typo is not a reason for a probe to raise: a kubelet would
    read the 500 as the process being broken, which it is not."""
    from kubed.selenium_flow.server import SeleniumMCP

    # No closing bracket: `urlsplit().port` raises on this.
    server = SeleniumMCP({"grid": {"url": "http://user:hunter2@[fd00::1:4444"}})
    with TestClient(server.mcp.server.http_app()) as client:
        info = client.get("/info")
        assert info.status_code == 200 and "hunter2" not in info.text
        ready = client.get("/ready")
        assert ready.status_code == GRID_DOWN and "hunter2" not in ready.text
        health = client.get("/health")
        assert health.status_code == 200 and "hunter2" not in health.text


def test_endpoints_reject_a_wrong_token(client):
    response = client.post(
        "/browser", json={}, headers={"Authorization": "Bearer nope"}
    )
    assert response.status_code == 401


def test_a_good_token_gets_past_auth(client):
    """It fails on the unreachable Grid, not on the credential."""
    response = client.post(
        "/browser", json={}, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == GRID_DOWN
    assert "error" in response.json()


def test_post_browser_takes_version_and_capabilities(open_server, monkeypatch):
    """The body is the tool's schema: both arrive at the open as given."""
    seen = {}

    def opened(caller, **kwargs):
        seen.update(kwargs)
        return {"workspace": caller.name}

    monkeypatch.setattr(open_server.workspaces, "open_browser", opened)
    client = TestClient(
        open_server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE}
    )
    response = client.post(
        "/browser", json={"version": "152", "capabilities": {"kubed:pool": "a"}}
    )
    assert response.status_code == 200
    assert seen["version"] == "152" and seen["capabilities"] == {"kubed:pool": "a"}


@pytest.mark.parametrize(
    ("path", "body", "said"),
    [
        # Refused before anything is opened or ended: the Grid is unroutable here,
        # so reaching it would be a 503, not this 400.
        pytest.param(
            "/browser",
            {"capabilities": {"browserName": "firefox"}},
            "browserName cannot be sent in capabilities: use browser= instead",
            id="post-browser-refuses-an-owned-capability-naming-the-option",
        ),
        pytest.param(
            "/browser/interact/click",
            {"selector": {"xpath": "//a", "css": "a"}},
            "not both",
            id="naming-both-elements-is-a-400-rather-than-a-silent-choice",
        ),
        pytest.param(
            "/browser/dialog",
            {"action": "shout"},
            "shout",
            id="dialog-rejects-an-unknown-action",
        ),
        pytest.param(
            "/browser/dialog",
            {"action": "send_text"},
            "text is required",
            id="dialog-send-text-requires-text",
        ),
        # Switching without saying which frame is a caller mistake, not a default.
        pytest.param(
            "/browser/frame",
            {"action": "switch"},
            "selector",
            id="frame-switch-needs-a-target",
        ),
        pytest.param(
            "/browser/press-key",
            {"key": "banana"},
            "unknown key",
            id="press-key-rejects-an-unknown-key",
        ),
    ],
)
def test_a_bad_argument_is_a_400_naming_it(open_client, path, body, said):
    response = open_client.post(path, json=body)
    assert response.status_code == 400
    assert said in response.json()["error"]


def test_the_mouse_action_is_the_path_not_a_field(open_client):
    """`/browser/interact/click` reads as the thing it does, and the action can
    no longer be omitted: without one there is no route."""
    assert open_client.post("/browser/interact", json={}).status_code in (404, 405)


def test_naming_no_element_is_a_400_that_says_how_to_address_one(open_client):
    """`xpath` stopped being required when `css` was added, so the schema can no
    longer catch this — the boundary check has to, and it has to say both."""
    response = open_client.post("/browser/interact/click", json={})
    assert response.status_code == 400
    error = response.json()["error"]
    assert "xpath" in error and "css" in error


def test_unknown_keys_are_dropped_rather_than_rejected(open_client):
    """A caller on a newer client should not hard-fail on an extra field."""
    response = open_client.post(
        "/browser/interact/click",
        json={"selector": {"xpath": "//a"}, "not_a_real_field": 1},
    )
    assert response.status_code == GRID_DOWN  # reached the Grid, not a 400


@pytest.mark.parametrize(
    ("path", "body", "unknown", "known_actions"),
    [
        pytest.param(
            "/browser/interact/karate",
            {"selector": {"xpath": "//a"}},
            "karate",
            ("click", "hover", "scroll_to"),
            id="interact-rejects-an-unknown-action",
        ),
        pytest.param(
            "/browser/frame",
            {"action": "sideways"},
            "sideways",
            ("switch", "parent", "default"),
            id="frame-rejects-an-unknown-action",
        ),
    ],
)
def test_an_unknown_action_is_a_400_naming_the_real_list(
    open_client, path, body, unknown, known_actions
):
    """The error names the real list, so a model can correct itself."""
    response = open_client.post(path, json=body)
    assert response.status_code == 400
    error = response.json()["error"]
    assert unknown in error
    for known in known_actions:
        assert known in error


def test_upload_refuses_more_than_one_source(open_client):
    """Two sources for one file is a caller mistake worth naming precisely."""
    response = open_client.post(
        "/browser/upload",
        json={"selector": {"xpath": "//input"}, "content": "eA==", "text": "x"},
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert "only one" in error
    assert "content" in error and "text" in error


def test_upload_drops_a_server_path_like_any_unknown_field(open_client):
    """Ruling 3. Over HTTP an unknown key is dropped rather than refused, and
    `path` is one now: it reads nothing, and the upload still needs a file."""
    response = open_client.post(
        "/browser/upload",
        json={"selector": {"xpath": "//input"}, "path": "/etc/passwd"},
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error.startswith("the file is required")
    assert "path" not in error and "passwd" not in error


def test_upload_takes_plain_text_as_the_file(open_client):
    """The ergonomic path: an agent uploading something it just wrote.

    Reaching the Grid means the text was accepted; a 400 would mean the input
    was rejected.
    """
    response = open_client.post(
        "/browser/upload",
        json={
            "selector": {"xpath": "//input"},
            "text": '{"generated": true}',
            "filename": "data.json",
        },
    )
    assert response.status_code == GRID_DOWN, response.json()


def test_upload_needs_some_kind_of_file(open_client):
    response = open_client.post(
        "/browser/upload", json={"selector": {"xpath": "//input"}}
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert "text" in error and "content" in error and "file" in error
    assert "path" not in error


def test_upload_rejects_content_that_is_not_base64(open_client):
    """And points at the multipart form, which is the easier way over HTTP."""
    response = open_client.post(
        "/browser/upload",
        json={"selector": {"xpath": "//input"}, "content": "definitely not base64!"},
    )
    assert response.status_code == 400
    assert "base64" in response.json()["error"]
    assert "multipart" in response.json()["error"]


def test_upload_accepts_a_multipart_file(open_client):
    """Sending a file over HTTP should be a file, not base64 inside JSON.

    Reaching the Grid is the *right* answer here: the body parsed and the
    action ran. A 400 would mean the file never arrived.
    """
    response = open_client.post(
        "/browser/upload",
        data={"selector": '{"xpath": "//input"}'},
        files={"content": ("report.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert response.status_code == GRID_DOWN, response.json()


def test_a_multipart_filename_can_be_overridden():
    """An explicit `filename` field wins over the file part's own name."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from kubed.selenium_flow.http import answer

    async def echo(request):
        body = await answer.read_body(request)
        return JSONResponse(
            {"filename": body["filename"], "content": body["content"].decode()}
        )

    client = TestClient(Starlette(routes=[Route("/", echo, methods=["POST"])]))
    response = client.post(
        "/",
        data={"filename": "renamed.csv"},
        files={"content": ("original.csv", b"x", "text/csv")},
    )
    assert response.json() == {"filename": "renamed.csv", "content": "x"}


def test_frame_default_needs_no_target(open_client):
    """Going back to the main page is unambiguous, so it takes no arguments.

    Reaching the Grid means it got past validation.
    """
    response = open_client.post("/browser/frame", json={"action": "default"})
    assert response.status_code == GRID_DOWN, response.json()


def test_a_non_object_body_is_rejected(open_client):
    response = open_client.post("/browser", json=[1, 2, 3])
    assert response.status_code == 400


def test_an_unsupported_browser_is_a_400_with_the_real_list(open_client):
    """The settings cascade validates as well as merges, and it used to run
    outside the handler's try — so this ValueError escaped as a bare 500 with no
    body, while the MCP surface answered with the message below. The surfaces
    may differ in return shape, never in whether an error is usable.
    """
    response = open_client.post("/browser", json={"browser": "safari"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert "safari" in error
    for name in ("chrome", "firefox"):
        assert name in error


@pytest.fixture(scope="module")
def route_table():
    """The app's routes, built once. Nothing here sends a request or changes
    state, so every test in the module may share it."""
    server = SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}})
    return server.mcp.server.http_app().routes


def test_every_endpoint_is_mounted(route_table):
    """A miss here means the route table and the app disagree. It asks the
    router rather than posting: a POST that gets past validation waits on a DNS
    failure for the unroutable Grid, which cost 0.3 s a path."""
    from kubed.selenium_flow.core.capabilities import ACTION_IN_PATH, ENDPOINTS

    for path, action in ENDPOINTS.items():
        route = f"/browser/{path}" + ("/click" if action == ACTION_IN_PATH else "")
        scope = {"type": "http", "path": route, "method": "POST"}
        assert any(r.matches(scope)[0] == Match.FULL for r in route_table), (
            f"{route} is not mounted"
        )


def test_the_browser_is_one_resource_addressed_by_naming_yourself(open_client):
    """Opening, reading and ending are methods on it rather than paths of their
    own, because which browser is a question about who is asking."""
    assert open_client.get("/browser").status_code == 200
    assert open_client.delete("/browser").status_code == 200


def test_a_request_that_names_no_workspace_is_refused(open_server):
    """The one contract, on this surface too: there is no browser to act on
    until a caller says who it is."""
    bare = TestClient(open_server.mcp.server.http_app())
    response = bare.post("/browser/navigate", json={"url": "https://example.test"})
    assert response.status_code == 400
    assert "name your workspace" in response.json()["error"]


def test_naming_the_workspace_twice_is_refused(open_client):
    response = open_client.post(
        "/browser/navigate",
        json={"url": "https://example.test"},
        params={"workspace": "from-url"},
    )
    assert response.status_code == 400
    assert "once" in response.json()["error"]


# ---- what a failure means --------------------------------------------------


@pytest.mark.parametrize(
    "exc,expected",
    [
        # The caller's request cannot succeed as sent. Retrying it unchanged is
        # guaranteed to fail again, so a workflow should stop, not back off.
        (TimeoutException("no element matched '//nope'"), 400),
        (InvalidSelectorException("//[[["), 400),
        (NoSuchElementException("//gone"), 400),
        (JavascriptException("boom"), 400),
        (InvalidArgumentException("-5 is outside of i32"), 400),
        (ValueError("unknown key 'banana'"), 400),
        (TypeError("missing 1 required positional argument: 'xpath'"), 400),
        # The browser named is not on the Grid. Its own code because the fix is
        # specific and automatable: open a new one.
        (InvalidSessionIdException("invalid session id"), 404),
        # The Grid cannot serve this now. Worth retrying, unlike everything above.
        (SessionNotCreatedException("no free slot"), 503),
        (requests.ConnectionError("refused"), 503),
        (urllib3.exceptions.MaxRetryError(None, "http://grid.invalid"), 503),
        # Unrecognised stays ours. Claiming the caller's fault about something we
        # do not understand tells them to stop retrying a problem that may be ours.
        (RuntimeError("something new"), 500),
    ],
)
def test_a_failure_is_classified_by_what_the_caller_should_do(exc, expected):
    assert errors.status_for(exc) == expected


def test_the_message_drops_the_driver_internals():
    """Selenium's str() is the useful line, then twenty lines of chrome://.

    An agent and an n8n branch both have to read this field, and the stack trace
    is noise in it — plus the bare "Message:" prefix is the artefact AGENTS.md
    already calls out as useless.
    """
    raw = TimeoutException("no element matched '//nope' within 3s")
    assert faults.message(raw) == "no element matched '//nope' within 3s"

    noisy = WebDriverException(
        "Message: Error: boom\nStacktrace:\nRemoteError@chrome://remote/x.mjs:8:8"
    )
    assert faults.message(noisy) == "Error: boom"


def test_an_error_with_nothing_to_say_still_says_something():
    """Empty is worse than a class name, which at least names the kind."""
    assert faults.message(TimeoutException("")) == "TimeoutException"


# ---- where the whole server hangs ------------------------------------------


@pytest.mark.parametrize(
    "given,expected",
    [("/", ""), ("", ""), (None, ""), ("/flow", "/flow"), ("flow/", "/flow")],
)
def test_the_prefix_is_a_mount_point_and_slash_means_root(given, expected):
    """`/` and `""` both mean root: `/` is what an operator types when they mean
    no prefix, and taking it literally would make every path start `//`."""
    from kubed.selenium_flow.routes import mount

    assert mount(given) == expected


@pytest.fixture
def prefixed():
    """A server mounted under ``/flow``."""
    return SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "server": {"route_prefix": "/flow"},
        }
    )


def test_every_tree_moves_with_the_prefix(prefixed):
    """`ROUTE_PREFIX` used to rename `/browser`
    while `/mcp`, `/admin` and `/files` stayed fixed. Nobody wants the browser
    endpoints called something else; everybody eventually wants the server
    mounted under a path."""
    app = prefixed.mcp.server.http_app(path=prefixed.mcp_path)  # what `run` serves
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    for tree in (
        "/flow/browser",
        "/flow/flows",
        "/flow/files",
        "/flow/admin/workspaces",
        "/flow/mcp",
        "/flow/openapi.yaml",
    ):
        assert tree in paths, tree
    assert not any(
        p.startswith(("/browser", "/flows", "/files", "/admin", "/mcp", "/openapi"))
        for p in paths
    ), "something stayed behind at the root"


def test_the_ui_is_at_the_mount_root_and_the_old_path_redirects(prefixed):
    """The UI is what a person gets for visiting the server; `/admin/*` is the
    API that page calls. The root used to 404."""
    client = TestClient(prefixed.mcp.server.http_app())
    assert client.get("/flow/").status_code == 200
    moved = client.get("/flow/admin", follow_redirects=False)
    assert moved.status_code == 301
    # Relative, so a path an ingress stripped survives the redirect.
    assert moved.headers["location"] == "./"


def test_the_ops_endpoints_answer_at_the_root_whatever_the_prefix(prefixed):
    """The one path whose reader did not choose the mount. A readiness probe
    that 404s after a config change is the failure this avoids. kubed-mcp
    answers the probes at the root only; `/info` is at both."""
    with TestClient(prefixed.mcp.server.http_app()) as client:
        for probe in ("/health", "/started", "/ready"):
            assert client.get(probe).status_code in (200, GRID_DOWN), probe
        assert client.get("/flow/health").status_code == 404
        assert client.get("/info").status_code == 200
        assert client.get("/flow/info").status_code == 200


async def test_the_published_spec_describes_the_paths_actually_served(prefixed):
    """A document that names a path nothing serves is worse than no document,
    and a prefix is exactly where the two drift apart."""
    from kubed.selenium_flow.core.capabilities import ENDPOINTS
    from kubed.selenium_flow.spec import build_spec

    spec = await build_spec(prefixed.mcp, ENDPOINTS, "/flow", authenticated=True)
    served = {
        r.path for r in prefixed.mcp.server.http_app().routes if hasattr(r, "path")
    }
    assert set(spec["paths"]) <= served, set(spec["paths"]) - served


# ---- every failure class, as a caller sees it --------------------------------
#
# `errors.status_for` is unit-tested above. What a caller receives is the status
# line and the JSON body that `http.answer` builds from it, so each class
# `errors.py` classifies is raised from inside a real request and read at the other end.


def _grid_says(status: int):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError("refused", response=response)


def _raised(cls):
    if cls is faults.ScriptTimedOut:
        return cls(30)
    return cls() if cls in (faults.Untrusted, faults.NodeLost) else cls("it said no")


STATUS_TABLE = (
    [(_raised(faults.AssertionFailed), 400), (_raised(faults.NotFound), 404)]
    + [(_raised(faults.BidiUnavailable), 503), (_raised(faults.TooLarge), 413)]
    + [(_raised(faults.NoSession), 400), (_raised(faults.Controlled), 409)]
    + [(_raised(faults.Held), 403)]
    + [
        (_raised(faults.Conflict), 409),
        (faults.TabClosed("t1", "https://a.test/"), 409),
        (faults.SiteRefused("other.example", "allow"), 409),  # WS-102
        (faults.SiteLanded("click", None, "blank", None), 409),  # WS-104
        (faults.SiteMoved(None, "blank", None), 409),  # WS-105
        (faults.SiteUnread(None), 409),
        (faults.PageUnopened(), 409),  # WS-104
    ]
    + [(faults.NodeRefused("it said no", blamed=True), 400)]
    + [(faults.NodeRefused("it said no", blamed=False), 503)]
    + [
        (_raised(cls), 400)
        for cls in errors.CALLER
        if cls is not faults.AssertionFailed
    ]
    + [(_raised(cls), 404) for cls in errors.GONE]
    + [
        (_raised(cls), 503)
        for cls in errors.UNAVAILABLE
        if cls is not faults.BidiUnavailable
    ]
    + [
        (_grid_says(404), 404),
        (_grid_says(403), 400),
        (_grid_says(500), 503),
        (requests.HTTPError("no response at all"), 503),
        (TypeError("missing 'url'"), 400),
        (ValueError("not a thing"), 400),
        (RuntimeError("ours"), 500),
        (KeyError("also ours"), 500),
        (faults.ScrubFailed(), 500),  # spec 2026-11-14-secret-scope: fails closed
    ]
)


@pytest.mark.parametrize(
    "exc,expected",
    STATUS_TABLE,
    ids=[type(e).__name__ + str(s) for e, s in STATUS_TABLE],
)
def test_every_failure_class_is_the_status_it_means_over_http(
    open_server, open_client, monkeypatch, exc, expected
):
    def fails(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(open_server.workspaces, "act", fails)
    response = open_client.post("/browser/navigate", json={"url": "https://a.test/"})
    assert response.status_code == expected
    assert response.json() == {"error": faults.message(exc)}


def test_the_status_table_names_every_class_errors_py_classifies():
    """A class defined in `faults.py`, or listed in one of `errors.py`'s
    tuples, without a row above is a status nobody looked at."""
    import inspect

    defined = {
        cls
        for _, cls in inspect.getmembers(faults, inspect.isclass)
        if cls.__module__ == faults.__name__ and issubclass(cls, Exception)
    }
    assert defined, "faults.py defines no exception classes: the enumeration broke"
    covered = {type(e) for e, _ in STATUS_TABLE}
    assert defined <= covered, (
        f"no row for {sorted(c.__name__ for c in defined - covered)}"
    )
    assert {*errors.CALLER, *errors.GONE, *errors.UNAVAILABLE} <= covered


def test_a_store_that_kept_losing_to_other_writers_is_a_500(
    open_server, open_client, monkeypatch
):
    """S12: `StoreConflict` is a RuntimeError nothing classifies, so the caller
    is told it is our fault and to retry — which is true. Pinned so that moving
    the classification is a visible choice."""
    from kubed.selenium_flow.workspace.store import RedisStore, Session

    from .fakes import FakeRedis

    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    key = seated(store, WORKSPACE, session_id="abc")
    n = [0]

    def always():
        n[0] += 1
        # Still this browser, so the detach has work to do, but never the same
        # bytes, so the transaction never lands.
        record = Session(session_id="abc", opened_at=float(n[0]))
        fake.set(f"p:{key}", record.to_json())

    fake.interfere = always
    monkeypatch.setattr(open_server.workspaces, "store", store)
    monkeypatch.setattr(open_server.actions, "end_browser", lambda sid: {})
    response = open_client.delete("/browser")
    assert response.status_code == 500
    assert "kept changing" in response.json()["error"]


def test_a_record_with_a_non_numeric_opened_at_is_a_workspace_with_no_history(
    open_server, open_client, monkeypatch
):
    """S5: the whole record is a miss, so the caller is told it holds nothing —
    a 200, not a 500 from `float()`."""
    from kubed.selenium_flow.workspace.store import RedisStore

    from .fakes import FakeRedis

    fake = FakeRedis()
    fake.set(f"p:{WORKSPACE}", '{"sessions": ["default"], "history": []}')
    fake.set(
        f"p:{WORKSPACE}/default", '{"session_id": "abc", "opened_at": "yesterday"}'
    )
    monkeypatch.setattr(open_server.workspaces, "store", RedisStore(fake, prefix="p:"))
    response = open_client.get("/browser")
    assert response.status_code == 200
    body = response.json()
    assert (body["browser"], body["live"], body["url"]) == (None, False, None)


def test_the_browser_resource_says_the_name_came_from_the_request(open_client):
    """M36 over HTTP: MCP says `query` or `header`, this surface says `request`."""
    body = open_client.get("/browser").json()
    assert body["workspace"] == WORKSPACE
    assert body["named_by"] == "request"
    assert body["principal"] is None, "an open server has no principal"


def test_sf_workspace_names_the_workspace_over_http(open_server, monkeypatch):
    """What an operator pins inside a credential, and what the gateway sets from
    `?workspace=`, the caller's `Sf-Workspace`, its `X-Workspace` or the token's user.
    A Claude.ai connector sends `X-Workspace`, its alias."""
    monkeypatch.setattr(
        open_server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    bare = TestClient(open_server.mcp.server.http_app())
    body = bare.get("/browser", headers={"Sf-Workspace": "claude-web"}).json()
    assert body["workspace"] == "claude-web"


def test_sf_workspace_and_a_query_name_is_a_400(open_server, monkeypatch):
    monkeypatch.setattr(
        open_server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    bare = TestClient(open_server.mcp.server.http_app())
    response = bare.get("/browser?workspace=b", headers={"Sf-Workspace": "a"})
    assert response.status_code == 400
    assert "Sf-Workspace" in response.json()["error"]


def test_the_browser_resource_says_admin_to_the_token(client):
    body = client.get("/browser", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert body["principal"] == {"kind": "admin"}


@pytest.mark.parametrize(
    ("path", "location"),
    [
        ("/admin/", "../admin"),
        ("/flows/", "../flows"),
        ("/flows/?tab=x", "../flows?tab=x"),
        # Decoded in the scope, encoded in Starlette's Location (Copilot, #53).
        ("/flows/Q3 summary/", "../Q3%20summary"),
    ],
)
def test_a_slash_redirect_is_relative_as_the_server_is_run(path, location):
    """Found live: `https://host/flow/admin/` was sent to `http://host/admin`.
    Starlette writes its slash redirect absolute, from the request as this
    server sees it - after the ingress stripped `/flow` and ended TLS. Relative,
    it resolves against what the browser asked for. Built with the middleware
    `run` actually serves with, read off the call to FastMCP."""
    from kubed.selenium_flow.server import SeleniumMCP

    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
        }
    )
    served = {}
    server.mcp.run = lambda **kwargs: served.update(kwargs)
    server.run()

    client = TestClient(server.mcp.server.http_app(middleware=served["middleware"]))
    moved = client.get(path, follow_redirects=False)
    assert moved.status_code == 307
    assert moved.headers["location"] == location


def test_only_the_slash_redirect_is_rewritten():
    from kubed.selenium_flow.http.slashes import relative

    assert relative("/admin/", "http://testserver/admin") == "../admin"
    assert relative("/a/b", "http://testserver/a/b/") == "./b/"
    assert relative("/a:b", "http://testserver/a:b/") == "./a:b/"
    assert relative("/f/Q3 summary.csv/", "http://testserver/f/Q3%20summary.csv") == (
        "../Q3%20summary.csv"
    )
    # Any other redirect, and a path Starlette strips more than one slash off.
    assert relative("/admin/", "https://elsewhere.example/login") is None
    assert relative("/admin//", "http://testserver/admin") is None
