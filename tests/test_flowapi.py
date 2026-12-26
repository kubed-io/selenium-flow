"""The flow surfaces: resources, tools and the /flows endpoints.

`/flows` is a layer above `/browser` rather than more of it, so it is held to
its own contract here instead of being folded into test_surfaces.py. What that
contract has to protect:

- reads see the shared library, writes never touch it;
- the reads are resources, with tools mirroring them only for clients that
  cannot read resources;
- a broken flow is refused when it is saved, not when it runs.
"""

import json

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.flows import api as flowapi
from kubed.selenium_flow.names import GLOBAL_WORKSPACE, STDIO_WORKSPACE
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import NAMED, NAMED_KEY, TOKEN
from .fakes import record_of, shared_of, untabbed

pytestmark = pytest.mark.unit

GOOD = [{"tool": "navigate", "args": {"url": "https://example.test/"}}]


@pytest.fixture
def flow_server(tmp_path, monkeypatch):
    monkeypatch.delenv("DATA_DIR", raising=False)
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "data": {"dir": str(tmp_path)},
            }
        )
    )
    acting_as(monkeypatch, server, NAMED)
    return server


@pytest.fixture
def store(flow_server):
    return flow_server.flows


async def call(server, tool_name, /, **kwargs):
    """Call a tool by name. Positional-only, because `name` is also a *tool's*
    argument and the obvious signature collides with it."""
    tool = await server.mcp.get_tool(tool_name)
    result = tool.fn(**kwargs)
    if hasattr(result, "__await__"):
        result = await result
    return result


async def resource(server, uri: str):
    """Read a flow resource the way any client does, and decode its JSON."""
    import json

    result = await server.mcp.server.read_resource(uri)
    return json.loads(result.contents[0].content)


async def rows(server) -> list[dict]:
    """The flow folder's rows, as a client reads `flow://flows/_index.json`."""
    return await resource(server, f"{flowapi.LIST_URI}/_index.json")


def shared(row: dict) -> bool:
    return row["_meta"]["io.kubed.selenium-flow/shared"]


def acting_as(monkeypatch, server, workspace):
    """Make every surface agree about who is calling.

    One seam now, where there were two. A caller's browser identity and its
    storage identity are the same name, so there is no longer a way to
    patch one and quietly exercise a caller who is two different people.

    `None` is the caller that named no workspace: it gets the shared library, and
    anything touching a browser refuses it.
    """
    from kubed.selenium_flow.mcp import clients as clients_module
    from kubed.selenium_flow.names import STDIO_WORKSPACE

    from .conftest import calling_as

    if workspace == STDIO_WORKSPACE:
        # The stdio caller is the one off HTTP: there is no request to read.
        monkeypatch.setattr(clients_module, "request_values", lambda: None)
    else:
        calling_as(monkeypatch, workspace)


# ---- the surface itself -----------------------------------------------------


async def test_the_reads_are_resources_and_the_writes_are_tools(flow_server):
    """Reading the library is a resource at a URI; a client that cannot read
    resources reads the same URIs through read_resource."""
    names = {t.name for t in await flow_server.mcp.server.list_tools()}
    assert {flowapi.SAVE_TOOL, flowapi.DELETE_TOOL, flowapi.RUN_TOOL} <= names
    uris = {str(r.uri) for r in await flow_server.mcp.server.list_resources()}
    assert {flowapi.LIST_URI, flowapi.SCHEMA_URI} <= uris
    assert await rows(flow_server) == []


async def test_every_flow_tool_declares_honest_annotations(flow_server):
    tools = {t.name: t for t in await flow_server.mcp.server.list_tools()}
    assert tools[flowapi.DELETE_TOOL].annotations.destructive_hint is True
    # A run can click anything, and this server cannot tell which click.
    assert tools[flowapi.RUN_TOOL].annotations.destructive_hint is True


# ---- saving -----------------------------------------------------------------


async def test_a_flow_saves_and_reads_back(flow_server, store):
    await call(
        flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD, description="Log in"
    )
    assert store.names("desktop") == ["login"]
    read = await resource(flow_server, "flow://flows/login")
    assert read["description"] == "Log in"
    assert read["steps"] == GOOD
    assert read["shared"] is False


async def test_the_save_tool_takes_exactly_the_document_keys(flow_server):
    """The HTTP save and the published schema read `DOCUMENT_KEYS`. The tool's
    signature is what FastMCP publishes, so it is written out by hand and held
    to the same keys here: a new document key is a red test on this surface,
    not a key one surface silently cannot say."""
    from kubed.selenium_flow.flows import document as flowdoc

    tool = await flow_server.mcp.get_tool(flowapi.SAVE_TOOL)
    assert set(tool.parameters["properties"]) == {"name", *flowdoc.DOCUMENT_KEYS}
    schema = await flowapi._document_schema(flowapi.Schemas(flow_server.mcp))
    assert set(schema["properties"]) == {"name", *flowdoc.DOCUMENT_KEYS}


