"""Every URL a caller names is judged against its workspace's sites lists, on
every surface, before the browser is touched (WS-102).

A real server over a scripted browser, with a `workspace.yaml` on disk: a
surface or a flow step that skips the check would reach the browser.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from urllib.parse import quote

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import kubed.selenium_flow
from kubed.selenium_flow.names import CONFIG_FILE
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import TOKEN, calling_as, log_lines
from .fakes import ScriptedDriver
from .jwks import ADMIN_CLIENT, AUDIENCE

pytestmark = pytest.mark.unit

WS = "sites"
BLOCKED = "https://other.example/secret/path?token=t"
REFUSED = (
    "other.example is not one of the sites this workspace may visit "
    "(sites.allow). An admin adds it in workspace.yaml"
)
UNREADABLE = (
    "this URL's host or port cannot be read, so the sites this workspace may "
    "visit cannot allow it: check the URL"
)


def build(tmp_path, monkeypatch, **settings):
    """A server whose workspace allows only example.com, with one browser for
    every open, which records what it is asked."""
    folder = tmp_path / "workspaces" / WS
    folder.mkdir(parents=True)
    (folder / CONFIG_FILE).write_text("sites:\n  allow: [example.com]\n")
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}}
        | settings
    )
    driver = ScriptedDriver()
    opened = []
    monkeypatch.setattr(
        server.actions.grid, "open", lambda *a, **k: opened.append(1) or driver
    )
    monkeypatch.setattr(server.actions.grid, "reconnect", lambda _id: driver)
    monkeypatch.setattr(server.actions.grid, "quit", lambda _id: None)
    server.driver, server.opened = driver, opened
    return server


@pytest.fixture
def server(tmp_path, monkeypatch):
    """`build`, open to everyone, called as the workspace."""
    server = build(tmp_path, monkeypatch)
    calling_as(monkeypatch, WS)
    return server


def gets(server) -> list[str]:
    return [args[0] for name, *args in server.driver.log if name == "get"]


async def test_a_tool_is_refused_and_the_browser_never_goes_there(server, mcp_log):
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("navigate", {"url": BLOCKED})
    assert str(refused.value) == f"Error calling tool 'navigate': {REFUSED}"
    assert not any("other.example" in url for url in gets(server))
    # Logged as any 409 over MCP is (ERR-30): one line naming the site and
    # nothing else of the URL (ERR-35).
    said = [r for r in mcp_log if "Error calling tool" in r[1]]
    assert [level for level, *_ in said] == [logging.WARNING]
    assert said[0][1].endswith(REFUSED) and "secret/path" not in said[0][1]


async def test_open_session_naming_a_refused_url_costs_the_held_browser_nothing(
    server,
):
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("open_session", {"url": BLOCKED})
    assert str(refused.value) == f"Error calling tool 'open_session': {REFUSED}"
    http = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})
    answered = http.post("/browser", json={"url": BLOCKED})
    assert (answered.status_code, answered.json()) == (409, {"error": REFUSED})
    assert server.opened == [1], "the browser the workspace holds is kept"


@pytest.mark.parametrize(
    "route, body",
    [
        ("/browser/navigate", {"url": BLOCKED}),
        ("/browser/tab", {"action": "open", "url": BLOCKED}),
        ("/browser/extract", {"selector": {"css": "h1"}, "url": BLOCKED}),
    ],
)
async def test_a_route_is_refused_with_a_409(server, route, body):
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
    http = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})
    with log_lines("kubed.selenium_flow.routes", logging.DEBUG) as lines:
        answered = http.post(route, json=body)
    assert (answered.status_code, answered.json()) == (409, {"error": REFUSED})
    assert not any("other.example" in url for url in gets(server))
    assert [level for level, *_ in lines] == [logging.INFO]


async def test_a_sub_session_is_judged_by_its_workspaces_lists(server, mcp_log):
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {"session": "tester-7f3a"})
        with pytest.raises(ToolError) as refused:
            await client.call_tool(
                "navigate", {"url": BLOCKED, "session": "tester-7f3a"}
            )
    assert str(refused.value) == f"Error calling tool 'navigate': {REFUSED}"
    assert not any("7f3a" in text for _, text, _ in mcp_log)


async def test_a_flow_step_is_refused_and_the_run_carries_on_when_told(server):
    steps = [
        {
            "tool": "interact",
            "args": {"action": "click", "selector": {"css": "#go"}, "url": BLOCKED},
            "onError": "continue",
        },
        {"tool": "navigate", "args": {"url": "https://example.com/next"}},
    ]
    server.flows.save(WS, "trip", {"steps": steps})
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        ran = await client.call_tool("run_flow", {"name": "trip"}, raise_on_error=False)
    first, second = ran.structured_content["steps"]
    assert (first["ok"], first["error"]) == (False, REFUSED)
    assert second["ok"] is True
    assert gets(server)[-1] == "https://example.com/next"
    assert not any("other.example" in url for url in gets(server))


async def test_a_flow_marked_unreachable_still_runs(server):
    steps = [
        {"tool": "navigate", "args": {"url": BLOCKED}, "onError": "continue"},
        {"tool": "navigate", "args": {"url": "https://example.com/next"}},
    ]
    server.flows.save(WS, "off", {"sites": ["other.example"], "steps": steps})
    http = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})
    (listed,) = http.get("/flows").json()["flows"]
    assert listed["unreachable"] is True
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        ran = await client.call_tool("run_flow", {"name": "off"}, raise_on_error=False)
    first, second = ran.structured_content["steps"]
    assert (first["ok"], first["error"]) == (False, REFUSED)
    assert second["ok"] is True
    assert gets(server)[-1] == "https://example.com/next"


async def test_an_unreadable_host_is_a_400_that_quotes_none_of_it(server, mcp_log):
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("navigate", {"url": "https://exa mple.com/"})
    assert str(refused.value) == f"Error calling tool 'navigate': {UNREADABLE}"
    assert not any("exa mple" in text for _, text, _ in mcp_log)


# ---- nothing an agent reaches changes the lists (WS-99) --------------------

NEW_LISTS = "sites:\n  allow: [example.com, other.example]\n"
CONFIG_ROUTE = "/admin/workspaces/{key}/config"
# Server-sent events: a GET that is admitted never ends.
STREAMS = {"/admin/events", "/admin/workspaces/{key}/tail"}


def lists(tmp_path) -> dict:
    """Every workspace's config, as bytes."""
    return {
        path: path.read_bytes()
        for path in (tmp_path / "workspaces").glob(f"*/{CONFIG_FILE}")
    }


