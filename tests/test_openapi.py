"""The generated OpenAPI document.

The point of generating rather than writing it is that it cannot describe an API
different from the one that runs. These tests hold that line: the request
schemas must BE the MCP tool schemas.

Everything here builds the spec in-process. There is no file on disk to compare
against — ``openapi.yaml`` is a build artifact, produced by
``scripts/generate_openapi.py`` and not committed — so the thing under test is
what the server would actually serve.
"""

import pytest
import yaml
from starlette.testclient import TestClient

from kubed.selenium_flow.core.capabilities import (
    ACTION_IN_PATH,
    CAPABILITIES,
    ENDPOINTS,
    FLOW_HINT,
    FLOWS_HINT,
    capability,
)
from kubed.selenium_flow.spec import PLACEHOLDER_VERSION, RESPONSES, build_spec
from kubed.selenium_flow.spec.builder import _hoisted
from kubed.selenium_flow.spec.schemas import FLOW_SCHEMAS


def route_for(path: str, action: str) -> str:
    """Where one action is served, which the spec must describe it at."""
    return f"/browser/{path}" + ("/{action}" if action == ACTION_IN_PATH else "")


pytestmark = pytest.mark.unit


@pytest.fixture
async def spec(server):
    return await build_spec(server.mcp, ENDPOINTS, "", authenticated=True)


async def test_it_is_openapi_31(spec):
    """3.1, because it is a superset of JSON Schema.

    That is what lets the tool schemas be embedded verbatim rather than
    down-converted, which is the whole basis of the no-drift guarantee.
    """
    assert spec["openapi"] == "3.1.0"


async def test_every_endpoint_is_documented(spec):
    for path, action in ENDPOINTS.items():
        assert route_for(path, action) in spec["paths"]
    assert "/health" in spec["paths"]


async def test_the_browser_resource_carries_its_three_methods(spec):
    """Opening, reading and ending are methods on the browser this caller
    holds, not paths of their own."""
    assert set(spec["paths"]["/browser"]) == {"post", "get", "delete"}


async def test_every_operation_says_how_to_name_a_workspace(spec):
    """It is the one thing a caller must supply and the only thing that is not
    a body field, so an operation that does not publish it cannot be called by
    a generated client."""
    ops = {"/health", "/started", "/ready", "/info"}
    for path, operations in spec["paths"].items():
        # The ops endpoints are about the process, not about a workspace.
        if path in ops:
            continue
        for method, operation in operations.items():
            names = {p["name"] for p in operation.get("parameters", [])}
            assert {"Sf-Workspace", "workspace"} <= names, f"{method} {path}"
            # Its alias is described in Sf-Workspace's entry, never published as
            # a second parameter (spec 2026-11-12-x-workspace-alias, ruling 7).
            assert "X-Workspace" not in names, f"{method} {path}"


async def test_request_schemas_are_the_tool_schemas(server, spec):
    """The anti-drift guarantee, asserted rather than assumed — and it is now
    plain equality.

    There used to be three sanctioned transforms on the way through, all of them
    consequences of the HTTP surface having no workspace of its own. It has one
    now, so a request body here IS the tool's schema.

    The only thing still applied is `_hoisted`, which is presentation rather
    than content: a nested model's definition moves from the schema's own
    `$defs` into the document's components, because a `$ref` resolves against
    the document root and would otherwise point at nothing.

    Compared against the *registered* tool, not a listing of them. A listing is
    shaped for the client asking for it, and comparing the document to one
    client's view is what let session_id disappear from the spec unnoticed.
    """
    for action in ENDPOINTS.values():
        if action == ACTION_IN_PATH:
            continue  # its `action` is a path parameter; asserted below
        tool = await server.mcp.get_tool(action)
        documented = spec["components"]["schemas"][
            "".join(p.capitalize() for p in action.split("_")) + "Request"
        ]
        expected, _ = _hoisted(tool.parameters)
        assert documented == expected, action


async def test_the_mouse_action_is_a_path_parameter_not_a_body_field(server, spec):
    """The one place the body is not the whole tool schema, and it is a shape
    difference rather than a content one: the choice moved into the path, so it
    is published there — with its enum intact, so a generated client still sees
    every action."""
    operation = spec["paths"]["/browser/interact/{action}"]["post"]
    in_path = next(p for p in operation["parameters"] if p["in"] == "path")
    assert in_path["name"] == "action"
    assert "click" in in_path["schema"].get("enum", [])
    body = spec["components"]["schemas"]["InteractRequest"]
    assert "action" not in body["properties"]