async def test_the_save_tool_says_what_parameters_looks_like(flow_server):
    """#118: `parameters` was published as "any object", so a model learned its
    shape from refusals. Its schema says it, and so does flow://schema."""
    tool = await flow_server.mcp.get_tool(flowapi.SAVE_TOOL)
    parameters = tool.parameters["properties"]["parameters"]
    assert "properties" in parameters["description"]
    assert parameters["examples"][0]["properties"]
    assert '"properties"' in tool.description
    schema = await flowapi._document_schema(flowapi.Schemas(flow_server.mcp))
    published = schema["properties"]["parameters"]
    assert published["examples"] == parameters["examples"]
    assert set(published["properties"]) == {"type", "properties", "required"}


async def test_a_broken_flow_is_refused_at_save_with_every_reason(flow_server, store):
    with pytest.raises(ValueError) as caught:
        await call(
            flow_server,
            flowapi.SAVE_TOOL,
            name="broken",
            steps=[{"tool": "nope", "args": {}}, {"tool": "write", "args": {}}],
        )
    assert "no tool called 'nope'" in str(caught.value)
    assert "write needs 'text'" in str(caught.value)
    # And nothing was written.
    assert store.names("desktop") == []


async def test_saving_the_same_name_replaces_it(flow_server, store):
    await call(
        flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD, description="a"
    )
    await call(
        flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD, description="b"
    )
    assert store.names("desktop") == ["login"]
    assert store.get("desktop", "login")["description"] == "b"


# ---- the shared library -----------------------------------------------------


async def test_reads_see_the_shared_library(flow_server, store):
    store.save(
        GLOBAL_WORKSPACE, "cookie-banner", {"steps": GOOD, "description": "shared"}
    )
    listing = await rows(flow_server)
    assert [f["name"] for f in listing] == ["cookie-banner"]
    assert shared(listing[0]) is True
    assert (await resource(flow_server, "flow://flows/cookie-banner"))["shared"]


async def test_your_own_flow_wins_a_name_collision(flow_server, store):
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD, "description": "shared"})
    await call(
        flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD, description="mine"
    )
    [row] = await rows(flow_server)
    assert row["description"] == "mine"
    assert shared(row) is False
    assert (await resource(flow_server, "flow://flows/login"))["description"] == "mine"
    # Shadowed, not overwritten.
    assert store.get(GLOBAL_WORKSPACE, "login")["description"] == "shared"


async def test_a_save_never_writes_to_the_shared_library(flow_server, store):
    """An agent cannot publish. Promotion to global is an admin action."""
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD, "description": "shared"})
    await call(
        flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD, description="mine"
    )
    assert store.get(GLOBAL_WORKSPACE, "login")["description"] == "shared"


async def test_a_delete_never_touches_the_shared_library(flow_server, store):
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD})
    result = await call(flow_server, flowapi.DELETE_TOOL, name="login")
    assert result["deleted"] is False
    assert store.get(GLOBAL_WORKSPACE, "login") is not None


async def test_an_unnamed_caller_cannot_save_into_the_shared_library(
    flow_server, monkeypatch, store
):
    """This was the exception that swallowed the rule. A caller with no workspace
    name *is* `global`, so the only kind of caller that could rewrite the shared
    library was the anonymous one — the chapter wrote that down and apologised
    for it. The library is live, so it is now refused like any other write."""
    acting_as(monkeypatch, flow_server, None)
    with pytest.raises(ValueError, match="read-only"):
        await call(flow_server, flowapi.SAVE_TOOL, name="shared", steps=GOOD)
    assert store.names(GLOBAL_WORKSPACE) == []


async def test_an_unnamed_caller_still_reads_and_runs_the_shared_library(
    flow_server, monkeypatch, store
):
    """Read-only has to mean read. The shared library is most of what an unnamed
    caller is for, and losing it would make this a regression, not a fix."""
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD, "description": "shared"})
    acting_as(monkeypatch, flow_server, None)
    assert [f["name"] for f in await rows(flow_server)] == ["login"]
    assert (await resource(flow_server, "flow://flows/login"))["steps"] == GOOD


async def test_a_flow_in_the_shared_library_is_marked_shared_to_everyone(
    flow_server, monkeypatch, store
):
    """`shared` says which directory the flow is in, never who is asking.

    A caller whose own library *is* `global` used to be told `shared: false`
    about flows sitting in the shared one. The admin reads this flag to decide
    whether to show the globe and which way the move button points, so it
    offered "To global" on a flow already there — a move that does nothing.
    """
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD})
    acting_as(monkeypatch, flow_server, None)
    assert shared((await rows(flow_server))[0]) is True
    assert (await resource(flow_server, "flow://flows/login"))["shared"] is True


async def test_an_unnamed_caller_cannot_delete_from_it_either(
    flow_server, monkeypatch, store
):
    """Deleting is the worse half: a flow that vanishes mid-run leaves nothing
    behind saying it ever existed, or who removed it."""
    store.save(GLOBAL_WORKSPACE, "login", {"steps": GOOD})
    acting_as(monkeypatch, flow_server, None)
    with pytest.raises(ValueError, match="read-only"):
        await call(flow_server, flowapi.DELETE_TOOL, name="login")
    assert store.get(GLOBAL_WORKSPACE, "login") is not None


