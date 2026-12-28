"""Every URL a caller names is judged against its workspace's sites lists, on
every surface, before the browser is touched (WS-102).

A real server over a scripted browser, with a `workspace.yaml` on disk: a
surface or a flow step that skips the check would reach the browser.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

from kubed.selenium_flow.names import CONFIG_FILE
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import calling_as, log_lines
from .fakes import ScriptedDriver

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


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server whose workspace allows only example.com, with one browser for
    every open, which records what it is asked."""
    folder = tmp_path / "workspaces" / WS
    folder.mkdir(parents=True)
    (folder / CONFIG_FILE).write_text("sites:\n  allow: [example.com]\n")
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}}
    )
    driver = ScriptedDriver()
    opened = []
    monkeypatch.setattr(
        server.actions.grid, "open", lambda *a, **k: opened.append(1) or driver
    )
    monkeypatch.setattr(server.actions.grid, "reconnect", lambda _id: driver)
    monkeypatch.setattr(server.actions.grid, "quit", lambda _id: None)
    calling_as(monkeypatch, WS)
    server.driver, server.opened = driver, opened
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


async def test_no_tool_or_token_route_changes_the_lists(server, tmp_path):
    config = tmp_path / "workspaces" / WS / CONFIG_FILE
    before = config.read_bytes()
    steps = [{"tool": "navigate", "args": {"url": "https://example.com/"}}]
    body = {"sites": ["other.example"], "steps": steps}
    http = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})
    async with Client(server.mcp.server) as client:
        takes = {
            tool.name: set(tool.inputSchema.get("properties", {}))
            for tool in await client.list_tools()
        }
        assert not [
            n for n, args in takes.items() if args & {"allow", "block", "config"}
        ]
        assert [n for n, args in takes.items() if "sites" in args] == ["save_flow"]

        # The doors that write a YAML file the caller names.
        for name in ("workspace", CONFIG_FILE, "../workspace"):
            for tool, args in (
                ("save_flow", {"name": name, **body}),
                ("delete_flow", {"name": name}),
            ):
                await client.call_tool(tool, args, raise_on_error=False)
            path = f"/flows/{quote(name, safe='')}"
            http.put(path, json=body)
            http.delete(path)

        assert config.read_bytes() == before
        await client.call_tool("open_session", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("navigate", {"url": BLOCKED})
    assert str(refused.value) == f"Error calling tool 'navigate': {REFUSED}"
