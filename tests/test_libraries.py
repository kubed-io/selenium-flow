"""The four schemes are kubed-mcp resource libraries (#280).

What a gateway sees: behind a prefix (`sf+`) every address of a library reads,
and every address the server writes carries the prefix. A prefix only arrives
over HTTP, so these go through `over_http`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from urllib.parse import quote

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceTemplateReference
from mcp_types import INVALID_PARAMS

from kubed.selenium_flow.flows import api as flowapi
from kubed.selenium_flow.mcp.libraries import flow_entry
from kubed.selenium_flow.workspace.sites import SitesRule

from .conftest import NAMED, calling_as, over_http
from .fakes import request
from .test_session_pointers import wired  # noqa: F401 - a fixture, used below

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
    data_server.flows.save(
        "global", "shared-one", {"steps": [], "description": "One for all."}
    )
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
    row = flow_entry(
        {
            "name": "probe",
            "description": "Probe it.",
            "parameters": PROBE["parameters"],
            "shared": True,
        }
    )
    assert row.meta == {
        "io.kubed.selenium-flow/parameters": ["email"],
        "io.kubed.selenium-flow/shared": True,
    }
    assert row.description == "Probe it. Parameters: email. Shared."


async def test_a_prefixed_folder_reads_with_the_prefix(prefixed):
    async with prefixed as c:
        await c.call_tool("save_flow", PROBE)
        folder = await text_of(c, "sf+flow://flows")
        index = await text_of(c, "sf+flow://flows/_index.md")
    assert folder == index
    assert "sf+flow://flows/probe: " in folder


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
            ResourceTemplateReference(
                type="ref/resource", uri="sf+flow://flows/{name}"
            ),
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
        "data": flowapi.catalogue(data_server.flows, NAMED, SitesRule.EVERYWHERE),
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
    return untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path / "secrets")},
            }
        )
    )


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


@pytest.mark.parametrize(
    "uri",
    [
        "flow://flows?x=1",
        "flow://flows/probe?x=1",
        "secret://secrets?x=1",
        "workspace://console?level=error",
        "workspace://files/_index.md?x=1",
        "session://tester/console?level=error",
        "session://downloads/_index.md?x=1",
    ],
)
async def test_a_library_address_with_a_query_is_kubed_mcps_miss(plain, uri):
    """Decided 19: once a scheme is a library, its query miss is kubed-mcp's."""
    async with plain as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
    assert missed.value.error.message == (
        f"Resource not found: {uri!r}: a library address takes no query"
    )


# A caller's mistake on flow:// and secret:// is the miss with the sentence
# that fixes it, as on main (ERR-18), never an internal error (#280).
@pytest.mark.parametrize(
    ("params", "uri", "said"),
    [
        (None, "secret://secrets", "name your workspace: add ?workspace=<name>"),
        ({"workspace": "Bad Name!"}, "secret://secrets", "workspace name"),
        ({"workspace": "Bad Name!"}, "flow://flows/_index.md", "workspace name"),
        ({"workspace": "Bad Name!"}, "flow://flows/x", "workspace name"),
    ],
    ids=["unnamed-secrets", "bad-secrets", "bad-flows", "bad-flow"],
)
async def test_a_callers_mistake_is_a_miss_with_the_fix(
    secret_and_data_server, caplog, params, uri, said
):
    caplog.set_level(logging.DEBUG)
    async with over_http(secret_and_data_server, None, params) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
    assert missed.value.error.code == -32602
    message = missed.value.error.message
    assert message.startswith(f"Resource not found: {uri!r}: "), message
    assert said in message
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


# ---- workspace:// ------------------------------------------------------------

LINK = re.compile(r"Link: \S+|\"(url|link|io\.kubed\.selenium-flow/link)\": \"[^\"]*\"")


def unlinked(text: str) -> str:
    """``text`` without its signed links, which carry the second they were
    signed in, and without the prefix, on a library address or a skill's
    (`skill://sf/…`): what a plain read says."""
    return LINK.sub("", text).replace("sf+", "").replace("skill://sf/", "skill://")


