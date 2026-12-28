"""What an agent sees of its workspace's config, and the refusal a broken one is.

`workspace://current` carries the config's rows and the link to the admin UI's
view of it. A file that does not parse or validate refuses every MCP call and
every Token-door request that names its workspace, at the edge, before anything
the call would do, until an admin fixes it.
"""

import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceTemplateReference
from starlette.testclient import TestClient

from kubed.selenium_flow import main
from kubed.selenium_flow.config import RETIRED_ENV, ConfigError, refusal
from kubed.selenium_flow.names import CONFIG_FILE
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import NAMED, OTHER, TOKEN, calling_as
from .fakes import configured, record_of, request

pytestmark = pytest.mark.unit

AUTH = {"Authorization": f"Bearer {TOKEN}"}
BROKEN = "colour: blue\n"
REFUSED = "this workspace's config is invalid"


def built(tmp_path, **server) -> SeleniumMCP:
    """A server with a data dir; ``server`` is its `server` section."""
    return SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(tmp_path)},
            "server": server,
        }
    )


def put_file(tmp_path, text, name=NAMED):
    folder = tmp_path / "workspaces" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CONFIG_FILE).write_text(text)
    return folder / CONFIG_FILE


async def current(server, uri="workspace://current"):
    async with Client(server.mcp.server) as client:
        return json.loads((await client.read_resource(uri))[0].text)


# ---- the context -----------------------------------------------------------------


async def test_the_context_carries_every_setting_with_its_source(tmp_path, monkeypatch):
    server = built(tmp_path)
    calling_as(monkeypatch, NAMED)
    assert (await current(server))["config"] == {
        "flows.global": {"value": None, "source": "default"},
        "secrets.entries": {"value": None, "source": "default"},
        "sites.allow": {"value": None, "source": "default"},
        "sites.block": {"value": None, "source": "default"},
    }
    put_file(tmp_path, "flows:\n  global: [shop]\n")
    assert (await current(server))["config"] == {
        "flows.global": {"value": ["shop"], "source": "workspace"},
        "secrets.entries": {"value": None, "source": "default"},
        "sites.allow": {"value": None, "source": "default"},
        "sites.block": {"value": None, "source": "default"},
    }


async def test_the_context_links_the_config_tab_when_the_server_knows_its_url(
    tmp_path, monkeypatch
):
    server = built(
        tmp_path, public_base_url="https://flows.example.com/", route_prefix="/sf"
    )
    calling_as(monkeypatch, NAMED)
    assert (await current(server))["config_url"] == (
        f"https://flows.example.com/sf/#/workspaces/{NAMED}/config"
    )


async def test_the_config_is_a_part_of_the_context(tmp_path, monkeypatch):
    server = built(tmp_path, public_base_url="https://flows.example.com")
    calling_as(monkeypatch, NAMED)
    part = await current(server, "workspace://current/config")
    assert part == {
        "workspace": NAMED,
        "config": {
            "flows.global": {"value": None, "source": "default"},
            "secrets.entries": {"value": None, "source": "default"},
            "sites.allow": {"value": None, "source": "default"},
            "sites.block": {"value": None, "source": "default"},
        },
    }
    link = await current(server, "workspace://current/config_url")
    assert link["config_url"].endswith(f"/#/workspaces/{NAMED}/config")


async def test_a_refused_config_refuses_the_parts_too(broken):
    with pytest.raises(MCPError, match=REFUSED):
        await current(broken, "workspace://current/config")


async def test_without_a_public_url_there_is_no_link(tmp_path, monkeypatch):
    server = built(tmp_path)
    calling_as(monkeypatch, NAMED)
    assert "config_url" not in await current(server)


