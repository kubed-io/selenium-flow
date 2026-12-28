"""show(uri): one MCP App tool that draws a resource by its URI."""

import json
import re
from unittest.mock import patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from kubed.selenium_flow.http import files
from kubed.selenium_flow.http.files import NO_DOWNLOADS
from kubed.selenium_flow.mcp import apps, clients, show
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace.store import Session

from .conftest import TOKEN, over_http
from .fakes import seated, visits

pytestmark = pytest.mark.unit

GOOD = [{"tool": "navigate", "args": {"url": "https://example.test/"}}]


@pytest.fixture
def flow_server(data_server, named_caller):
    """A server with a flow library and a caller who has named their workspace."""
    data_server.flows.save(
        named_caller, "login", {"steps": GOOD, "description": "Log in"}
    )
    return data_server


# Files, its two folders and the downloads are a library's folders (#280): a
# bare read is the index's text (SURF-51), not the data `show` draws, so what
# `show` draws is compared with the data the folder is made from.
KEPT = {
    files.ROOT_URI: files.FILES,
    files.FOLDER_URI[files.SCREENSHOTS]: files.SCREENSHOTS,
    files.FOLDER_URI[files.RECORDINGS]: files.RECORDINGS,
    files.FOLDER_URI[files.DOWNLOADS]: files.DOWNLOADS,
}


async def listed(server, c, uri: str) -> dict:
    """What ``uri`` lists: a kept folder's data, or the resource's JSON."""
    if uri in KEPT:
        return server.file_sources.listing(clients.caller(), KEPT[uri])
    return json.loads((await c.read_resource(uri))[0].text)


@pytest.fixture
def secrets_server(tmp_path, named_caller):
    """A server with one secret whose values are recognisable."""
    demo = tmp_path / "secrets" / "demo"
    demo.mkdir(parents=True)
    (demo / "username").write_text("user-7f3a")
    (demo / "password").write_text("pass-9c1e")
    return SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "secrets": {"dirs": str(tmp_path / "secrets")},
        }
    )


@pytest.mark.parametrize(
    ("uri", "component"),
    [
        ("workspace://current", "context"),
        ("workspace://site-data", "sites"),
        ("workspace://site-data/app.example.com", "site"),
        ("workspace://files", "files"),
        ("workspace://files/screenshots", "folder"),
        ("workspace://files/recordings", "folder"),
        ("session://downloads", "folder"),
        ("workspace://files/screenshots/a.png", "file"),
        ("workspace://files/recordings/run.mp4", "file"),
        ("session://downloads/report.csv", "file"),
        ("workspace://files/report.pdf", "file"),
        ("flow://flows", "flows"),
        ("flow://flows/login", "flow"),
        ("flow://schema", "document"),
        ("secret://secrets", "secrets"),
        ("skill://selenium-flow/driving-a-browser/SKILL.md", "document"),
        ("skill://selenium-flow/driving-a-browser/_manifest", "document"),
        ("skill://selenium-flow/building-flows/references/FLOWS.md", "document"),
        # Any skill under the server's namespace, not only the first one.
        ("skill://selenium-flow/reading-pages/SKILL.md", "document"),
        ("skill://selenium-flow/reading-pages/references/OUTLINE.md", "document"),
        ("workspace://console", "console"),
        ("workspace://console/error", "console"),
        ("workspace://console/error/2", "console"),
        ("workspace://network", "network"),
        ("workspace://network/failed", "network"),
        ("workspace://network/xhr", "network"),
        ("workspace://network/all/2", "network"),
        ("workspace://network/3.7", "request"),
    ],
)
def test_every_showable_uri_has_one_view(uri, component):
    assert show.view_for(uri) == component


async def test_capture_off_still_draws(flow_server):
    async with Client(flow_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "workspace://console"})
    assert result.structured_content["data"] == {
        "capture": False,
        "how": "open_session(capture=true)",
    }