async def test_a_nested_model_is_published_as_its_own_schema(spec):
    """`secret` is a typed model, not a bare object, so a client is told it
    needs `name` and `key` instead of guessing at a blob."""
    defined = spec["components"]["schemas"]
    assert "SecretRef" in defined
    assert set(defined["SecretRef"]["required"]) == {"name", "key"}
    # And every reference to it resolves inside the document.
    ref = defined["WriteRequest"]["properties"]["secret"]
    assert "$defs" not in defined["WriteRequest"]
    assert "#/$defs/" not in str(ref)


async def test_no_endpoint_publishes_a_browser_id(server, spec):
    """The inversion of what this file used to assert, and the whole of E18: the
    Grid's session id is how a browser is reached and is not part of the
    contract. A caller names a workspace; it never holds an id."""
    for action in ENDPOINTS.values():
        schema = spec["components"]["schemas"][
            "".join(p.capitalize() for p in action.split("_")) + "Request"
        ]
        assert "session_id" not in schema.get("properties", {}), action


async def test_tools_leave_session_id_optional(server):
    """The mirror of the above: the workspace fills it in for an agent."""
    click = await server.mcp.get_tool("interact")
    assert "session_id" not in click.parameters["required"]


async def test_every_action_declares_a_response_shape(spec):
    """Responses are the hand-written half, so coverage is checked."""
    assert set(ENDPOINTS.values()) <= set(RESPONSES)
    # The browser resource's own methods are actions too, and are documented
    # from the same table even though they are not in ENDPOINTS.
    assert {"open_session", "end_browser"} <= set(RESPONSES)


async def test_health_is_exempt_from_security(spec):
    """A kubelet has no token; the document must say so."""
    assert spec["paths"]["/health"]["get"]["security"] == []
    assert spec["security"] == [{"bearerAuth": []}]


async def test_operations_carry_a_summary_and_description(spec):
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            assert op["summary"], f"{method} {path} has no summary"
            assert op["operationId"], f"{method} {path} has no operationId"


def test_the_document_validates(server_spec_yaml):
    """Validated with a real validator, not just eyeballed.

    Run against the generated document rather than a checked-in copy, so what is
    validated is what the server serves and what the artifact is written from.
    """
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(yaml.safe_load(server_spec_yaml))


@pytest.fixture
async def server_spec_yaml(server):
    spec = await build_spec(server.mcp, ENDPOINTS, "", authenticated=True)
    spec["info"]["version"] = PLACEHOLDER_VERSION
    return yaml.safe_dump(spec, sort_keys=False, width=100)


def test_the_endpoint_serves_it_without_a_token(open_server):
    """The contract is readable before you hold a credential."""
    client = TestClient(open_server.mcp.server.http_app())
    response = client.get("/openapi.yaml")
    assert response.status_code == 200
    assert "yaml" in response.headers["content-type"]
    assert yaml.safe_load(response.text)["openapi"] == "3.1.0"


def test_json_is_served_too(open_server):
    client = TestClient(open_server.mcp.server.http_app())
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Selenium Flow"


async def test_the_multipart_upload_schema_accepts_every_selector(spec):
    """The one request schema that is hand-written, and so the one that drifts.

    Every other request body IS the tool schema, so adding a parameter updates
    the contract for free. The multipart form for /browser/upload is written out
    by hand — it has to be, because a file part is not something a JSON tool
    schema can describe — and it silently kept describing an xpath-only,
    xpath-required upload after the route had started accepting css.
    """
    form = spec["paths"]["/browser/upload"]["post"]["requestBody"]["content"]
    properties = form["multipart/form-data"]["schema"]["properties"]
    assert "selector" in properties


async def test_the_multipart_schema_does_not_require_a_named_selector(spec):
    """It cannot say "exactly one of these two" without a oneOf, so it must not
    claim either is mandatory — a contract that forbids a call the route accepts
    is worse than one that is merely permissive. `browser.locator` is what
    actually refuses, with a 400 naming both."""
    schema = spec["paths"]["/browser/upload"]["post"]["requestBody"]["content"][
        "multipart/form-data"
    ]["schema"]
    assert "required" not in schema, "the workspace is a header, not a form field"