@pytest.fixture
def workspace(data_server):
    """The named workspace as the token reads it over HTTP: its own session
    captured, having seen a failure, with a saved site; and a kept file."""
    from kubed.selenium_flow.principal import ADMIN_SUBJECT
    from kubed.selenium_flow.workspace import sessions

    from .capture_events import done, log, nav_started, req, settled
    from .fakes import TOKEN_SESSION, seated
    from .test_capture_resources import SilentGrid

    data_server.workspaces.actions.grid = SilentGrid()
    key = sessions.key_of(NAMED, TOKEN_SESSION)
    seated(
        data_server.workspaces.store,
        NAMED,
        TOKEN_SESSION,
        holder=ADMIN_SUBJECT,
        session_id="s1",
        settings={"capture": True},
        site_data={
            "origins": {
                "https://a.test": {
                    "cookies": [],
                    "local": {"k": "v"},
                    "session": {},
                }
            }
        },
    )
    capture = data_server.capture
    capture.attached(key, "s1", "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://a.test/"),
        log("boom", level="error"),
        req("r1", "https://a.test/api", initiator="fetch"),
        done("r1", 500),
    ):
        capture.ingest(key, "s1", method, params)
    asyncio.run(settled(capture, "s1"))
    data_server.flows.write_file(NAMED, "a.txt", b"abc")
    return data_server


@pytest.mark.parametrize(
    "path",
    [
        "current",
        "current/url",
        "site-data",
        "console/error",
        "network/failed",
        "files/_index.md",
    ],
)
async def test_the_workspace_reads_behind_the_prefix(workspace, path):
    async with over_http(workspace, PREFIX, {"workspace": NAMED}) as c:
        behind = await text_of(c, f"sf+workspace://{path}")
    async with over_http(workspace, None, {"workspace": NAMED}) as c:
        bare = await text_of(c, f"workspace://{path}")
    assert unlinked(behind) == unlinked(bare)


async def test_the_files_index_links_each_file(workspace):
    async with over_http(workspace, PREFIX, {"workspace": NAMED}) as c:
        lines = (await text_of(c, "sf+workspace://files/_index.md")).splitlines()
    (kept,) = [n for n, line in enumerate(lines) if "files/a.txt" in line]
    # No public base URL here, so the link is the server's own path.
    assert lines[kept].startswith(
        "sf+workspace://files/a.txt: text/plain, 3 bytes. Link: /kept/desktop/a.txt?"
    )
    folders = [
        n
        for n, line in enumerate(lines)
        if line.startswith(
            (
                "sf+workspace://files/screenshots:",
                "sf+workspace://files/recordings:",
            )
        )
    ]
    assert len(folders) == 2 and min(folders) > kept


async def test_a_screenshot_reads_as_an_image(workspace):
    workspace.flows.create_file(NAMED, "s.png", b"\x89PNG", "screenshots")
    async with over_http(workspace, None, {"workspace": NAMED}) as c:
        (content,) = await c.read_resource("workspace://files/screenshots/s.png")
    assert content.mime_type == "image/png"
    assert base64.b64decode(content.blob) == b"\x89PNG"


async def test_a_quoted_file_name_reads_and_completes(workspace):
    workspace.flows.write_file(NAMED, "a b.txt", b"spaced")
    async with over_http(workspace, None, {"workspace": NAMED}) as c:
        (content,) = await c.read_resource("workspace://files/a%20b.txt")
        offered = await c.complete(
            ResourceTemplateReference(
                type="ref/resource", uri="workspace://files/{name}"
            ),
            {"name": "name", "value": "a"},
        )
        # A client expands the template as RFC 6570 says, quoting the value.
        (again,) = await c.read_resource(
            "workspace://files/" + quote(offered.values[0], safe="")
        )
    assert content.mime_type == "text/plain"
    assert base64.b64decode(content.blob) == b"spaced"
    assert "a b.txt" in offered.values
    assert again.blob == content.blob


async def test_the_workspace_text_carries_the_prefix(workspace):
    async with over_http(workspace, PREFIX, {"workspace": NAMED}) as c:
        rows = json.loads(await text_of(c, "sf+workspace://files/_index.json"))
        sites = json.loads(await text_of(c, "sf+workspace://site-data"))
    assert rows and all(row["uri"].startswith("sf+workspace://files/") for row in rows)
    assert sites["uri"] == "sf+workspace://site-data"
    assert [site["uri"] for site in sites["sites"]] == [
        "sf+workspace://site-data/a.test"
    ]


async def test_a_file_row_carries_its_detail_in_meta(workspace):
    async with over_http(workspace, None, {"workspace": NAMED}) as c:
        rows = json.loads(await text_of(c, "workspace://files/_index.json"))
    (row,) = [row for row in rows if row["name"] == "a.txt"]
    assert row["_meta"]["io.kubed.selenium-flow/content_type"] == "text/plain"
    assert row["_meta"]["io.kubed.selenium-flow/size"] == 3
    assert row["_meta"]["io.kubed.selenium-flow/link"].startswith(
        "/kept/desktop/a.txt?"
    )