@pytest.mark.parametrize(
    ("uri", "entry"),
    [
        ("workspace://files/screenshots/a.png", True),
        ("workspace://files/recordings/run.mp4", True),
        ("session://downloads/report.csv", True),
        ("workspace://files/report.pdf", True),
        ("workspace://files/screenshots", False),
        ("workspace://site-data/app.example.com", False),
        ("skill://selenium-flow/driving-a-browser/SKILL.md", False),
    ],
)
def test_only_a_single_file_is_drawn_from_its_entry(uri, entry):
    assert show.row_for(uri).entry is entry


def test_every_row_matches_its_own_display_form():
    """One table: each row's display form, made concrete, is drawn by that row's
    own component, not an earlier row's."""
    for view in show.VIEWS:
        concrete = re.sub(r"\{[^}]+\}", "x", view.form)
        assert show.row_for(concrete) is view


@pytest.mark.parametrize(
    "uri",
    [
        "flow://flows/",
        "workspace://current/x/y",
        "secret://secrets/demo",
        "skill://other/SKILL.md",
        "skill://other/selenium-flow/SKILL.md",
        "workspace://files/screenshots/a/b",
        "workspace://site-data/a/b",
    ],
)
def test_anything_else_is_refused_naming_what_can_be_shown(uri):
    with pytest.raises(ValueError) as refused:
        show.view_for(uri)
    for showable in show.SHOWABLE:
        assert showable in str(refused.value)


@pytest.mark.parametrize(
    ("uri", "component"),
    [
        ("flow://flows/login", "flow"),
        # flow://flows reads only as its index: test_libraries draws it.
        ("workspace://files", "files"),
        ("session://downloads", "folder"),
        ("workspace://files/screenshots", "folder"),
        ("workspace://files/recordings", "folder"),
    ],
)
async def test_show_returns_the_resources_own_json(
    flow_server, uri, component, monkeypatch
):
    # A session is open: without one, session://downloads is refused.
    monkeypatch.setattr(flow_server.workspaces, "browser", lambda name: "abc")
    monkeypatch.setattr(flow_server.actions.grid, "files", lambda session_id: [])
    async with Client(flow_server.mcp.server) as c:
        shown = (await c.call_tool("show", {"uri": uri})).structured_content
        read = await listed(flow_server, c, uri)
    assert shown == {"component": component, "uri": uri, "data": read}


async def test_a_kept_file_shows_as_the_resource_lists_it(flow_server, named_caller):
    flow_server.flows.write_file(named_caller, "report.pdf", b"%PDF-1.4")
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "workspace://files"})
        ).structured_content
        read = await listed(flow_server, c, "workspace://files")

    def unsigned(data):
        # The signed url carries an expiry that can cross a second between calls.
        return {
            **data,
            "files": [
                {k: v for k, v in f.items() if k != "url"} for f in data["files"]
            ],
        }

    assert [f["name"] for f in shown["data"]["files"]] == ["report.pdf"]
    assert unsigned(shown["data"]) == unsigned(read)


async def test_a_result_claude_would_drop_is_refused(flow_server, monkeypatch):
    """Claude never hands an app a result over ~150k characters, so the view
    would wait forever; a flow may be 1 MiB of YAML."""
    async with Client(flow_server.mcp.server) as c:
        assert (
            await c.call_tool("show", {"uri": "flow://flows/login"})
        ).structured_content
        monkeypatch.setattr(show, "MAX_SHOWN", 50)
        with pytest.raises(ToolError) as refused:
            await c.call_tool("show", {"uri": "flow://flows/login"})
    message = str(refused.value)
    assert "flow://flows/login is too large to draw here (" in message
    assert "read it with the resource instead" in message