async def test_every_multipart_field_is_one_the_action_accepts(actions, spec):
    """The other direction of the same drift: a hand-written field that no
    longer exists would be advertised to every generated client."""
    import inspect

    accepted = set(inspect.signature(actions.upload_file).parameters)
    form = spec["paths"]["/browser/upload"]["post"]["requestBody"]["content"]
    advertised = set(form["multipart/form-data"]["schema"]["properties"])
    # `session` is the route's own, never the action's (SURF-46).
    assert advertised - {"session_id"} <= accepted | {"session"}


# ---- the /flows half, which is hand-written and therefore drifts ------------


async def test_every_flow_endpoint_is_in_the_published_contract(spec):
    """The guard the multipart upload schema did not have until it had already
    drifted: these paths are written by hand, so the list is held against the
    one the server actually binds."""
    from kubed.selenium_flow.flows.api import FLOW_ROUTES

    published = {
        (method, path)
        for path, operations in spec["paths"].items()
        for method in operations
        if path.startswith("/flows")
    }
    assert published == {
        (method, f"/flows{template}")
        for method, template in FLOW_ROUTES.values()
        if not template.startswith("/schemas")
    }


async def test_the_flow_endpoints_are_tagged_apart_from_the_browser_ones(spec):
    """They are a layer above /browser, and a docs UI should group them so."""
    tags = {t["name"] for t in spec["tags"]}
    assert "flows" in tags
    for path, operations in spec["paths"].items():
        if path.startswith("/flows") or path == "/schemas/flow":
            for method, operation in operations.items():
                assert operation["tags"] == ["flows"], f"{method} {path}"


async def test_a_flow_listing_does_not_advertise_the_steps(spec):
    """`step_count`, not `steps` — the contract has to say the same thing the
    store does, or a generated client unpacks a list that is an int."""
    summary = spec["components"]["schemas"]["FlowSummary"]["properties"]
    assert "step_count" in summary
    assert "steps" not in summary


async def test_saving_requires_the_steps_and_takes_the_name_from_the_path(spec):
    """A flow is a resource: PUT /flows/{name} says which flow in the path, so
    `name` is not a body field and cannot disagree with the one in the URL."""
    operation = spec["paths"]["/flows/{name}"]["put"]
    assert {p["name"] for p in operation["parameters"] if p["in"] == "path"} == {"name"}
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert schema["required"] == ["steps"]
    assert "name" not in schema["properties"]


async def test_every_flow_response_schema_it_references_exists(spec):
    """A $ref to a schema nobody defined renders as a blank box in every docs
    UI and fails a strict linter."""
    defined = set(spec["components"]["schemas"])
    for path, operations in spec["paths"].items():
        if not (path.startswith("/flows") or path == "/schemas/flow"):
            continue
        for method, operation in operations.items():
            for block in operation["responses"].values():
                schema = block["content"]["application/json"]["schema"]
                ref = schema.get("$ref")
                if ref:
                    assert ref.split("/")[-1] in defined, f"{method} {path} -> {ref}"


async def test_the_http_surface_has_a_workspace_to_be_fresh_from_now(spec, server):
    """`fresh` says "do not go back to the page my workspace was last on". It used
    to be dropped from this contract because `routes.py` never touched
    `Workspaces` and there was no workspace to go back to; both surfaces have
    the same one now."""
    published = spec["components"]["schemas"]["OpenSessionRequest"]["properties"]
    assert "fresh" in published
    assert (
        "fresh" in (await server.mcp.get_tool("open_session")).parameters["properties"]
    )


async def test_a_saved_flows_warnings_are_in_the_published_contract(spec):
    """`save_one` returns them conditionally, and the /flows schemas are the
    hand-written half of this document — so a field added there is invisible to
    a generated client until it is declared (Copilot, #31)."""
    saved = spec["components"]["schemas"]["FlowSaved"]["properties"]
    assert saved["warnings"]["type"] == "array"