async def test_with_files_off_the_folder_says_why(server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    async with Client(server.mcp.server) as c:
        with pytest.raises(MCPError, match="DATA_DIR"):
            await c.read_resource("workspace://files/_index.md")
        with pytest.raises(MCPError, match="DATA_DIR"):
            await c.read_resource("workspace://files/a.txt")


async def test_a_bad_level_is_a_miss_naming_the_values(workspace):
    async with over_http(workspace, None, {"workspace": NAMED}) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("workspace://console/loud")
    message = missed.value.error.message
    assert message.startswith("Resource not found: 'workspace://console/loud': ")
    assert "all, error, warn" in message


@pytest.mark.parametrize(
    ("uri", "component"),
    [
        ("workspace://files", "files"),
        ("workspace://files/screenshots", "folder"),
        ("workspace://files/recordings", "folder"),
    ],
)
async def test_show_draws_the_files_folders(workspace, monkeypatch, uri, component):
    calling_as(monkeypatch, NAMED)
    async with Client(workspace.mcp.server) as c:
        result = await c.call_tool("show", {"uri": uri})
    drawn = result.structured_content
    assert (drawn["component"], drawn["uri"]) == (component, uri)
    assert "files" in drawn["data"]


async def test_show_draws_a_kept_file_from_its_folder(workspace, monkeypatch):
    calling_as(monkeypatch, NAMED)
    async with Client(workspace.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "workspace://files/a.txt"})
    drawn = result.structured_content
    assert drawn["component"] == "file"
    assert drawn["data"]["name"] == "a.txt" and drawn["data"]["size"] == 3


# ---- session:// --------------------------------------------------------------


@pytest.fixture
def sessioned(data_server, monkeypatch):
    """The named workspace's own session and `tester`, each with a download
    named for its browser; `tester` capturing, having seen a failure, with a
    saved site. Calls name the workspace and no session: in memory the
    default is theirs, and over HTTP the token's own, on the same browser."""
    from kubed.selenium_flow.principal import ADMIN_SUBJECT
    from kubed.selenium_flow.workspace import sessions

    from .capture_events import done, log, nav_started, req, settled
    from .fakes import TOKEN_SESSION, seated
    from .test_session_pointers import JAR, AliveGrid

    data_server.workspaces.actions.grid = AliveGrid()
    store = data_server.workspaces.store
    seated(store, NAMED, session_id="g-default", settings={"capture": True})
    seated(
        store,
        NAMED,
        TOKEN_SESSION,
        holder=ADMIN_SUBJECT,
        session_id="g-default",
        settings={"capture": True},
    )
    seated(store, NAMED, "tester", session_id="g-tester", settings={"capture": True})
    tester = sessions.key_of(NAMED, "tester")
    store.update(tester, lambda r: r.with_site_data(JAR))
    capture = data_server.capture
    capture.attached(tester, "g-tester", "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://b.example.test/"),
        log("boom", level="error"),
        req("r1", "https://b.example.test/api", initiator="fetch"),
        done("r1", 500),
    ):
        capture.ingest(tester, "g-tester", method, params)
    asyncio.run(settled(capture, "g-tester"))
    calling_as(monkeypatch, NAMED)
    return data_server


@pytest.mark.parametrize(
    "path",
    [
        "tester",
        "tester/console/error",
        "tester/network/failed",
        "tester/site-data",
        "tester/downloads/_index.md",
        "downloads/_index.md",
    ],
)
async def test_a_session_reads_behind_the_prefix(sessioned, path):
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        behind = await text_of(c, f"sf+session://{path}")
    async with over_http(sessioned, None, {"workspace": NAMED}) as c:
        bare = await text_of(c, f"session://{path}")
    assert unlinked(behind) == unlinked(bare)
    if not path.startswith(("tester/console", "tester/network")):
        assert "sf+session://" in behind


async def test_a_sessions_downloads_index_names_each_file_prefixed(sessioned):
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        named = (
            await text_of(c, "sf+session://tester/downloads/_index.md")
        ).splitlines()
        own = json.loads(await text_of(c, "sf+session://downloads/_index.json"))
    assert any(
        line.startswith(
            "sf+session://tester/downloads/g-tester.pdf: application/pdf, 3 bytes. Link: "
        )
        for line in named
    )
    (row,) = [row for row in own if row["name"] == "g-default.pdf"]
    assert row["uri"] == "sf+session://downloads/g-default.pdf"
    assert row["_meta"]["io.kubed.selenium-flow/size"] == 3


async def test_a_named_download_reads_its_own_type(sessioned):
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        (named,) = await c.read_resource("sf+session://tester/downloads/g-tester.pdf")
        (own,) = await c.read_resource("sf+session://downloads/g-default.pdf")
    assert named.mime_type == own.mime_type == "application/pdf"
    assert base64.b64decode(named.blob) == b"PDF of g-tester"
    assert base64.b64decode(own.blob) == b"PDF of g-default"