@pytest.mark.parametrize(
    ("uri", "summary"),
    [
        ("flow://flows/login", "Showing flow://flows/login to the person (flow)."),
        ("workspace://current", "Showing workspace://current to the person (context)."),
        ("workspace://files", "Showing workspace://files to the person: 0 kept files."),
        (
            "workspace://files/screenshots",
            "Showing workspace://files/screenshots to the person: 0 files.",
        ),
    ],
)
async def test_the_payload_goes_once_and_the_model_gets_one_line(
    flow_server, uri, summary
):
    """A plain dict would also go out as a JSON text block, doubling it. The
    model reads resources to think; the text is a line saying what was shown."""
    async with Client(flow_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": uri})
        read = await listed(flow_server, c, uri)
    assert [block.text for block in result.content] == [summary]
    assert result.structured_content["data"].keys() == read.keys()
    assert result.structured_content["uri"] == uri


async def test_the_limit_counts_the_whole_result_as_sent(flow_server, monkeypatch):
    """Structured payload and summary line together: what Claude would drop."""
    async with Client(flow_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "flow://flows/login"})
        sent = len(
            json.dumps(
                {
                    "content": [{"type": "text", "text": result.content[0].text}],
                    "structuredContent": result.structured_content,
                }
            )
        )
        assert sent > len(json.dumps(result.structured_content)) + len(
            result.content[0].text
        )
        monkeypatch.setattr(show, "MAX_SHOWN", sent)
        await c.call_tool("show", {"uri": "flow://flows/login"})
        monkeypatch.setattr(show, "MAX_SHOWN", sent - 1)
        with pytest.raises(ToolError) as refused:
            await c.call_tool("show", {"uri": "flow://flows/login"})
    assert f"({sent} characters)" in str(refused.value)


@pytest.mark.parametrize(
    ("uri", "said"),
    [
        pytest.param(
            {"uri": "flow://flows/nope"},
            "flow://flows/nope",
            id="a-missing-flow-is-refused",
        ),
        pytest.param(
            {"uri": "secret://secrets/demo"},
            "flow://flows/{name}",
            id="an-unshowable-uri-is-refused-through-the-client",
        ),
        pytest.param(
            {"uri": "secret://secrets"},
            "secrets are not enabled",
            id="showing-secrets-on-a-server-without-them-says-why",
        ),
        pytest.param(
            {"uri": "workspace://files/screenshots/gone.png"},
            "no file at workspace://files/screenshots/gone.png. "
            "workspace://files/screenshots lists what there is",
            id="a-file-the-listing-lacks-is-refused-naming-the-listing",
        ),
    ],
)
async def test_show_refuses_what_it_cannot_show_naming_why(flow_server, uri, said):
    async with Client(flow_server.mcp.server) as c:
        with pytest.raises(ToolError) as refused:
            await c.call_tool("show", uri)
    assert said in str(refused.value)


async def test_showing_the_files_never_opens_a_browser(flow_server, monkeypatch):
    """Reading a listing must not call `Workspaces.resolve`: that opens a browser
    when the record has none, the leak the status resource refuses to be. With
    no session, the downloads say so instead."""
    monkeypatch.setattr(flow_server.workspaces, "resolve", never)
    monkeypatch.setattr(flow_server.workspaces, "resolved", never)
    async with Client(flow_server.mcp.server) as c:
        files = (
            await c.call_tool("show", {"uri": "workspace://files"})
        ).structured_content
        folder = await c.call_tool(
            "show", {"uri": "session://downloads"}, raise_on_error=False
        )
    assert files["data"]["files"] == []
    assert folder.is_error
    assert NO_DOWNLOADS in folder.content[0].text


async def test_show_is_listed_only_for_a_client_that_renders_apps(built_ui, server):
    names = {t.name for t in await server.mcp.server.list_tools()}
    assert "show" not in names
    with patch.object(apps, "supported", return_value=True):
        tools = {t.name: t for t in await server.mcp.server.list_tools()}
    assert "show" in tools
    assert "session_files" not in tools


async def test_sf_show_lists_show_to_a_client_that_cannot_render_apps(built_ui, server):
    """kubed-mcp's Show input in this server's spelling (SURF-13)."""
    async with over_http(server, {"Sf-Show": "show"}) as c:
        assert "show" in {t.name for t in await c.list_tools()}
    async with over_http(server) as c:
        assert "show" not in {t.name for t in await c.list_tools()}