def put_back(tmp_path, before: dict) -> None:
    for path in lists(tmp_path).keys() - before.keys():
        path.unlink()
    for path, data in before.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def filled(schema: dict, defs: dict):
    """A value of ``schema``'s shape that names a site off the lists."""
    if "$ref" in schema:
        return filled(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
    for union in ("anyOf", "oneOf"):
        if union in schema:
            return filled(
                next(s for s in schema[union] if s.get("type") != "null"), defs
            )
    if "enum" in schema or "const" in schema:
        return schema.get("enum", [schema.get("const")])[0]
    kind = schema.get("type")
    if kind == "array":
        return [filled(schema.get("items", {}), defs)]
    if kind == "object":
        properties = schema.get("properties", {})
        return {
            k: filled(properties.get(k, {}), defs) for k in schema.get("required", [])
        }
    return {"integer": 1, "number": 1, "boolean": True}.get(kind, "other.example")


async def tools_that_change_the_lists(server, tmp_path) -> set[str]:
    """Every published tool, called with its required arguments and then with
    all of them."""
    before, changed = lists(tmp_path), set()
    tools = await server.mcp.server.list_tools()
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
        for tool in tools:
            properties = tool.parameters.get("properties", {})
            defs = tool.parameters.get("$defs", {})
            for names in (tool.parameters.get("required", []), properties):
                args = {name: filled(properties[name], defs) for name in names}
                await client.call_tool(tool.name, args, raise_on_error=False)
                if lists(tmp_path) != before:
                    changed.add(tool.name)
                    put_back(tmp_path, before)
    return changed


def route_answers(server, tmp_path, credential: str | None) -> dict:
    """``{(method, path): (status, changed the lists)}`` for every route the
    server has, asked with ``credential`` as the bearer."""
    app = server.mcp.server.http_app()
    headers = {"Sf-Workspace": WS}
    if credential:
        headers["Authorization"] = f"Bearer {credential}"
    http = TestClient(app, headers=headers, raise_server_exceptions=False)
    body = {
        "text": NEW_LISTS,
        "sites": ["other.example"],
        "allow": ["other.example"],
        "site": "other.example",
        "name": CONFIG_FILE,
        "steps": [{"tool": "navigate", "args": {"url": "https://example.com/"}}],
        "tags": ["other"],
    }
    before, answers = lists(tmp_path), {}
    for route in app.routes:
        # `/mcp` is the tools, called above.
        if not isinstance(route, Route) or route.path == "/mcp":
            continue
        path = route.path
        for param in route.param_convertors:
            path = path.replace(f"{{{param}}}", WS if param == "key" else CONFIG_FILE)
        for method in sorted(route.methods - {"HEAD"}):
            if method == "GET" and route.path in STREAMS:
                continue
            status = http.request(method, path, json=body).status_code
            changed = lists(tmp_path) != before
            answers[method, route.path] = (status, changed)
            if changed:
                put_back(tmp_path, before)
    return answers


def changers(answers: dict) -> set:
    return {route for route, (_, changed) in answers.items() if changed}


async def test_no_tool_changes_the_lists(server, tmp_path):
    assert await tools_that_change_the_lists(server, tmp_path) == set()


def test_only_the_admins_sign_in_changes_the_lists_over_http(
    tmp_path, monkeypatch, issuer
):
    server = build(
        tmp_path,
        monkeypatch,
        auth={"token": TOKEN},
        oidc={
            "issuer": issuer.issuer,
            "audience": AUDIENCE,
            "jwks_uri": issuer.jwks_uri,
            "roles": ["mcp"],
            "client_id": ADMIN_CLIENT,
            "admin_roles": ["admin"],
        },
    )
    writes = {("PUT", CONFIG_ROUTE), ("DELETE", CONFIG_ROUTE)}
    refused = {
        None: 401,
        issuer.mint(): 401,  # an agent's sign-in
        issuer.mint_admin(roles=("mcp",)): 403,  # the admin page's, no admin role
    }
    for credential, status in refused.items():
        answers = route_answers(server, tmp_path, credential)
        assert changers(answers) == set()
        assert {answers[route][0] for route in writes} == {status}
    # The server's token is the admin's sign-in, and even with it only the
    # admin's config routes write.
    answers = route_answers(server, tmp_path, TOKEN)
    assert changers(answers) == writes
    assert {answers[route][0] for route in writes} == {200}


async def test_a_tool_or_route_that_writes_the_lists_is_found(server, tmp_path):
    """The two checks above are only as good as what they can find."""
    config = tmp_path / "workspaces" / WS / CONFIG_FILE

    def allow_site(site: str) -> str:
        config.write_text(f"sites:\n  allow: [example.com, {site}]\n")
        return "ok"

    async def put_sites(request):
        config.write_text(NEW_LISTS)
        return JSONResponse({})

    server.mcp.server.tool(allow_site)
    server.mcp.server.custom_route("/sites", methods=["PUT"])(put_sites)
    assert await tools_that_change_the_lists(server, tmp_path) == {"allow_site"}
    # This server has no token, so its admin routes admit anyone.
    assert changers(route_answers(server, tmp_path, None)) == {
        ("PUT", "/sites"),
        ("PUT", CONFIG_ROUTE),
        ("DELETE", CONFIG_ROUTE),
    }


# Everything that leads to the file: where it is, its writers, and its name.
REACHES_THE_FILE = {
    "config_path",
    "write_config",
    "remove_config",
    "CONFIG_FILE",
    CONFIG_FILE,
}


def reaches_the_file(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            name = node.attr
            # `Configs.save` and `.remove`, by what they are called on.
            on = getattr(node.value, "attr", getattr(node.value, "id", None))
            if on == "configs" and name in ("save", "remove"):
                found.add(f"configs.{name}")
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Constant) and node.value == CONFIG_FILE:
            name = node.value
        else:
            continue
        if name in REACHES_THE_FILE:
            found.add(name)
    return found


def test_only_the_admins_route_calls_what_writes_a_config():
    """Holds what calling with made-up arguments cannot: a writer only some
    argument reaches. The whole map of files to names is compared, so it fails
    when a new file uses one of the names, when a listed file takes up another
    of them, and when a writer is renamed. One more call of a name already
    listed for its file passes."""
    package = Path(kubed.selenium_flow.__file__).parent
    found = {}
    for path in package.rglob("*.py"):
        names = reaches_the_file(ast.parse(path.read_text()))
        if names:
            found[path.relative_to(package).as_posix()] = names
    assert found == {
        "http/admin/config.py": {"configs.save", "configs.remove"},
        "workspace/config.py": {
            "CONFIG_FILE",
            "config_path",
            "write_config",
            "remove_config",
        },
        "flows/store.py": {"CONFIG_FILE", "config_path"},
        "names.py": {"CONFIG_FILE", CONFIG_FILE},
        "secrets.py": {"CONFIG_FILE"},
    }


async def test_the_flow_doors_do_not_reach_the_lists(server, tmp_path):
    """The doors that write a YAML file the caller names."""
    config = tmp_path / "workspaces" / WS / CONFIG_FILE
    before = config.read_bytes()
    steps = [{"tool": "navigate", "args": {"url": "https://example.com/"}}]
    body = {"sites": ["other.example"], "steps": steps}
    http = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})
    async with Client(server.mcp.server) as client:
        for name, status in (
            ("workspace", 200),
            (CONFIG_FILE, 200),
            ("../workspace", 404),
        ):
            for tool, args in (
                ("save_flow", {"name": name, **body}),
                ("delete_flow", {"name": name}),
            ):
                await client.call_tool(tool, args, raise_on_error=False)
            path = f"/flows/{quote(name, safe='')}"
            put, deleted = http.put(path, json=body), http.delete(path)
            assert (put.status_code, deleted.status_code) == (status, status), name

        assert config.read_bytes() == before
        await client.call_tool("open_session", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("navigate", {"url": BLOCKED})
    assert str(refused.value) == f"Error calling tool 'navigate': {REFUSED}"