async def test_without_a_data_dir_there_is_no_config(server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    context = await current(server)
    assert "config" not in context and "config_url" not in context


def test_the_rest_route_carries_it_too(tmp_path):
    server = built(tmp_path)
    put_file(tmp_path, "flows:\n  global: [shop]\n")
    body = (
        TestClient(server.mcp.server.http_app(), headers=AUTH)
        .get("/browser", params={"workspace": NAMED})
        .json()
    )
    assert body["config"]["flows.global"]["source"] == "workspace"


# ---- a refused file refuses every MCP call that names the workspace ---------------


@pytest.fixture
def broken(tmp_path, monkeypatch):
    server = built(tmp_path, public_base_url="https://flows.example.com")
    put_file(tmp_path, BROKEN)
    calling_as(monkeypatch, NAMED)
    return server


async def test_every_tool_is_refused_before_it_runs(broken):
    async with Client(broken.mcp.server) as client:
        tools = await client.list_tools()
        assert tools, "listing is not a call: a client still sees the tools"
        for tool in tools:
            with pytest.raises(ToolError) as refused:
                await client.call_tool(tool.name, {})
            said = str(refused.value)
            assert REFUSED in said, tool.name
            assert "`colour`" in said
            assert said.endswith(
                f"An admin fixes it in the admin UI: "
                f"https://flows.example.com/#/workspaces/{NAMED}/config"
            ), tool.name
    assert record_of(broken.workspaces.store, NAMED) is None, "nothing ran"


async def test_every_resource_is_refused_the_context_included(broken):
    async with Client(broken.mcp.server) as client:
        uris = [str(r.uri) for r in await client.list_resources()]
        uris += ["workspace://current", "flow://flows/login", "workspace://files/a.txt"]
        for uri in uris:
            if uri.startswith("skill://"):
                continue
            with pytest.raises(MCPError) as refused:
                await client.read_resource(uri)
            assert REFUSED in str(refused.value), uri
        # A folder's rows, listed or completed, are what it holds too (#280).
        folders = [
            str(r.uri)
            for r in await client.list_resources()
            if r.mime_type == "inode/directory"
        ]
        assert "workspace://files" in folders
        for folder in folders:
            if folder.startswith("skill://"):
                continue
            with pytest.raises(MCPError) as refused:
                await request(client, "resources/directory/read", uri=folder)
            assert REFUSED in str(refused.value), folder
        templates = [
            t.uri_template
            for t in await client.list_resource_templates()
            if not t.uri_template.startswith("skill://")
        ]
        assert "workspace://files/{name}" in templates
        for template in templates:
            with pytest.raises(MCPError) as refused:
                await client.complete(
                    ResourceTemplateReference(type="ref/resource", uri=template),
                    {"name": "name", "value": ""},
                )
            assert REFUSED in str(refused.value), template


async def test_a_refused_workspace_is_refused_once_through_read_resource(broken):
    """The call is refused before kubed-mcp's tool reads through the middleware, so
    the sentence is said once, not again by the read inside it (Review Focus 2)."""
    async with Client(broken.mcp.server) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("read_resource", {"uri": "workspace://current"})
    assert str(refused.value).count(REFUSED) == 1
    assert record_of(broken.workspaces.store, NAMED) is None, "nothing ran"


async def test_the_skill_is_read_while_refused(broken):
    """Static, shipped in the image, and how the agent learns what to do now."""
    async with Client(broken.mcp.server) as client:
        uris = [str(r.uri) for r in await client.list_resources()]
        skills = [uri for uri in uris if uri.startswith("skill://")]
        assert "skill://selenium-flow/driving-a-browser/SKILL.md" in skills
        for uri in skills:
            assert (await client.read_resource(uri))[0], uri
        folder = "skill://selenium-flow/driving-a-browser"
        listed = await request(client, "resources/directory/read", uri=folder)
        assert listed["resources"], folder


async def test_a_prompt_is_refused_too(broken):
    async with Client(broken.mcp.server) as client:
        prompts = await client.list_prompts()
        for prompt in prompts:
            with pytest.raises(MCPError, match=REFUSED):
                await client.get_prompt(prompt.name, {"flow": "login"})


async def test_another_workspace_is_not_refused(broken, monkeypatch):
    calling_as(monkeypatch, OTHER)
    assert (await current(broken))["workspace"] == OTHER


async def test_a_caller_that_names_no_workspace_reads_the_shared_library(
    broken, monkeypatch
):
    calling_as(monkeypatch, None)
    async with Client(broken.mcp.server) as client:
        listed = json.loads(
            (await client.read_resource("flow://flows/_index.json"))[0].text
        )
    assert isinstance(listed, list)


async def test_fixed_on_disk_it_applies_from_the_next_call(broken, tmp_path):
    with pytest.raises(MCPError):
        await current(broken)
    put_file(tmp_path, "flows:\n  global: [shop]\n")
    assert (await current(broken))["config"]["flows.global"]["value"] == ["shop"]


async def test_a_stdio_caller_is_refused_by_its_own_file(tmp_path, monkeypatch):
    from kubed.selenium_flow.mcp import clients

    server = built(tmp_path)
    put_file(tmp_path, BROKEN, name="stdio")
    monkeypatch.setattr(clients, "request_values", lambda: None)
    with pytest.raises(MCPError, match=REFUSED):
        await current(server)


# ---- and every Token-door request that names it ------------------------------------


def _token_door_routes(server):
    """Every route behind the Token door: not the admin's, not a signed or open
    one. The path parameters are filled with a plain name."""
    skipped = ("/admin", "/files/", "/kept/", "/screenshots/", "/recordings/")
    open_paths = {
        "/health",
        "/started",
        "/ready",
        "/info",
        "/openapi.yaml",
        "/openapi.json",
        "/",
        "/live.js",
        "/admin",
    }
    for route in server.mcp.server._additional_http_routes:
        path = route.path
        if path in open_paths or path.startswith(skipped) or path == "/mcp":
            continue
        for method in sorted(route.methods - {"HEAD"}):
            filled = path
            for param in route.param_convertors:
                filled = filled.replace(f"{{{param}}}", "x.txt")
                filled = filled.replace(f"{{{param}:path}}", "x.txt")
            yield method, filled


def test_every_token_door_route_refuses_the_workspace(broken):
    client = TestClient(broken.mcp.server.http_app(), headers=AUTH)
    routes = list(_token_door_routes(broken))
    assert ("GET", "/browser") in routes and ("GET", "/secrets") in routes
    for method, path in routes:
        response = client.request(method, path, params={"workspace": NAMED}, json={})
        assert response.status_code == 409, (method, path, response.text)
        assert REFUSED in response.json()["error"], (method, path)
    assert record_of(broken.workspaces.store, NAMED) is None, "nothing ran"


def test_the_token_door_still_answers_first(broken):
    client = TestClient(broken.mcp.server.http_app())
    assert client.get("/browser", params={"workspace": NAMED}).status_code == 401


def test_a_token_door_request_for_another_workspace_is_not_refused(broken):
    client = TestClient(broken.mcp.server.http_app(), headers=AUTH)
    assert client.get("/browser", params={"workspace": OTHER}).status_code == 200
    assert client.get("/flows").status_code == 200


ENV = {"GRID_URL": "http://grid.invalid:4444"}


def test_a_config_error_is_kubed_mcps_and_still_a_value_error():
    import kubed.mcp

    assert issubclass(ConfigError, kubed.mcp.ConfigError) and issubclass(
        ConfigError, ValueError
    )


def test_refusal_runs_the_retired_variables_first_then_the_config():
    settings = configured(
        grid={"url": "http://grid.invalid:4444"}, oidc={"client_id": "x"}
    )
    assert refusal(settings, {"REDIS_URL": "x"}).endswith(
        "(env REDIS_URL): no item reads it any more; " + RETIRED_ENV["REDIS_URL"]
    )
    assert (
        refusal(settings, {})
        == "oidc.client_id and oidc.admin_roles are set together or not at all"
    )
    assert refusal(configured(grid={"url": "http://grid.invalid:4444"}), {}) is None


def test_check_and_the_build_refuse_alike(tmp_path, capsys, cli_logs, monkeypatch):
    monkeypatch.setattr(SeleniumMCP, "run", lambda self: pytest.fail("served"))
    path = tmp_path / "c.yaml"
    path.write_text("transport: http\noidc:\n  client_id: x\n", encoding="utf-8")
    line = "selenium-flow: oidc.client_id and oidc.admin_roles are set together or not at all\n"
    assert main.cli(["check", "--config-file", str(path)]) == 2
    assert capsys.readouterr().err == line
    assert main.cli(["--config-file", str(path)]) == 2
    assert capsys.readouterr().err == line


@pytest.mark.parametrize(
    ("name", "replacement"),
    [
        ("REDIS_URL", "STORE_ENGINE=redis"),
        ("REDIS_PREFIX", "STORE_PREFIX"),
        ("WORKSPACE_STORE", "STORE_ENGINE"),
        ("LIVE_PASSWORD_FILE", "LIVE_PASSWORD=file://<path>"),
    ],
)
def test_a_retired_variable_stops_the_boot_naming_its_replacement(name, replacement):
    with pytest.raises(ConfigError) as caught:
        SeleniumMCP(
            argv=[], environ={**ENV, name: "redis://user:hunter2@r.example.com:6379"}
        )
    text = str(caught.value)
    assert text.startswith("the config did not load:\n")
    assert f"  the environment (env {name}): no item reads it any more; " in text
    assert replacement in text and "hunter2" not in text


def test_every_retired_variable_set_is_named_at_once():
    with pytest.raises(ConfigError) as caught:
        SeleniumMCP(
            argv=[], environ={**ENV, "REDIS_URL": "x", "WORKSPACE_STORE": "redis"}
        )
    assert "(env REDIS_URL)" in str(caught.value) and "(env WORKSPACE_STORE)" in str(
        caught.value
    )


def test_blank_store_variables_read_as_unset(caplog):
    server = SeleniumMCP(
        argv=[],
        environ={
            **ENV,
            "REDIS_URL": "",
            "WORKSPACE_STORE": " ",
            "STORE_ENGINE": "",
            "REDIS_HOST": "",
        },
    )
    assert server.store.kind == "memory"
    assert "store.engine is memory" not in caplog.text


def test_a_config_given_in_code_reads_no_environment(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://r.example.com")
    SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}})