async def test_the_app_may_call_show_itself(built_ui, server):
    """Asserted on what a client receives in the tool's `_meta`."""
    with patch.object(apps, "supported", return_value=True):
        async with Client(server.mcp.server) as c:
            tool = next(t for t in await c.list_tools() if t.name == "show")
    ui = (tool.meta or {}).get("ui") or {}
    assert ui.get("visibility") == ["model", "app"]
    assert ui.get("resourceUri") == apps.RESOURCE_URI


async def test_the_app_may_frame_its_own_files(built_ui):
    """The Lightbox previews a PDF in an <iframe>: without frameDomains the
    host's CSP refuses it."""
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "server": {"public_base_url": "https://flow.example.com/base"},
        }
    )
    with patch.object(apps, "supported", return_value=True):
        async with Client(server.mcp.server) as c:
            tool = next(t for t in await c.list_tools() if t.name == "show")
    csp = ((tool.meta or {}).get("ui") or {}).get("csp") or {}
    assert csp.get("frameDomains") == ["https://flow.example.com"]


async def test_the_session_status_shows_through_the_client(flow_server):
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "workspace://current"})
        ).structured_content
        read = json.loads((await c.read_resource("workspace://current"))[0].text)
    assert shown["component"] == "context"
    assert shown["uri"] == "workspace://current"
    # Only the stable keys: liveness fields may differ between two probes.
    for key in ("workspace", "named_by", "browser", "store", "principal"):
        assert shown["data"][key] == read[key]


def reading(server, content, mime_type=None):
    """Make every resource read as ``content``, under ``mime_type``."""

    class Item:
        pass

    item = Item()
    item.content = content
    item.mime_type = mime_type
    result = type("R", (), {"contents": [item]})()

    async def read(uri):
        return result

    return patch.object(server.mcp.server, "read_resource", read)


@pytest.mark.parametrize(
    ("content", "mime_type", "drawn"),
    [
        ("not json", None, "```\nnot json\n```\n"),
        # How FastMCP serves a skill file whose type is not text/*.
        (b"a: 1\n# no heading\n", "application/yaml", "```\na: 1\n# no heading\n```\n"),
        ("a ``` b", "text/plain", "````\na ``` b\n````\n"),
    ],
)
async def test_other_text_is_drawn_as_one_preformatted_block(
    flow_server, content, mime_type, drawn
):
    """Text that is neither markdown nor JSON is a document of one code block,
    fenced past any run of backticks in it, so none of it is read as markdown."""
    uri = "skill://selenium-flow/driving-a-browser/references/example.yaml"
    async with Client(flow_server.mcp.server) as c:
        with reading(flow_server, content, mime_type):
            shown = (await c.call_tool("show", {"uri": uri})).structured_content
    assert shown == {"component": "document", "uri": uri, "data": drawn}


async def test_content_that_is_not_text_is_refused_cleanly(flow_server):
    async with Client(flow_server.mcp.server) as c:
        with (
            reading(flow_server, b"\x89PNG\r\n", "image/png"),
            pytest.raises(ToolError) as refused,
        ):
            await c.call_tool("show", {"uri": "workspace://current"})
    assert "not a resource show can draw" in str(refused.value)


async def test_the_secrets_show_as_the_resource_lists_them(secrets_server):
    async with Client(secrets_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "secret://secrets"})
        read = json.loads((await c.read_resource("secret://secrets"))[0].text)
    assert result.structured_content == {
        "component": "secrets",
        "uri": "secret://secrets",
        "data": read,
    }
    assert [s["name"] for s in read["secrets"]] == ["demo"]
    assert result.content[0].text == "Showing secret://secrets to the person: 1 secret."