async def test_a_named_download_completes_in_its_session(sessioned):
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        named = await c.complete(
            ResourceTemplateReference(
                type="ref/resource", uri="sf+session://{name}/downloads/{file}"
            ),
            {"name": "file", "value": "g"},
            {"name": "tester"},
        )
        own = await c.complete(
            ResourceTemplateReference(
                type="ref/resource", uri="session://downloads/{name}"
            ),
            {"name": "name", "value": ""},
        )
        (again,) = await c.read_resource(
            "session://tester/downloads/" + quote(named.values[0], safe="")
        )
    assert named.values == ["g-tester.pdf"]
    assert own.values == ["g-default.pdf"]
    assert base64.b64decode(again.blob) == b"PDF of g-tester"


@pytest.mark.parametrize(
    "uri",
    [
        "sf+session://ghost",
        "sf+session://ghost/console",
        "sf+session://ghost/site-data",
        "sf+session://ghost/downloads/_index.md",
        "session://ghost/downloads/a.pdf",
    ],
)
async def test_a_session_with_no_browser_is_not_found(sessioned, uri):
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
    message = missed.value.error.message
    assert message.startswith("Resource not found: ")
    assert "no such session in workspace 'desktop'" in message
    from kubed.selenium_flow.workspace import sessions

    # Reading makes no record (WS-73).
    assert sessioned.workspaces.store.get(sessions.key_of(NAMED, "ghost")) is None


async def test_a_sessions_miss_never_names_a_session(sessioned, monkeypatch):
    """WS-82: an error text is logged, so a miss's reason masks a session's
    name, as a refusal over HTTP does; the address asked for is the caller's."""

    def refused(*args, **kwargs):
        raise ValueError("nothing at session://tester/console yet")

    monkeypatch.setattr(sessioned.workspaces, "captured", refused)
    async with Client(sessioned.mcp.server) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("session://tester/console")
    assert missed.value.error.message == (
        "Resource not found: 'session://tester/console': "
        "nothing at session://…/console yet"
    )


# ---- a library's folder reads as its index (SURF-51) ---------------------------


@pytest.mark.parametrize(
    ("folder", "holds"),
    [
        ("flow://flows", "flow://flows/probe: "),
        ("workspace://files", "workspace://files/a.txt: "),
        ("workspace://files/screenshots", "workspace://files/screenshots/s.png: "),
        ("workspace://files/recordings", "workspace://files/recordings/r.mp4: "),
        ("session://downloads", "session://downloads/g-default.pdf: "),
        ("session://tester/downloads", "session://tester/downloads/g-tester.pdf: "),
    ],
)
async def test_a_bare_library_folder_reads_as_its_index(everything, folder, holds):
    async with over_http(everything, None, {"workspace": NAMED}) as c:
        read = await text_of(c, folder)
        index = await text_of(c, f"{folder}/_index.md")
    # A link carries the second it was signed in; the rest is the same text.
    assert unlinked(read) == unlinked(index)
    assert holds in read


@pytest.mark.parametrize(
    "folder",
    [
        "flow://flows",
        "workspace://files",
        "session://downloads",
        "session://nope/downloads",
    ],
    ids=["flows-off", "files-off", "no-browser", "no-such-session"],
)
async def test_a_bare_folder_that_misses_says_what_its_index_says(
    server, monkeypatch, folder
):
    calling_as(monkeypatch, NAMED)
    said = {}
    async with Client(server.mcp.server) as c:
        for uri in (folder, f"{folder}/_index.md"):
            with pytest.raises(MCPError) as missed:
                await c.read_resource(uri)
            message = missed.value.error.message
            assert message.startswith(f"Resource not found: {uri!r}")
            said[uri] = message.removeprefix(f"Resource not found: {uri!r}")
    assert said[folder] == said[f"{folder}/_index.md"]
    assert said[folder]


async def test_downloads_with_no_browser_say_why_over_directory_read(
    server, monkeypatch
):
    calling_as(monkeypatch, NAMED)
    async with Client(server.mcp.server) as c:
        with pytest.raises(MCPError) as index:
            await c.read_resource("session://downloads/_index.md")
        with pytest.raises(MCPError) as listed:
            await request(c, "resources/directory/read", uri="session://downloads")
    reason = index.value.error.message.split("': ", 1)[1]
    assert listed.value.error.code == INVALID_PARAMS
    assert listed.value.error.message.startswith("Directory not found: ")
    assert reason in listed.value.error.message


GRID_FILES = "http://alice:hunter2@grid.example.com:4444/session/g-tester/se/files"


def _logged(caplog) -> list[str]:
    """Every record as a handler writes it, its traceback included."""
    formatter = logging.Formatter("%(levelname)s %(name)s %(message)s")
    return [formatter.format(record) for record in caplog.records]


