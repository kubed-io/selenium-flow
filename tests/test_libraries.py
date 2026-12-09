"""The four schemes are kubed-mcp resource libraries (#280).

What a gateway sees: behind a prefix (`sf+`) every address of a library reads,
and every address the server writes carries the prefix. A prefix only arrives
over HTTP, so these go through `over_http`.
"""

from __future__ import annotations

import json

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceTemplateReference

from kubed.selenium_flow.flows import api as flowapi
from kubed.selenium_flow.mcp.libraries import flow_entry

from .conftest import NAMED, calling_as, over_http

pytestmark = pytest.mark.unit

PREFIX = {"Sf-Resource-Prefix": "sf+"}
PROBE = {
    "name": "probe",
    "description": "Probe it.",
    "steps": [{"tool": "navigate", "args": {"url": "https://example.com/${email}"}}],
    "parameters": {"type": "object", "properties": {"email": {"type": "string"}}},
}


@pytest.fixture
def prefixed(data_server):
    """A client behind a gateway that prefixes `sf+`, naming its workspace."""
    return over_http(data_server, PREFIX, {"workspace": NAMED})


@pytest.fixture
def plain(data_server):
    return over_http(data_server, None, {"workspace": NAMED})


async def text_of(client, uri: str) -> str:
    return (await client.read_resource(uri))[0].text


# ---- flow:// -----------------------------------------------------------------


async def test_a_flow_reads_behind_the_prefix(prefixed):
    async with prefixed as c:
        await c.call_tool("save_flow", PROBE)
        behind = json.loads(await text_of(c, "sf+flow://flows/probe"))
        bare = json.loads(await text_of(c, "flow://flows/probe"))
    assert behind == bare
    assert behind["name"] == "probe" and behind["steps"] == PROBE["steps"]


async def test_the_flows_index_names_each_flow_prefixed(prefixed, plain):
    async with prefixed as c:
        await c.call_tool("save_flow", PROBE)
        behind = (await text_of(c, "sf+flow://flows/_index.md")).splitlines()
    async with plain as c:
        bare = (await text_of(c, "flow://flows/_index.md")).splitlines()
    assert "sf+flow://flows/probe: Probe it. Parameters: email." in behind
    assert any(line.startswith("sf+flow://flows/{name}: ") for line in behind)
    assert "flow://flows/probe: Probe it. Parameters: email." in bare
    assert any(line.startswith("flow://flows/{name}: ") for line in bare)
    assert not any("sf+" in line for line in bare)


async def test_a_flow_row_carries_its_detail_in_meta(data_server, prefixed):
    data_server.flows.save("global", "shared-one", {"steps": [], "description": "One for all."})
    async with prefixed as c:
        await c.call_tool("save_flow", PROBE)
        index = json.loads(await text_of(c, "sf+flow://flows/_index.json"))
    rows = {row["name"]: row for row in index}
    assert rows["probe"]["uri"] == "sf+flow://flows/probe"
    assert rows["probe"]["_meta"] == {
        "io.kubed.selenium-flow/parameters": ["email"],
        "io.kubed.selenium-flow/shared": False,
    }
    assert rows["shared-one"]["_meta"]["io.kubed.selenium-flow/shared"] is True
    assert rows["shared-one"]["description"] == "One for all. Shared."


def test_a_flow_row_carries_parameters_and_shared_in_meta():
    row = flow_entry({
        "name": "probe",
        "description": "Probe it.",
        "parameters": PROBE["parameters"],
        "shared": True,
    })
    assert row.meta == {
        "io.kubed.selenium-flow/parameters": ["email"],
        "io.kubed.selenium-flow/shared": True,
    }
    assert row.description == "Probe it. Parameters: email. Shared."


async def test_the_bare_flows_folder_names_its_index(plain):
    async with plain as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("flow://flows")
    assert "flow://flows/_index.md" in missed.value.error.message


async def test_a_missing_flow_is_a_miss_with_the_reason(plain):
    async with plain as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("flow://flows/nope")
    message = missed.value.error.message
    assert message.startswith("Resource not found: 'flow://flows/nope': ")
    assert "no flow called 'nope' in desktop or the shared library" in message


async def test_with_flows_off_the_folder_says_why(server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    async with Client(server.mcp.server) as c:
        with pytest.raises(MCPError, match="DATA_DIR"):
            await c.read_resource("flow://flows/_index.md")
        with pytest.raises(MCPError, match="DATA_DIR"):
            await c.read_resource("flow://flows/probe")


async def test_the_schema_reads_behind_the_prefix(prefixed):
    async with prefixed as c:
        schema = json.loads(await text_of(c, "sf+flow://schema"))
    assert "navigate" in schema["x-step-params"]


async def test_flow_names_complete_behind_the_prefix(prefixed):
    async with prefixed as c:
        await c.call_tool("save_flow", PROBE)
        offered = await c.complete(
            ResourceTemplateReference(type="ref/resource", uri="sf+flow://flows/{name}"),
            {"name": "name", "value": "pr"},
        )
    assert offered.values == ["probe"]


async def test_show_draws_the_flows_folder(data_server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    data_server.flows.save(NAMED, "probe", PROBE)
    async with Client(data_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "flow://flows"})
    assert result.structured_content == {
        "component": "flows",
        "uri": "flow://flows",
        "data": flowapi.catalogue(data_server.flows, NAMED),
    }
    assert [block.text for block in result.content] == [
        "Showing flow://flows to the person: 1 flow."
    ]


# ---- secret:// ---------------------------------------------------------------


@pytest.fixture
def secret_server(tmp_path):
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import TOKEN
    from .fakes import untabbed

    demo = tmp_path / "secrets" / "demo"
    demo.mkdir(parents=True)
    (demo / "username").write_text("user-7f3a")
    (demo / "_allowed_urls").write_text("https://app.example.com\n")
    return untabbed(SeleniumMCP({
        "grid": {"url": "http://grid.invalid:4444"},
        "auth": {"token": TOKEN},
        "secrets": {"dirs": str(tmp_path / "secrets")},
    }))


async def test_a_secret_listing_reads_behind_the_prefix(secret_server):
    async with over_http(secret_server, PREFIX, {"workspace": NAMED}) as c:
        behind = json.loads(await text_of(c, "sf+secret://secrets"))
        bare = json.loads(await text_of(c, "secret://secrets"))
    assert behind == bare
    assert [entry["name"] for entry in behind["secrets"]] == ["demo"]
    assert "user-7f3a" not in json.dumps(behind)


async def test_with_secrets_off_the_listing_says_why(server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    async with Client(server.mcp.server) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("secret://secrets")
    message = missed.value.error.message
    assert message.startswith("Resource not found: 'secret://secrets': ")
    assert "secrets.dirs" in message


@pytest.mark.parametrize("uri", ["flow://flows?x=1", "flow://flows/probe?x=1", "secret://secrets?x=1"])
async def test_a_library_address_with_a_query_is_kubed_mcps_miss(plain, uri):
    """Decided 19: once a scheme is a library, its query miss is kubed-mcp's."""
    async with plain as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
    assert missed.value.error.message == (
        f"Resource not found: {uri!r}: a library address takes no query"
    )