async def test_a_stdio_caller_has_a_writable_library(flow_server, monkeypatch, store):
    """The regression the read-only rule nearly shipped. Stdio cannot send a
    query parameter or a header, so it cannot name itself — if it resolved to
    the shared library it would be permanently unable to save a flow, and the
    refusal would tell it to do something it has no way of doing."""
    acting_as(monkeypatch, flow_server, STDIO_WORKSPACE)
    await call(flow_server, flowapi.SAVE_TOOL, name="login", steps=GOOD)
    assert store.names(STDIO_WORKSPACE) == ["login"]
    assert store.names(GLOBAL_WORKSPACE) == [], "it wrote into the shared library"


async def test_a_stdio_caller_still_reads_the_shared_library(
    flow_server, monkeypatch, store
):
    """Its own library is additional to `global`, not instead of it."""
    store.save(GLOBAL_WORKSPACE, "shared", {"steps": GOOD})
    acting_as(monkeypatch, flow_server, STDIO_WORKSPACE)
    listing = await rows(flow_server)
    assert [f["name"] for f in listing] == ["shared"]
    assert shared(listing[0]) is True


async def test_with_flows_off_an_unnamed_caller_is_told_that_not_to_rename_itself(
    monkeypatch, tmp_path
):
    """Two refusals could apply and only one is true. With no DATA_DIR
    there is nowhere to keep a flow for anybody, so sending an unnamed caller
    off to name its workspace would point it at the wrong problem entirely — and
    a *named* caller already got the right answer, so the two disagreed."""
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
    )
    acting_as(monkeypatch, server, None)
    with pytest.raises(ValueError, match="DATA_DIR"):
        await call(server, flowapi.SAVE_TOOL, name="x", steps=GOOD)
    with pytest.raises(ValueError, match="DATA_DIR"):
        await call(server, flowapi.DELETE_TOOL, name="x")


async def test_the_write_tool_prompts_do_not_lie_to_a_stdio_caller(flow_server):
    """These descriptions are prompt, not documentation: a stdio client reads
    one and acts on it. They told it to set a URL parameter it has no way to
    send, in order to obtain a library it already has — and stdio is named by
    its transport, so the advice was wrong as well as impossible."""
    for name in (flowapi.SAVE_TOOL, flowapi.DELETE_TOOL):
        description = (await flow_server.mcp.get_tool(name)).description
        assert "?workspace=" not in description, f"{name} tells stdio to name itself"


async def test_the_schema_is_derived_from_the_live_tools(flow_server):
    schema = await resource(flow_server, flowapi.SCHEMA_URI)
    steps = schema["properties"]["steps"]["items"]["properties"]["tool"]["enum"]
    assert "write" in steps and "interact" in steps
    # Lifecycle is not a step, so it cannot appear in the shape we publish.
    assert "open_session" not in steps and "end_browser" not in steps
    assert "selector" in schema["x-step-params"]["write"]["properties"]


# ---- flows turned off --------------------------------------------------------


async def test_with_no_data_directory_the_tools_say_so(monkeypatch):
    """A disabled capability and a missing one look identical from outside, and
    only one of them is something an operator can fix."""
    server = SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}})
    acting_as(monkeypatch, server, NAMED)
    assert server.flows is None
    from mcp.shared.exceptions import MCPError

    # Refused like any argument of the caller's (a 400 over HTTP): invalid params.
    with pytest.raises(MCPError, match="DATA_DIR"):
        await resource(server, flowapi.LIST_URI)


# ---- the HTTP half -----------------------------------------------------------


@pytest.fixture
def client(flow_server):
    return TestClient(flow_server.mcp.server.http_app())


@pytest.fixture
def unkeyed_client(tmp_path, monkeypatch):
    """A client the server cannot identify, which is the ordinary case for an
    n8n HTTP node: no workspace name anywhere, so it reads and runs the shared
    `global` library and has no library of its own to write to."""
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "data": {"dir": str(tmp_path)},
            }
        )
    )
    acting_as(monkeypatch, server, None)
    return TestClient(server.mcp.server.http_app())


AUTH = {"Authorization": f"Bearer {TOKEN}"}


def named(workspace: str | None = None) -> dict:
    """Headers for a caller that names its workspace, the way every surface does."""
    return AUTH if workspace is None else {**AUTH, "Sf-Workspace": workspace}


def test_the_endpoints_need_the_token(client):
    assert client.get("/flows").status_code == 401


def test_save_then_list_then_get_over_http(client):
    """A flow is a resource: PUT creates or replaces it, GET reads it."""
    saved = client.put(
        "/flows/login",
        json={"steps": GOOD, "description": "x"},
        headers=named("workflow"),
    )
    assert saved.status_code == 200, saved.text
    listing = client.get("/flows", headers=named("workflow"))
    assert [f["name"] for f in listing.json()["flows"]] == ["login"]
    got = client.get("/flows/login", headers=named("workflow"))
    assert got.json()["steps"] == GOOD