def _grid_failing(sessioned, monkeypatch, failure):
    def read_file(session_id, name):
        raise failure

    monkeypatch.setattr(sessioned.workspaces.actions.grid, "read_file", read_file)


@pytest.mark.parametrize(
    "uri",
    ["session://downloads/g-default.pdf", "session://tester/downloads/g-tester.pdf"],
)
async def test_a_grid_outage_is_a_miss_worth_a_retry_logged_once(
    sessioned, monkeypatch, caplog, uri
):
    """ERR-13, ERR-18, ERR-19, ERR-32: a Grid that cannot serve a read now is
    the miss that says to try again, and one WARNING line naming no userinfo
    and no session; no record carries a traceback."""
    import requests

    response = requests.Response()
    response.status_code, response.reason, response.url = 502, "Bad Gateway", GRID_FILES
    _grid_failing(
        sessioned,
        monkeypatch,
        requests.HTTPError(
            f"502 Server Error: Bad Gateway for url: {GRID_FILES}", response=response
        ),
    )
    caplog.set_level(logging.DEBUG)
    async with Client(sessioned.mcp.server) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
    assert missed.value.error.code == -32602
    assert missed.value.error.message == (
        f"Resource not found: {uri!r}: 502 Server Error: Bad Gateway. "
        "The Grid could not answer just now: try again."
    )
    logged = _logged(caplog)
    assert not [line for line in logged if "hunter2" in line or "g-tester" in line]
    assert not [r for r in caplog.records if r.exc_info]
    warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    assert "tester" not in warned[0].getMessage()


async def test_a_fault_in_a_hook_is_an_internal_error_logged_without_userinfo(
    sessioned, monkeypatch, caplog
):
    """ERR-13, ERR-32: a fault of ours is -32603 with none of its text, its
    traceback logged once through `faults.formatted`; kubed-mcp's own line
    carries nothing of it."""
    _grid_failing(sessioned, monkeypatch, RuntimeError(f"broke at {GRID_FILES}"))
    caplog.set_level(logging.DEBUG)
    async with Client(sessioned.mcp.server) as c:
        with pytest.raises(MCPError) as failed:
            await c.read_resource("session://tester/downloads/g-tester.pdf")
    assert failed.value.error.code == -32603
    assert failed.value.error.message == "Internal server error"
    logged = _logged(caplog)
    assert not [line for line in logged if "hunter2" in line]
    ours = [line for line in logged if "broke at" in line]
    assert len(ours) == 1 and re.search(r"\bgrid\.example\.com\b", ours[0]), logged
    assert "session://tester" not in ours[0]


async def test_a_moved_root_read_as_a_session_names_its_new_address(sessioned):
    """WS-45: `session://current` was the caller's context; it names where that went."""
    async with Client(sessioned.mcp.server) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource("session://current")
    assert (
        "`session://current` is now `workspace://current`" in missed.value.error.message
    )


async def test_show_takes_a_download_called_downloads_as_a_file(sessioned, monkeypatch):
    """`downloads` names no session, so `session://downloads/downloads` is your
    own download of that name, to `show` as to a read."""
    monkeypatch.setattr(
        sessioned.workspaces.actions.grid,
        "files",
        lambda _sid: [{"name": "downloads", "size": 3, "creationTime": 1}],
    )
    async with Client(sessioned.mcp.server) as c:
        (read,) = await c.read_resource("session://downloads/downloads")
        shown = await c.call_tool(
            "show", {"uri": "session://downloads/downloads"}, raise_on_error=False
        )
    assert base64.b64decode(read.blob) == b"PDF of g-default"
    assert not shown.is_error, shown.content[0].text


@pytest.mark.parametrize(
    "uri", ["workspace://network/all", "session://tester/network/all"]
)
async def test_network_all_is_a_miss_naming_the_listing(sessioned, uri):
    """CAP-41: the network is narrowed by `failed` and `xhr`; the whole of it
    is `network`, and `all` narrows only with pages (`network/all/2`)."""
    async with Client(sessioned.mcp.server) as c:
        with pytest.raises(MCPError) as missed:
            await c.read_resource(uri)
        (paged,) = await c.read_resource(uri + "/2")
    assert "workspace://network lists them" in missed.value.error.message
    assert json.loads(paged.text)["capture"] is True


@pytest.mark.parametrize(
    ("uri", "component"),
    [("session://downloads", "folder"), ("session://tester/downloads", "folder")],
)
async def test_show_draws_the_downloads_folders(sessioned, uri, component):
    async with Client(sessioned.mcp.server) as c:
        result = await c.call_tool("show", {"uri": uri})
    drawn = result.structured_content
    assert (drawn["component"], drawn["uri"]) == (component, uri)
    (entry,) = drawn["data"]["files"]
    assert entry["uri"].startswith(uri + "/")