def test_a_redis_host_with_the_memory_engine_is_warned_of(caplog):
    SeleniumMCP(argv=[], environ={**ENV, "REDIS_HOST": "r.example.com"})
    assert "redis.host is set but store.engine is memory" in caplog.text


@pytest.mark.parametrize(
    ("name", "replacement"),
    [
        ("OPENAPI_ENABLED", "server.openapi (OPENAPI)"),
        ("HEALTH_READY_TIMEOUT", "HealthComponent(ready_timeout=...)"),
        ("HEALTH_READY_TTL", "HealthComponent(ready_ttl=...)"),
    ],
)
def test_kubed_mcps_retired_variables_stop_the_boot_too(name, replacement):
    with pytest.raises(ConfigError) as caught:
        SeleniumMCP(argv=[], environ={**ENV, name: "true"})
    assert f"(env {name}): no item reads it any more; " in str(caught.value)
    assert replacement in str(caught.value)


@pytest.mark.parametrize(("openapi", "status"), [(None, 404), ("true", 200)])
def test_kubed_mcps_openapi_document_is_off_unless_openapi_is_set(openapi, status):
    # Under a mount, so the root's /openapi.json can only be kubed-mcp's.
    environ = {
        **ENV,
        "ROUTE_PREFIX": "/flow",
        **({"OPENAPI": openapi} if openapi else {}),
    }
    server = SeleniumMCP(argv=[], environ=environ)
    assert server.mcp.config.server.openapi is bool(openapi)
    with TestClient(server.mcp.server.http_app()) as client:
        assert client.get("/openapi.json").status_code == status
        assert client.get("/flow/openapi.json").status_code == 200