async def test_showing_the_secrets_never_sends_a_value(secrets_server):
    async with Client(secrets_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": "secret://secrets"})
    sent = json.dumps(result.structured_content) + "".join(
        block.text for block in result.content
    )
    assert "demo" in sent
    assert "user-7f3a" not in sent and "pass-9c1e" not in sent


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


def never(*args, **kwargs):
    raise AssertionError("show read bytes, or opened a browser, to draw an entry")


@pytest.mark.parametrize(
    ("folder", "name", "uri"),
    [
        ("screenshots", "shot 1.png", "workspace://files/screenshots/shot%201.png"),
        ("recordings", "run.mp4", "workspace://files/recordings/run.mp4"),
        (None, "report.pdf", "workspace://files/report.pdf"),
    ],
)
async def test_one_file_is_drawn_from_its_listing_entry(
    flow_server, named_caller, monkeypatch, folder, name, uri
):
    if folder:
        flow_server.flows.write_file(named_caller, name, PNG, folder)
    else:
        flow_server.flows.write_file(named_caller, name, PNG)
    listing = uri.rpartition("/")[0]
    monkeypatch.setattr(flow_server.flows, "read_file", never)
    monkeypatch.setattr(flow_server.workspaces, "resolved", never)
    async with Client(flow_server.mcp.server) as c:
        shown = (await c.call_tool("show", {"uri": uri})).structured_content
        folder = await listed(flow_server, c, listing)
    entry = next(f for f in folder["files"] if f["name"] == name)

    def unsigned(e):
        return {k: v for k, v in e.items() if k != "url"}

    assert shown["component"] == "file"
    assert shown["uri"] == uri
    assert unsigned(shown["data"]) == unsigned(entry)
    assert shown["data"]["url"]


async def test_a_download_is_drawn_from_the_grids_listing(flow_server, monkeypatch):
    monkeypatch.setattr(flow_server.workspaces, "browser", lambda name: "abc")
    monkeypatch.setattr(flow_server.workspaces, "resolved", never)
    monkeypatch.setattr(
        flow_server.actions.grid,
        "files",
        lambda session_id: [{"name": "report.csv", "size": 3, "creationTime": 1}],
    )
    monkeypatch.setattr(flow_server.actions.grid, "read_file", never)
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "session://downloads/report.csv"})
        ).structured_content
    assert shown["component"] == "file"
    assert shown["data"]["name"] == "report.csv"
    assert shown["data"]["keep_with"].startswith("keep_file(")


async def test_a_moved_download_uri_is_refused_naming_where_it_went(flow_server):
    async with Client(flow_server.mcp.server) as c:
        result = await c.call_tool(
            "show",
            {"uri": "workspace://files/downloads/report.csv"},
            raise_on_error=False,
        )
    assert result.is_error
    assert "is now `session://downloads/report.csv`" in result.content[0].text


async def test_a_skill_page_is_drawn_from_its_text(flow_server):
    uri = "skill://selenium-flow/driving-a-browser/references/TROUBLESHOOTING.md"
    async with Client(flow_server.mcp.server) as c:
        result = await c.call_tool("show", {"uri": uri})
        read = (await c.read_resource(uri))[0].text
    assert result.structured_content == {
        "component": "document",
        "uri": uri,
        "data": read,
    }
    assert read.startswith("# When something goes wrong")
    assert [b.text for b in result.content] == [
        f"Showing {uri} to the person (document)."
    ]


@pytest.mark.parametrize(
    "uri", ["flow://schema", "skill://selenium-flow/driving-a-browser/_manifest"]
)
async def test_a_json_document_is_drawn_from_its_json(flow_server, uri):
    async with Client(flow_server.mcp.server) as c:
        shown = (await c.call_tool("show", {"uri": uri})).structured_content
        read = json.loads((await c.read_resource(uri))[0].text)
    assert shown == {"component": "document", "uri": uri, "data": read}


async def test_the_site_data_pair_draws_with_httponly_masked(flow_server, named_caller):
    site = "app.example.com"
    seated(
        flow_server.workspaces.store,
        named_caller,
        record=Session(
            site_data={
                "cookies": [
                    {
                        "name": "sid",
                        "value": "s3cret",
                        "domain": site,
                        "http_only": True,
                    },
                    {"name": "theme", "value": "dark", "domain": site},
                ],
                "origins": {f"https://{site}": {"local": {"k": "v"}}},
                "session": {"origin": f"https://{site}", "items": {}},
                "saved_at": 1000.0,
            }
        ),
        history=visits(f"https://{site}/x"),
    )
    async with Client(flow_server.mcp.server) as c:
        listing = (
            await c.call_tool("show", {"uri": "workspace://site-data"})
        ).structured_content
        one = (
            await c.call_tool("show", {"uri": f"workspace://site-data/{site}"})
        ).structured_content
    assert listing["component"] == "sites"
    assert [r["uri"] for r in listing["data"]["sites"]] == [
        f"workspace://site-data/{site}"
    ]
    assert one["component"] == "site"
    sent = json.dumps(one, ensure_ascii=False)
    assert "\u2022\u2022\u2022" in sent
    assert "s3cret" not in sent