async def test_show_draws_a_named_downloads_folder_with_its_sessions_secrets(sessioned):
    """Review Focus 1, for `show`: a named session's downloads are drawn
    scrubbed as that session's, not the workspace's."""
    seen = []
    scrubbed = sessioned.workspaces.scrubbed

    def spy(name, call):
        seen.append(name)
        return scrubbed(name, call)

    sessioned.workspaces.scrubbed = spy
    async with Client(sessioned.mcp.server) as c:
        await c.call_tool("show", {"uri": "session://tester/downloads"})
    from kubed.selenium_flow.workspace import sessions

    assert seen == [sessions.key_of(NAMED, "tester")]


async def test_a_prefixed_session_read_is_scrubbed_with_that_sessions_secrets(
    wired,  # noqa: F811
    tmp_path,
):
    """Review Focus 1: a value `tester` typed, rotated out of the catalogue
    since, is still `tester`'s to hide. Read behind the prefix, its captured
    request is scrubbed with `tester`'s secrets, as the plain read is."""
    from .capture_events import done, req
    from .test_session_pointers import OLD, TESTER, TYPED

    async with Client(wired.mcp.server) as c:
        await c.call_tool("write", {**TYPED, "session": "tester"})
    (tmp_path / "secrets" / "demo" / "password").write_text("hunter3")
    wired.workspaces.scrubber._catalogue._cache = None
    for method, params in (
        req("r9", "https://b.example.test/api", headers=[("x-token", OLD)]),
        done("r9", 200),
    ):
        wired.capture.ingest(TESTER, "g-tester", method, params)
    async with over_http(wired, PREFIX, {"workspace": NAMED}) as c:
        listed = json.loads(await text_of(c, "sf+session://tester/network"))
        (rid,) = [r["id"] for r in listed["requests"] if r["url"].endswith("/api")]
        behind = await text_of(c, f"sf+session://tester/network/{rid}")
        bare = await text_of(c, f"session://tester/network/{rid}")
    # Capture masks a value its session typed with the secret's name.
    assert OLD not in behind and "[secret:demo/password]" in behind
    assert unlinked(behind) == unlinked(bare)
    assert json.loads(behind)["uri"] == f"sf+session://tester/network/{rid}"


# ---- an argument takes the prefix off; a hint carries it ---------------------


async def test_keep_file_takes_a_prefixed_address(workspace):
    """Review Focus 2: a model copies `sf+workspace://…` from a listing into
    `keep_file`, and the screenshot lands in Files."""
    workspace.flows.create_file(NAMED, "s.png", b"\x89PNG", "screenshots")
    async with over_http(workspace, PREFIX, {"workspace": NAMED}) as c:
        kept = await c.call_tool(
            "keep_file", {"uri": "sf+workspace://files/screenshots/s.png"}
        )
    assert kept.structured_content["uri"] == "workspace://files/s.png"
    assert "s.png" in [entry["name"] for entry in workspace.flows.files(NAMED)]


async def test_upload_file_takes_a_prefixed_download(sessioned):
    """Review Focus 2: `upload_file(file=)` reads a prefixed download as the
    plain one."""
    from pathlib import Path

    from .fakes import ScriptedDriver

    typed = []

    def reconnect(session_id):
        driver = ScriptedDriver()
        driver.element.send_keys = lambda path: typed.append(Path(path).read_bytes())
        return driver

    sessioned.workspaces.actions.grid.reconnect = reconnect
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        uploaded = await c.call_tool(
            "upload_file",
            {
                "selector": {"css": "input"},
                "file": "sf+session://downloads/g-default.pdf",
            },
        )
    assert uploaded.structured_content["filename"] == "g-default.pdf"
    assert typed == [b"PDF of g-default"]


async def test_show_draws_a_prefixed_address(data_server):
    async with over_http(data_server, PREFIX, {"workspace": NAMED}) as c:
        await c.call_tool("save_flow", PROBE)
        shown = await c.call_tool("show", {"uri": "sf+flow://flows/probe"})
        listed = await c.call_tool("show", {"uri": "sf+flow://flows"})
    drawn = shown.structured_content
    assert (drawn["component"], drawn["uri"]) == ("flow", "flow://flows/probe")
    assert drawn["data"]["name"] == "probe"
    assert listed.structured_content["component"] == "flows"
    assert [block.text for block in shown.content] == [
        "Showing sf+flow://flows/probe to the person (flow)."
    ]