OPENAPI_AT_ROOT = (
    "server.openapi is on with no server.route_prefix: kubed-mcp's /openapi.yaml and "
    "/openapi.json would take this server's own at the root; set ROUTE_PREFIX, or OPENAPI=false"
)


@pytest.mark.parametrize("prefix", [None, "/", "", "//", " / "])
def test_kubed_mcps_openapi_at_the_root_is_refused_when_the_config_loads(prefix):
    environ = {
        **ENV,
        "OPENAPI": "true",
        **({} if prefix is None else {"ROUTE_PREFIX": prefix}),
    }
    with pytest.raises(ConfigError) as caught:
        SeleniumMCP(argv=[], environ=environ)
    assert str(caught.value) == OPENAPI_AT_ROOT


def test_a_config_given_in_code_with_openapi_at_the_root_is_refused():
    with pytest.raises(ConfigError, match="set ROUTE_PREFIX, or OPENAPI=false"):
        SeleniumMCP(
            {"grid": {"url": "http://grid.invalid:4444"}, "server": {"openapi": True}}
        )


def test_openapi_off_at_the_root_still_boots():
    server = SeleniumMCP(
        argv=[], environ={**ENV, "OPENAPI": "false", "ROUTE_PREFIX": "/"}
    )
    assert server.prefix == ""