async def test_a_run_reports_step_url_in_the_published_contract(spec):
    step = spec["components"]["schemas"]["FlowRun"]["properties"]["steps"]["items"]
    assert "url" in step["properties"]


async def test_the_upload_form_offers_every_source_the_action_takes(spec, server):
    """The multipart schema is hand-written while the JSON one is derived, so
    the two drift in exactly one direction: a new source appears in JSON and
    not in the form."""
    upload = await server.mcp.get_tool("upload_file")
    sources = {"text", "content", "file"} & set(upload.parameters["properties"])
    form = spec["paths"]["/browser/upload"]["post"]["requestBody"]["content"][
        "multipart/form-data"
    ]["schema"]["properties"]
    assert sources <= set(form)
    # Ruling 3: a file on the server's own disk is no source on either surface.
    assert "path" not in upload.parameters["properties"]
    assert (
        "path" not in spec["components"]["schemas"]["UploadFileRequest"]["properties"]
    )


async def test_uploading_a_kept_file_needs_no_library_field_on_either_surface(
    spec, server
):
    """`upload_file(session=...)` existed because an HTTP caller had no other
    way to say which library a kept file came from. It names its workspace like
    everything else now, so no field names a library on either surface. The
    action's own `workspace` argument is a flow run's injection, and is
    published nowhere either. `session` is every acting tool's now: which of
    the workspace's sessions the call acts in (SURF-46), the same on both."""
    upload = spec["paths"]["/browser/upload"]["post"]["requestBody"]["content"]
    published = spec["components"]["schemas"]["UploadFileRequest"]["properties"]
    multipart = upload["multipart/form-data"]["schema"]["properties"]
    tool = await server.mcp.get_tool("upload_file")
    assert "workspace" not in published
    assert "workspace" not in multipart
    assert "workspace" not in tool.parameters["properties"]
    session = tool.parameters["properties"]["session"]["description"]
    assert published["session"]["description"] == session
    assert multipart["session"]["description"] == session
    assert "library" not in session


async def test_a_flow_run_declares_the_site_data_it_reports(spec):
    """A reopen's report rides on the run; no step carries one any more."""
    from kubed.selenium_flow.core.capabilities import REOPENED_HINT
    from kubed.selenium_flow.spec.schemas import SITE_DATA_HINT

    run = spec["components"]["schemas"]["FlowRun"]
    assert run["properties"]["site_data"] == SITE_DATA_HINT
    assert run["properties"]["reopened"] == REOPENED_HINT
    assert "site_data" not in run["properties"]["steps"]["items"]["properties"]
    assert "reopened" not in run["properties"]["steps"]["items"]["properties"]


def test_every_response_that_can_carry_site_data_declares_the_notice():
    from kubed.selenium_flow.core.capabilities import (
        CAPABILITIES,
        REOPENED_HINT,
        capability,
    )

    for row in CAPABILITIES:
        props = (row.response or {}).get("properties", {})
        if "site_data" in props and row.name != "open_session":
            assert props.get("reopened") == REOPENED_HINT, row.name
    assert "reopened" not in capability("open_session").response["properties"]


async def test_the_session_status_declares_its_site_data_summary(spec):
    declared = spec["components"]["schemas"]["WorkspaceStatus"]["properties"][
        "site_data"
    ]
    assert declared["properties"]["sites"]["type"] == "integer"
    assert declared["properties"]["uri"]["type"] == "string"
    assert "only" in declared["description"]


async def test_a_body_that_is_gone_is_not_told_to_open_a_browser(spec):
    """For a body, a new browser cannot bring it back, and an open without
    capture forgets what was captured: its 404 says so, not "retry"."""
    shared = spec["paths"]["/browser/extract"]["post"]["responses"]["404"][
        "description"
    ]
    body = spec["paths"]["/browser/network-body"]["post"]["responses"]["404"][
        "description"
    ]
    assert body != shared and "retry" in shared.lower()
    assert "body" in body and "Open a new one" not in body
    # The 404 the capability gives once the workspace has no session (spotless 1).
    assert "no session is open in this workspace" in body.lower()


async def test_captured_dropped_says_it_counts_since_the_buffer_began(spec):
    """R1-6: its neighbours count since the last navigation; it does not."""
    captured = spec["components"]["schemas"]["WorkspaceStatus"]["properties"][
        "captured"
    ]
    said = captured["properties"]["dropped"]["description"]
    assert "not since the last navigation" in said