async def test_a_hint_carries_the_prefix_in_text_only(sessioned):
    """Review Focus 5 (Decided 18): a result's text names a flow behind the
    prefix, its `structured_content` keeps the plain address."""
    from .fakes import ScriptedDriver

    sessioned.workspaces.actions.grid.reconnect = lambda session_id: ScriptedDriver()
    sessioned.flows.save(NAMED, "probe", {**PROBE, "sites": ["example.com"]})
    async with over_http(sessioned, PREFIX, {"workspace": NAMED}) as c:
        landed = await c.call_tool("navigate", {"url": "https://example.com/"})
    text = "".join(block.text for block in landed.content)
    assert "sf+flow://flows/probe" in text
    assert landed.structured_content["flows_here"][0]["uri"] == "flow://flows/probe"


# ---- every address the server writes reads back --------------------------------

# An address in text: up to the first character no address of ours holds.
ADDRESS = re.compile(
    r"(?:sf\+)?(?:workspace|session|flow|secret)://[^\s`'\"()\[\],;|]*"
)
# A placeholder a text writes for a path segment: `{name}` or `<name>`.
PLACEHOLDER = re.compile(r"[{<][a-z_]+[>}]")
# Template variables an example in the text names by its own value (`report.csv`,
# `research-bot-agent`): read with the fixture's. Others keep a literal value.
IDENTITIES = {"name", "file", "site", "id"}
# The one query a library address takes, on an item that waits (RES-16, RES-20):
# `{?wait}` as a template lists it, or `?wait=<duration>` as a text writes it.
WAIT = re.compile(r"(?:\{\?wait\}|\?wait=[0-9]{1,10}(?:ms|s|m)?)$")


@pytest.fixture
def secret_and_data_server(tmp_path):
    """`data_server` with a secret too, so `secret://secrets` reads."""
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import TOKEN
    from .fakes import untabbed

    demo = tmp_path / "secrets" / "demo"
    demo.mkdir(parents=True)
    (demo / "username").write_text("user-7f3a")
    return untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "data": {"dir": str(tmp_path / "data")},
                "secrets": {"dirs": str(tmp_path / "secrets")},
            }
        )
    )


@pytest.fixture
def everything(sessioned):
    """`sessioned` on a server with secrets, with a flow, a kept file, a
    screenshot, a recording, and the token's own session captured with a saved
    site, so every template has something to read."""
    from kubed.selenium_flow.workspace import sessions

    from .capture_events import done, nav_started, req, settled
    from .fakes import TOKEN_SESSION
    from .test_session_pointers import JAR

    sessioned.flows.save(NAMED, "probe", PROBE)
    sessioned.flows.write_file(NAMED, "a.txt", b"abc")
    sessioned.flows.create_file(NAMED, "s.png", b"\x89PNG", "screenshots")
    sessioned.flows.create_file(NAMED, "r.mp4", b"\x00", "recordings")
    own = sessions.key_of(NAMED, TOKEN_SESSION)
    sessioned.workspaces.store.update(own, lambda r: r.with_site_data(JAR))
    capture = sessioned.capture
    capture.attached(own, "g-default", "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://b.example.test/"),
        req("r1", "https://b.example.test/api", initiator="fetch"),
        done("r1", 500),
    ):
        capture.ingest(own, "g-default", method, params)
    asyncio.run(settled(capture, "g-default"))
    return sessioned


def _literals(template: str) -> int:
    return len(re.sub(r"\{[^}]+\}", "", template))


def _filled(plain: str, forms: list[str], values: dict) -> str | None:
    """``plain`` with each variable segment the value the fixture has for it,
    by the first form (fixed, then most literal) it matches; None if none."""
    segments = plain.split("/")
    for form in forms:
        parts = form.split("/")
        if len(parts) != len(segments):
            continue
        out = []
        for part, segment in zip(parts, segments, strict=True):
            variable = re.fullmatch(r"\{([a-z_]+)\}", part)
            if variable is None:
                if part != segment:
                    break
                out.append(segment)
                continue
            name = variable[1]
            if name in IDENTITIES or PLACEHOLDER.fullmatch(segment):
                out.append(values.get((form, name), values.get(name, segment)))
            else:
                out.append(segment)
        else:
            return "/".join(out)
    return None


class TestEveryAddress:
    """On a server with secrets: `sessioned` builds on this `data_server`."""

    @pytest.fixture
    def data_server(self, secret_and_data_server):
        return secret_and_data_server

    async def test_every_address_the_server_writes_reads_back_behind_a_prefix(
        self, everything
    ):
        await _every_address_reads_back(everything)