async def test_the_description_names_the_schemes(built_ui, server):
    with patch.object(apps, "supported", return_value=True):
        tool = next(t for t in await server.mcp.server.list_tools() if t.name == "show")
    for scheme in ("workspace://", "flow://", "secret://", "skill://"):
        assert scheme in tool.description
    assert "read the resource instead" in tool.description


@pytest.mark.parametrize(
    ("component", "count", "line"),
    [
        ("console", 1, "1 entry"),
        ("console", 2, "2 entries"),
        ("network", 2, "2 requests"),
        ("flows", 2, "2 flows"),
        ("files", 2, "2 kept files"),
    ],
)
def test_the_summary_pluralises_its_noun(component, count, line):
    uri = f"workspace://{component}"
    assert show.summary(uri, component, {"count": count}) == (
        f"Showing {uri} to the person: {line}."
    )


# ---- a chatty page is drawn, newest first (spotless 8) ---------------------------


def chatty(server, name, entries=1000, text="x" * 300, requests=0, url_tail=""):
    from .capture_events import done, log, nav_started, req

    key = seated(server.workspaces.store, name, settings={"capture": True})
    server.capture.attached(key, "s1", "chrome", "top-1", again=False)
    # Capture holds a page's events until its build lands, which cannot land while this ingests
    # synchronously; the hold's bounds are test_capture_store's.
    server.capture.heard = None
    events = [nav_started("https://a.test/")]
    events += [
        log(f"{i} {text}", level="error" if i % 2 else "info", ts=1000.0 + i)
        for i in range(entries)
    ]
    for i in range(requests):
        events += [
            req(f"r{i}", f"https://a.test/api/{i}?{url_tail}", initiator="fetch"),
            done(f"r{i}", 500),
        ]
    for method, params in events:
        server.capture.ingest(key, "s1", method, params)


@pytest.mark.parametrize("text", ["x" * 300, "y" * 4000])
async def test_a_chatty_console_is_drawn_from_its_newest_entries(
    flow_server, named_caller, text
):
    chatty(flow_server, named_caller, text=text)
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "workspace://console"})
        ).structured_content
    data = shown["data"]
    assert data["count"] == 1000 and 0 < len(data["entries"]) <= show.SHOWN_ROWS
    assert data["entries"][0]["text"].startswith("999 ")  # the newest first
    assert len(json.dumps(shown)) < show.MAX_SHOWN


async def test_a_chatty_network_is_drawn_from_its_newest_requests(
    flow_server, named_caller
):
    chatty(
        flow_server, named_caller, entries=0, requests=600, url_tail="q=" + "z" * 3000
    )
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "workspace://network"})
        ).structured_content
    data = shown["data"]
    assert data["count"] == 600 and 0 < len(data["requests"]) <= show.SHOWN_ROWS
    assert data["requests"][0]["id"] == "1.600"


async def test_show_draws_a_narrowed_console(flow_server, named_caller):
    """Its errors drill-down is drawn too, by path; a query is no view."""
    chatty(flow_server, named_caller)
    async with Client(flow_server.mcp.server) as c:
        shown = (
            await c.call_tool("show", {"uri": "workspace://console/error"})
        ).structured_content
        queried = await c.call_tool(
            "show", {"uri": "workspace://console?level=error"}, raise_on_error=False
        )
    assert shown["component"] == "console"
    assert shown["data"]["count"] == 500
    assert queried.is_error