def test_the_downloads_listing_is_the_sessions(spec):  # ruling 9
    operation = spec["paths"]["/browser/downloads"]["get"]
    assert operation["x-mcp-resource"] == "session://downloads"
    assert operation["tags"] == ["browser"]
    assert "/files/downloads" not in spec["paths"]
    assert "/files/{folder}/{name}/kept" in spec["paths"]


def test_the_downloads_listing_says_its_own_400(spec):  # ruling 8
    downloads = spec["paths"]["/browser/downloads"]["get"]["responses"]["400"]
    screenshots = spec["paths"]["/files/screenshots"]["get"]["responses"]["400"]
    assert "No session is open" in downloads["description"]
    assert "DATA_DIR" not in downloads["description"]
    assert "No session is open" not in screenshots["description"]


@pytest.mark.parametrize("schema", ["Flow", "FlowSummary", "FlowSaved"])
async def test_a_flow_publishes_where_it_applies(spec, schema):
    properties = spec["components"]["schemas"][schema]["properties"]
    for key in ("sites", "paths"):
        assert properties[key]["type"] == "array"
        assert properties[key]["items"] == {"type": "string"}


async def test_flow_schema_resource_describes_both_places(server):
    from kubed.selenium_flow.flows import api as flowapi
    from kubed.selenium_flow.flows import places

    schema = await flowapi._document_schema(flowapi.Schemas(server.mcp))
    assert schema["properties"]["sites"]["description"] == places.SITES_DESCRIPTION
    assert schema["properties"]["paths"]["description"] == places.PATHS_DESCRIPTION


async def test_the_published_save_body_takes_every_document_key(spec):
    """The save body is hand-written, so a new DOCUMENT_KEYS key is invisible
    to a generated client until it is declared there."""
    from kubed.selenium_flow.flows.document import DOCUMENT_KEYS

    operation = spec["paths"]["/flows/{name}"]["put"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert set(DOCUMENT_KEYS) <= set(schema["properties"])
    assert set(schema["properties"]) - set(DOCUMENT_KEYS) <= {"workspace"}


def test_every_page_report_publishes_flows_here():  # ruling 7
    missing = [
        row.name
        for row in CAPABILITIES
        if "url" in row.response.get("properties", {})
        and "flows_here" not in row.response["properties"]
    ]
    assert missing == []
    assert (
        RESPONSES["current_workspace"]["properties"]["flows_here"]["items"] == FLOW_HINT
    )
    assert FLOW_SCHEMAS["FlowRun"]["properties"]["flows_here"] is FLOWS_HINT
    assert FLOWS_HINT["maxItems"] == 10


def test_every_place_a_refused_tab_is_shown_publishes_off_sites():  # WS-107
    nullable = ["string", "null"]
    session = capability("open_session").response["properties"]
    status = RESPONSES["current_workspace"]["properties"]
    listed = capability("tab").response["properties"]["tabs"]["items"]["properties"]
    entries = [session["others"]["items"], status["sessions"]["items"]]
    shown = [listed, status["tabs"]["items"]["properties"]]
    shown += [entry["properties"] for entry in entries]
    for row in CAPABILITIES:
        props = row.response.get("properties", {})
        if "opened" not in props:
            continue
        shown.append(props)
        shown.append(props["opened"]["items"]["properties"])
    for props in shown:
        assert "off_sites" in props
        assert props["url"]["type"] == nullable
        assert props.get("title", {"type": nullable})["type"] == nullable
    # The open's `url` is empty where its title is null.
    assert "off_sites" in session
    assert session["url"]["type"] == "string"
    assert session["title"]["type"] == nullable


def test_open_session_s_hint_is_for_the_page_it_opened_on():  # ruling 19
    """open_session hints every time, so FLOWS_HINT's "a different page" is
    not true of it; the shape is the same."""
    hint = capability("open_session").response["properties"]["flows_here"]
    assert hint["items"] == FLOW_HINT
    assert hint["maxItems"] == FLOWS_HINT["maxItems"]
    assert "different page" not in hint["description"]
    assert "opened on" in hint["description"]
    assert "run_flow" in hint["description"]