def test_the_workspace_can_be_named_in_the_query_string_too(client):
    """Whichever one a caller can set. `?workspace=` is what an n8n HTTP node has;
    the header is what an admin pins inside a credential."""
    client.put(
        "/flows/theirs",
        json={"steps": GOOD},
        params={"workspace": "workflow"},
        headers=AUTH,
    )
    listing = client.get("/flows", params={"workspace": "workflow"}, headers=AUTH)
    assert listing.json()["workspace"] == "workflow"
    assert [f["name"] for f in listing.json()["flows"]] == ["theirs"]


def test_naming_the_workspace_twice_is_refused(client):
    """Dr K's rule, and it replaces a precedence: a request carrying both has
    two ideas about who is calling, and picking one hides that."""
    response = client.get(
        "/flows",
        params={"workspace": "from-url"},
        headers={**AUTH, "Sf-Workspace": "from-credential"},
    )
    assert response.status_code == 400
    assert "once" in response.json()["error"]


def test_an_http_caller_that_names_nothing_reads_global_but_cannot_write_it(
    unkeyed_client,
):
    """The ordinary case for an n8n HTTP node, and the one place a missing name
    is not an error: it still reaches the shared library to list and run, and
    saving into it is a 400 rather than a silent write to somewhere every other
    workspace can overwrite."""
    saved = unkeyed_client.put("/flows/shared", json={"steps": GOOD}, headers=AUTH)
    assert saved.status_code == 400
    assert "read-only" in saved.json()["error"]
    listing = unkeyed_client.get("/flows", headers=AUTH)
    assert listing.json()["workspace"] == GLOBAL_WORKSPACE
    assert listing.json()["flows"] == []


def test_the_refusal_says_how_to_get_a_library_of_your_own(client):
    """A refusal that does not say what to do instead only moves the problem —
    and this one is reachable by a caller that did nothing wrong except not name
    itself."""
    error = client.delete("/flows/x", headers=AUTH).json()["error"]
    assert "workspace=" in error, "it does not say how to get a library"
    assert "admin" in error, "it does not say who can change global"


def test_a_broken_flow_is_a_400_over_http_too(client):
    response = client.put(
        "/flows/bad",
        json={"steps": [{"tool": "nope", "args": {}}]},
        headers=named("workflow"),
    )
    assert response.status_code == 400
    assert "no tool called" in response.json()["error"]


def test_a_traversing_workspace_name_is_a_400(client):
    """The name is validated where it arrives, so this never reaches a path."""
    response = client.get("/flows", headers=named("../../etc"))
    assert response.status_code == 400


def test_a_missing_flow_is_a_400_that_says_where_to_look(client):
    response = client.get("/flows/nope", headers=named("workflow"))
    assert response.status_code == 400
    assert "flow://flows" in response.json()["error"]


def test_the_schema_endpoint_serves_the_document_shape(client):
    """Not under /flows, where `schema` would be indistinguishable from a flow
    of that name."""
    response = client.get("/schemas/flow", headers=AUTH)
    assert response.status_code == 200
    assert "steps" in response.json()["properties"]


def test_delete_is_idempotent_over_http(client):
    client.put("/flows/gone", json={"steps": GOOD}, headers=named("workflow"))
    assert client.delete("/flows/gone", headers=named("workflow")).json()["deleted"]
    assert not client.delete("/flows/gone", headers=named("workflow")).json()["deleted"]


def test_the_reserved_libraries_cannot_be_named(client):
    """Both doors onto the same collision. `stdio` is the transport's own
    library and `global` is the shared one, so neither is a name a caller may
    claim — and reading one that way is the same leak as writing it."""
    for reserved in (STDIO_WORKSPACE, GLOBAL_WORKSPACE):
        saved = client.put("/flows/x", json={"steps": GOOD}, headers=named(reserved))
        assert saved.status_code == 400
        assert "reserved" in saved.json()["error"]
        assert client.get("/flows", headers=named(reserved)).status_code == 400


def test_the_shared_library_is_what_naming_nothing_gets_you(unkeyed_client):
    """`global` stopped being a name a caller may ask for, so this is the only
    way to it — which is also what makes the reservation safe to widen."""
    listing = unkeyed_client.get("/flows", headers=AUTH)
    assert listing.status_code == 200
    assert listing.json()["workspace"] == GLOBAL_WORKSPACE


# ---- running one ------------------------------------------------------------