async def _every_address_reads_back(everything):
    """PLG-74, SURF-18, Decided 11: every address the server writes behind a
    gateway carries the prefix, reads, names no bare folder and holds no query.
    A folder is named by its `_index.md`."""
    from pathlib import Path

    from .fakes import request

    written: list[tuple[str, str]] = []  # (where, address)
    described: list[tuple[str, str]] = []  # in a listing's own text

    def found(where: str, text: str | None, into=written) -> None:
        for address in ADDRESS.findall(text or ""):
            into.append((where, address.rstrip(".:")))

    async with over_http(everything, PREFIX, {"workspace": NAMED}) as c:
        resources = await c.list_resources()
        templates = await c.list_resource_templates()
        mine = [r for r in resources if not str(r.uri).startswith(("skill:", "ui:"))]
        folders = {str(r.uri) for r in mine if r.mime_type == "inode/directory"} | {
            t.uri_template for t in templates if t.mime_type == "inode/directory"
        }
        waiting = {
            WAIT.sub("", t.uri_template)
            for t in templates
            if WAIT.search(t.uri_template)
        }
        forms = [str(r.uri) for r in mine] + sorted(
            (WAIT.sub("", t.uri_template) for t in templates),
            key=_literals,
            reverse=True,
        )
        own = json.loads(await text_of(c, "sf+workspace://network"))
        tester = json.loads(await text_of(c, "sf+session://tester/network"))
        values = {
            "name": "tester",
            "level": "error",
            "filter": "failed",
            "pages": "2",
            "part": "url",
            "site": "b.example.test",
            ("flow://flows/{name}", "name"): "probe",
            ("workspace://files/{name}", "name"): "a.txt",
            ("workspace://files/screenshots/{name}", "name"): "s.png",
            ("workspace://files/recordings/{name}", "name"): "r.mp4",
            ("session://downloads/{name}", "name"): "g-default.pdf",
            ("session://{name}/downloads/{file}", "file"): "g-tester.pdf",
            ("workspace://network/{id}", "id"): own["requests"][0]["id"],
            ("session://{name}/network/{id}", "id"): tester["requests"][0]["id"],
        }

        result = c.initialize_result or c.session.discover_result
        found("instructions", result.instructions)
        for tool in await c.list_tools():
            found(f"tool {tool.name}", tool.description)
        for row in mine:
            # A gateway relays a listing's rows prefixed; their text is not written.
            index = "/_index.md" if str(row.uri) in folders else ""
            written.append((f"listed {row.uri}", f"sf+{row.uri}{index}"))
            found(f"listed {row.uri}", row.description, described)
        for row in templates:
            found(f"listed {row.uri_template}", row.description, described)
        skills = Path(__file__).parent.parent / "plugin" / "skills"
        for path in sorted(skills.rglob("*.md")):
            name = path.relative_to(skills).as_posix()
            found(f"skill {name}", await text_of(c, f"skill://sf/selenium-flow/{name}"))
        for folder in sorted(folders):
            plain = _filled(folder, forms, values)
            for line in (await text_of(c, f"sf+{plain}/_index.md")).splitlines():
                row, _, said = line.partition(": ")
                # A row of a folder in a folder is its own address (SKL-18).
                written.append(
                    (
                        f"index {plain}",
                        row + ("/_index.md" if row[3:] in folders else ""),
                    )
                )
                found(f"index {plain}", said)
        for name, args in (
            (
                "build_flow",
                {"task": "t", "url": "https://example.com/", "name": "probe"},
            ),
            ("repair_flow", {"flow": "probe", "step": "1", "symptom": "s"}),
        ):
            prompt = await c.get_prompt(name, args)
            found(f"prompt {name}", "\n".join(m.content.text for m in prompt.messages))
        agent = await request(c, "agents/get", name="explorer")
        found("agent explorer", agent["instructions"])

        wrong: list[str] = []
        for (where, address), strict in [(w, True) for w in written] + [
            (d, False) for d in described
        ]:
            if strict and not address.startswith("sf+"):
                wrong.append(f"{where}: {address} is not prefixed")
            waits = WAIT.search(address) is not None
            if "?" in WAIT.sub("", address):
                wrong.append(f"{where}: {address} holds a query")
            plain = WAIT.sub("", address.removeprefix("sf+"))
            if waits and _filled(plain, sorted(waiting), values) is None:
                wrong.append(f"{where}: {address} waits, and its address does not")
            if plain.endswith(("…", "://")):
                continue  # a scheme, or every address under one
            filled = _filled(plain, forms, values) if plain not in folders else plain
            if filled is None:
                wrong.append(f"{where}: {address} matches no address the server serves")
                continue
            if filled in folders or _filled(plain, sorted(folders), values) == filled:
                wrong.append(f"{where}: {address} is a bare folder")
                continue
            try:
                await c.read_resource(f"sf+{filled}" + ("?wait=0" if waits else ""))
            except MCPError as missed:
                wrong.append(
                    f"{where}: {address} does not read: {missed.error.message}"
                )
    assert not wrong, "\n".join(sorted(set(wrong)))