@pytest.fixture
def ran(flow_server, monkeypatch):
    """The server with a resolved browser and an action layer that records."""
    calls = []

    def record(tool):
        def action(session_id, **kwargs):
            calls.append((tool, session_id, kwargs))
            return {"url": "https://example.test/after", "title": "After"}

        return action

    for tool in ("navigate", "write", "interact"):
        monkeypatch.setattr(flow_server.actions, tool, record(tool))
    monkeypatch.setattr(
        flow_server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    return flow_server, calls


async def test_a_saved_flow_runs_end_to_end(ran):
    server, calls = ran
    await call(
        server,
        flowapi.SAVE_TOOL,
        name="login",
        steps=[
            {"tool": "navigate", "args": {"url": "https://example.test/login"}},
            {"tool": "write", "args": {"selector": {"css": "#email"}, "text": "a@b.c"}},
            {
                "tool": "interact",
                "args": {"action": "click", "selector": {"css": "button"}},
            },
        ],
    )
    report = await call(server, flowapi.RUN_TOOL, name="login")
    assert report["status"] == "ok"
    assert report["steps_run"] == 3
    assert [tool for tool, _, _ in calls] == ["navigate", "write", "interact"]
    # One browser for the whole run, which is the point.
    assert {session for _, session, _ in calls} == {"browser-1"}


async def test_running_a_shared_flow_works_and_says_it_was_shared(ran):
    server, _calls = ran
    server.flows.save(
        GLOBAL_WORKSPACE,
        "banner",
        {"steps": [{"tool": "navigate", "args": {"url": "x"}}]},
    )
    report = await call(server, flowapi.RUN_TOOL, name="banner")
    assert report["status"] == "ok"
    assert report["workspace"] == GLOBAL_WORKSPACE


async def test_running_a_flow_that_is_not_there_says_where_to_look(ran):
    server, _ = ran
    with pytest.raises(ValueError, match="flow://flows"):
        await call(server, flowapi.RUN_TOOL, name="nope")


async def test_parameters_reach_the_step_that_names_them(ran):
    server, calls = ran
    await call(
        server,
        flowapi.SAVE_TOOL,
        name="login",
        parameters={"type": "object", "properties": {"email": {"type": "string"}}},
        steps=[
            {
                "tool": "write",
                "args": {"selector": {"css": "#email"}, "text": "${email}"},
            }
        ],
    )
    await call(
        server, flowapi.RUN_TOOL, name="login", params={"email": "someone@example.test"}
    )
    assert calls[0][2]["text"] == "someone@example.test"


def test_running_over_http_needs_a_named_workspace(client):
    """A run drives a browser, so it is one of the calls that has to know who is
    asking — the one place the fallback to the shared library does not apply,
    because there is no shared browser."""
    client.put("/flows/f", json={"steps": GOOD}, headers=named("workflow"))
    response = client.post("/flows/f/runs", headers=AUTH)
    assert response.status_code == 400
    assert "name your workspace" in response.json()["error"]


def test_verbose_false_over_http_does_not_turn_verbose_on(
    client, flow_server, monkeypatch
):
    """bool("false") is True. Over HTTP everything arrives as a string, so the
    boundary has to coerce — the reason as_bool exists at all."""
    monkeypatch.setattr(
        flow_server.actions,
        "navigate",
        lambda session_id, **kw: {"url": "u", "title": "t", "big": "x" * 100},
    )
    monkeypatch.setattr(
        flow_server.workspaces, "resolved", lambda name: ("b", "chrome")
    )
    client.put("/flows/f", json={"steps": GOOD}, headers=named("workflow"))
    response = client.post(
        "/flows/f/runs", json={"verbose": "false"}, headers=named("workflow")
    )
    assert response.status_code == 200, response.text
    assert "result" not in response.json()["steps"][0]


def _traced(tmp_path, monkeypatch):
    """A server on recording telemetry, its HTTP app wrapped in the route spans."""
    from kubed.selenium_flow.core.actions import Actions
    from kubed.selenium_flow.http.access_log import RouteTemplates
    from kubed.selenium_flow.server import http_middleware

    from .fakes import recorded

    rec = recorded()
    # On the class, before the server: the routes bind the action at registration.
    monkeypatch.setattr(
        Actions, "navigate", lambda self, session_id, url: {"url": url, "title": "t"}
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "data": {"dir": str(tmp_path)},
            },
            telemetry=rec.telemetry,
        )
    )
    acting_as(monkeypatch, server, NAMED)
    monkeypatch.setattr(server.workspaces, "resolved", lambda name: ("b", "chrome"))
    templates = RouteTemplates(server.mcp.server.http_app().routes)
    client = TestClient(
        server.mcp.server.http_app(
            middleware=http_middleware(
                rec.telemetry, templates=templates, prefix=server.prefix
            )
        )
    )
    return rec, client


def test_a_runs_steps_are_children_of_its_route_span(tmp_path, monkeypatch):
    from opentelemetry.trace import SpanKind

    rec, client = _traced(tmp_path, monkeypatch)
    client.put("/flows/f", json={"steps": GOOD * 2}, headers=named("workflow"))
    rec.spans.clear()
    assert client.post("/flows/f/runs", headers=named("workflow")).status_code == 200
    spans = rec.spans.get_finished_spans()
    [route] = [s for s in spans if s.kind is SpanKind.SERVER]
    steps = [s for s in spans if s.name == "call navigate"]
    assert route.name.startswith("POST /flows/") and "/f/" not in route.name
    assert len(steps) == 2
    assert {s.parent.span_id for s in steps} == {route.context.span_id}
    assert {s.attributes["selenium_flow.surface"] for s in steps} == {"flow"}


def test_an_http_tool_call_is_a_child_of_its_route_span(tmp_path, monkeypatch):
    from opentelemetry.trace import SpanKind

    rec, client = _traced(tmp_path, monkeypatch)
    response = client.post(
        "/browser/navigate",
        json={"url": "https://example.test/"},
        headers=named("workflow"),
    )
    assert response.status_code == 200, response.text
    spans = rec.spans.get_finished_spans()
    [route] = [s for s in spans if s.kind is SpanKind.SERVER]
    [call_span] = [s for s in spans if s.name == "call navigate"]
    assert call_span.parent.span_id == route.context.span_id
    assert call_span.attributes["selenium_flow.surface"] == "http"


async def test_a_resize_step_is_written_back_to_the_workspace(flow_server, monkeypatch):
    """Otherwise the flow resizes the live browser and the workspace's browser
    comes back the old size the next time the Grid reaps it."""
    monkeypatch.setattr(
        flow_server.actions,
        "resize",
        lambda session_id, **kw: {
            "width": kw["width"],
            "height": kw["height"],
            "url": "u",
            "title": "t",
        },
    )
    monkeypatch.setattr(
        flow_server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    flow_server.workspaces.remember(NAMED_KEY, "browser-1", "", {"browser": "firefox"})
    await call(
        flow_server,
        flowapi.SAVE_TOOL,
        name="widen",
        steps=[{"tool": "resize", "args": {"width": 1400, "height": 900}}],
    )
    await call(flow_server, flowapi.RUN_TOOL, name="widen")
    record = record_of(flow_server.workspaces.store, NAMED)
    assert record.window == "1400x900"
    # And the browser choice survived, as reshape's merge promises.
    assert record.settings["browser"] == "firefox"


async def test_the_schema_says_how_a_parameter_reaches_an_argument(flow_server):
    """Not guessable from any tool schema: a parameter is written into a string,
    and nothing in `write`'s signature says so."""
    schema = await resource(flow_server, flowapi.SCHEMA_URI)
    described = schema["x-parameters"]["description"]
    assert "${name}" in described
    assert "single-pass" in described
    assert schema["x-parameters"]["pattern"]


async def test_the_schema_publishes_the_secret_shape_from_the_model(flow_server):
    """The MCP tool's own model rather than a copy of it, and closed — JSON
    Schema allows extra properties by default, so a consumer building from this
    could produce a misspelt reference that it accepts and save_flow refuses."""
    schema = await resource(flow_server, flowapi.SCHEMA_URI)
    secret = schema["x-secret"]["schema"]
    assert set(secret["required"]) == {"name", "key"}
    assert secret.get("additionalProperties") is False
    fields = secret["properties"]
    assert fields["name"]["minLength"] == 1
    assert fields["key"]["minLength"] == 1


# ---- what a save warns about, rather than refusing ---------------------------


async def test_a_flow_that_starts_on_whatever_page_you_are_on_is_warned_about(
    flow_server, store
):
    """A flow is responsible for being where it acts. One that starts
    by clicking whatever is under a selector reports eight green steps on the
    page before the one it meant to reach — the worst thing this server does."""
    saved = await call(
        flow_server,
        flowapi.SAVE_TOOL,
        name="risky",
        steps=[
            {
                "tool": "interact",
                "args": {"action": "click", "selector": {"css": "#go"}},
            }
        ],
    )
    assert saved["saved"] is True, "a warning is not a refusal"
    assert store.names("desktop") == ["risky"], "and it is kept"
    warning = " ".join(saved["warnings"])
    assert "whatever page the browser is already on" in warning
    assert "navigate" in warning and "assert" in warning


@pytest.mark.parametrize(
    "first",
    [
        {"tool": "navigate", "args": {"url": "https://example.test/"}},
        {"tool": "assert", "args": {"script": "return location.pathname === '/x'"}},
        {
            "tool": "interact",
            "args": {
                "action": "click",
                "selector": {"css": "#go"},
                "url": "https://example.test/",
            },
        },
    ],
    ids=["navigates", "asserts", "carries a url"],
)
async def test_a_flow_that_owns_its_starting_page_is_not_warned_about(
    flow_server, first
):
    saved = await call(flow_server, flowapi.SAVE_TOOL, name="fine", steps=[first])
    assert "warnings" not in saved


# ---- a kept file, through the run surface rather than the helper -------------


async def test_a_run_reads_a_kept_file_from_the_callers_own_library(
    flow_server, store, monkeypatch
):
    """Through `run_flow`, not `flowrun.run`. The forwarding lives in
    `run_one`, so a test that hands `library=` straight to the runner proves
    the runner and nothing about the call site that feeds it — which is exactly
    how that call site could regress on its own (Copilot, #32)."""
    asked = {}

    def reader(uri, workspace=None):
        asked["uri"], asked["workspace"] = uri, workspace
        return "export.csv", b"id,name\n1,a\n"

    monkeypatch.setattr(flow_server.actions, "read_file", reader)

    sent = {}

    class _Element:
        def send_keys(self, path):
            from pathlib import Path as _P

            sent["name"] = _P(path).name

    class _Driver:
        current_url = "https://app.test/upload"
        title = "Upload"

        def execute_script(self, *_a, **_k):
            return None

    monkeypatch.setattr(flow_server.actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.accept_local_files", lambda _d: None
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_element", lambda *a, **k: _Element()
    )
    monkeypatch.setattr(
        flow_server.workspaces, "resolved", lambda *a, **k: ("browser-1", "chrome")
    )

    # Seeded in the SHARED library, deliberately. If the flow were saved into
    # this caller's own, `document["workspace"]` and the caller's library would
    # both be `desktop` and a regression forwarding the wrong one would pass
    # unnoticed (Copilot, #32). Here they differ, so only the right one can
    # produce the expected answer.
    store.save(
        GLOBAL_WORKSPACE,
        "send-export",
        {
            "description": "Upload the export",
            "steps": [
                {
                    "tool": "upload_file",
                    "args": {
                        "selector": {"css": "input"},
                        "file": "workspace://files/export.csv",
                    },
                }
            ],
        },
    )
    report = await call(flow_server, flowapi.RUN_TOOL, name="send-export")

    assert report["status"] == "ok", report
    assert report["workspace"] == GLOBAL_WORKSPACE, "the flow came from global"
    assert asked["uri"] == "workspace://files/export.csv"
    # The CALLER's library, not the one the flow was read from.
    assert asked["workspace"] == "desktop"
    assert sent["name"] == "export.csv"


def test_a_null_place_over_http_is_absent(
    client, store
):  # a null is unset, as timeout's is
    response = client.put(
        "/flows/login",
        headers=named("acme"),
        json={"sites": None, "paths": ["/login"], "steps": GOOD},
    )
    assert response.status_code == 200
    stored = store.get("acme", "login")
    assert "sites" not in stored and stored["paths"] == ["/login"]


async def test_a_saved_flow_lists_its_keys_in_document_order(flow_server, store):
    import yaml

    from kubed.selenium_flow.flows import document as flowdoc

    await call(
        flow_server,
        flowapi.SAVE_TOOL,
        name="login",
        steps=GOOD,
        description="d",
        sites=["example.com"],
        paths=["/login"],
        parameters={"type": "object", "properties": {}},
    )
    text = store.read_text(NAMED, "login")
    keys = [k for k in yaml.safe_load(text) if k in flowdoc.DOCUMENT_KEYS]
    assert keys == ["description", "sites", "paths", "parameters", "steps"]


async def test_save_flow_describes_both_places_for_the_model(flow_server):
    from kubed.selenium_flow.flows import places

    tool = await flow_server.mcp.get_tool(flowapi.SAVE_TOOL)
    properties = tool.parameters["properties"]
    assert properties["sites"]["description"] == places.SITES_DESCRIPTION
    assert properties["paths"]["description"] == places.PATHS_DESCRIPTION


async def test_save_flow_says_a_placeless_flow_is_never_named(flow_server):  # ruling 5
    tool = await flow_server.mcp.get_tool(flowapi.SAVE_TOOL)
    assert "a flow with neither is never named" in tool.description


async def test_a_missing_flow_points_at_the_index(flow_server):
    """flow://flows is a folder: the refusal names what a model can read."""
    from mcp.shared.exceptions import MCPError

    with pytest.raises(MCPError) as missed:
        await resource(flow_server, "flow://flows/nope")
    assert "flow://flows/_index.md lists what there is" in str(missed.value)
    response = TestClient(flow_server.mcp.server.http_app()).get(
        "/flows/nope", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert "flow://flows/_index.md lists what there is" in response.json()["error"]


def test_a_missing_flow_is_named_before_a_missing_browser():
    from types import SimpleNamespace

    from kubed.selenium_flow.flows import api as flowapi

    from .conftest import manager

    workspaces = manager()
    store = SimpleNamespace(get=lambda workspace, name: None)
    with pytest.raises(ValueError, match="no flow called"):
        flowapi.run_for(store, workspaces.actions, workspaces, NAMED, "nope")


# ---- a flow follows the tabs its steps open (FLOW-59) -------------------------


def _tabbed_run(catalogue, steps, *, actions=None, binds=False, prepare=None):
    """Run ``steps`` over a `Workspaces` on `TabbedActions`, its browser open on
    `A`. Returns the workspaces, the actions and the report. ``binds``: the
    run binds its secrets from ``catalogue`` too. ``prepare(workspaces)`` is
    called just before the run."""
    from types import SimpleNamespace

    from kubed.selenium_flow.workspace.store import MemoryStore
    from kubed.selenium_flow.workspace.workspaces import Caller, Workspaces

    from .fakes import TabbedActions

    actions = actions or TabbedActions()
    workspaces = actions.workspaces = Workspaces(
        actions, MemoryStore(), catalogue=catalogue
    )
    workspaces.open_browser(Caller("w", "query"), url="https://shop.example.test/")
    actions.calls.clear()
    document = {"name": "f", "workspace": "w", "steps": steps}
    store = SimpleNamespace(get=lambda workspace, name: document)
    if prepare is not None:
        prepare(workspaces)
    report = flowapi.run_for(
        store,
        actions,
        workspaces,
        "w",
        "f",
        verbose=True,
        secrets_catalogue=catalogue if binds else None,
    )
    return workspaces, actions, report


def test_a_run_reaches_a_popup_its_step_opened_and_leaves_the_session_there():
    from .fakes import TabbedActions

    popup = "https://sso.example.test/login"
    seen = []

    class Watching(TabbedActions):
        def extract(self, session_id, **kwargs):
            seen.append(self.workspaces.origins.current("w/default", session_id))
            return super().extract(session_id, **kwargs)

    actions = Watching()
    actions.checks = [
        {},
        {
            "opened": [{"tab": "t2", "url": popup}],
            "tab": "t2",
            "url": popup,
            "title": "Sign in",
            "in_frame": False,
        },
    ]
    steps = [
        {"tool": "interact", "args": {"action": "click", "selector": {"css": "a"}}},
        {"tool": "extract", "args": {"selector": {"css": "h1"}}},
    ]
    workspaces, _, report = _tabbed_run(None, steps, actions=actions)
    try:
        assert report["status"] == "ok", report
        assert report["steps"][0]["result"]["tab"] == "t2"
        assert seen == ["https://sso.example.test"]
        assert shared_of(workspaces.store, "w").page("default") == popup
    finally:
        workspaces.scrubber.close()


def test_a_steps_opened_url_is_scrubbed_with_every_leashed_secret():
    from .fakes import FakeCatalogue, TabbedActions

    shop, other = "https://shop.example.test", "https://c.example.test"
    actions = TabbedActions()
    actions.result = {"url": f"{shop}/", "title": "Shop"}
    actions.checks = [
        {},
        {
            "opened": [{"tab": "t2", "url": f"{other}/?t=gamma-33"}],
            "tab": "t2",
            "url": f"{other}/?t=gamma-33",
            "title": "C",
            "in_frame": False,
        },
    ]
    steps = [
        {"tool": "interact", "args": {"action": "click", "selector": {"css": "a"}}}
    ]
    workspaces, _, report = _tabbed_run(
        FakeCatalogue({other: {("c", "token"): "gamma-33"}, shop: {}}),
        steps,
        actions=actions,
    )
    try:
        assert "gamma-33" not in json.dumps(report)
        assert report["steps"][0]["result"]["opened"][0]["url"] == (
            f"{other}/?t=[secret:c/token]"
        )
    finally:
        workspaces.scrubber.close()


SSO = "https://sso.example.test"
MOVED_TO_SSO = {
    "opened": [{"tab": "t2", "url": f"{SSO}/login"}],
    "tab": "t2",
    "url": f"{SSO}/login",
    "title": "Sign in",
    "in_frame": False,
}


def test_a_tab_step_is_scrubbed_with_every_leashed_secret():
    """As a single `tab` call is (SEC-40): its result can carry the pages of
    tabs the step was not on."""
    from .fakes import FakeCatalogue, TabbedActions

    shop, other = "https://shop.example.test", "https://c.example.test"

    class Switching(TabbedActions):
        def tab(self, session_id, action="list", id=None, url=None):
            self.calls.append("tab")
            return {
                "tab": "t2",
                "url": f"{shop}/",
                "title": "token gamma-33",
                "in_frame": False,
            }

    steps = [{"tool": "tab", "args": {"action": "switch", "id": "t2"}}]
    workspaces, _, report = _tabbed_run(
        FakeCatalogue({other: {("c", "token"): "gamma-33"}, shop: {}}),
        steps,
        actions=Switching(),
    )
    try:
        assert report["status"] == "ok", report
        assert "gamma-33" not in json.dumps(report)
        assert report["steps"][0]["result"]["title"] == "token [secret:c/token]"
    finally:
        workspaces.scrubber.close()


@pytest.mark.parametrize(
    "allowed_on", [SSO, "https://shop.example.test"], ids=["popup", "opener"]
)
def test_a_secret_bound_after_a_move_is_scoped_to_the_popup(allowed_on):
    """The step began on the popup the check before it moved to, so the leash
    is read there: allowed on the popup, it types; allowed only on the page
    the session left, it is refused and nothing is typed."""
    from .fakes import BindingCatalogue, TabbedActions

    actions = TabbedActions()
    actions.checks = [dict(MOVED_TO_SSO), {}]
    catalogue = BindingCatalogue(
        {allowed_on: {("p", "password"): "pi-314159"}}, on=allowed_on
    )
    steps = [
        {
            "tool": "write",
            "args": {
                "selector": {"css": "#p"},
                "secret": {"name": "p", "key": "password"},
            },
        }
    ]
    workspaces, _, report = _tabbed_run(catalogue, steps, actions=actions, binds=True)
    try:
        assert "pi-314159" not in json.dumps(report)
        if allowed_on == SSO:
            assert report["status"] == "ok", report
            assert "write" in actions.calls
        else:
            assert report["status"] != "ok", report
            assert "write" not in actions.calls
    finally:
        workspaces.scrubber.close()


def test_a_step_refused_after_a_move_says_it_moved_before_the_step():
    from kubed.selenium_flow import faults

    from .fakes import TabbedActions

    def refuse(workspaces):
        def refused(*args, **kwargs):
            raise faults.Controlled("a person has control of this browser")

        workspaces.calls.begin = refused

    actions = TabbedActions()
    actions.checks = [dict(MOVED_TO_SSO)]
    steps = [{"tool": "extract", "args": {"selector": {"css": "h1"}}}]
    workspaces, _, report = _tabbed_run(None, steps, actions=actions, prepare=refuse)
    try:
        said = json.dumps(report)
        assert f"The session moved to tab t2 ({SSO}/login) before this call." in said
        assert "extract" not in actions.calls
    finally:
        workspaces.scrubber.close()
