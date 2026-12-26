"""What a failed MCP tool call says — to the caller, and to the log.

The pilot's six wasted calls were pydantic's report of a `selector` mistake: a
type code, the input echoed and a link to pydantic's documentation.
And the MCP surface never asked `errors.py` anything, so a caller read Selenium's
stack dump and the pod logged a traceback for every typo. These go through the
real MCP client, because what matters is the text a caller and an operator read.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from kubed.selenium_flow.server import SeleniumMCP

from .conftest import calling_as

pytestmark = pytest.mark.unit


@pytest.fixture
def server(tmp_path, monkeypatch):
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}}
    )
    calling_as(monkeypatch, "refusals")
    return server


async def refused(server, tool, arguments) -> str:
    async with Client(server.mcp.server) as client:
        with pytest.raises(ToolError) as caught:
            await client.call_tool(tool, arguments)
    return str(caught.value)


@pytest.mark.parametrize(
    ("tool", "args", "fix", "other_fix"),
    [
        # The shape a cached schema keeps sending.
        pytest.param(
            "interact",
            {"action": "click", "css": "button.go"},
            'selector={"css": "button.go"}',
            # Named once. "needs an element" as well would be the same fix twice.
            "needs an element",
            id="the-old-flat-selector-is-told-where-it-went",
        ),
        # The secret is its text: "needs 'text'" beside an unrelated mistake would
        # send the caller to fix the one thing that was right.
        pytest.param(
            "write",
            {"selector": "input", "secret": {"name": "nc", "key": "password"}},
            "selector",
            "needs 'text'",
            id="a-call-that-carries-a-secret-is-not-told-it-needs-text",
        ),
    ],
)
async def test_a_wrong_argument_is_told_the_one_fix(server, tool, args, fix, other_fix):
    said = await refused(server, tool, args)
    assert fix in said
    assert other_fix not in said


async def test_a_selector_given_as_text_is_shown_the_object_it_should_be(server):
    said = await refused(
        server, "interact", {"action": "click", "selector": "button.go"}
    )
    assert '{"css": "button.go"}' in said and "xpath" in said


@pytest.mark.parametrize(
    ("tool", "args", "named"),
    [
        # `path` is not a parameter of the tool, so naming one is an unknown
        # argument rather than a read of whatever the server can see.
        pytest.param(
            "upload_file",
            {"selector": {"css": "input"}, "path": "/etc/passwd"},
            "no parameter 'path'",
            id="an-upload-names-no-file-on-the-servers-disk",
        ),
        pytest.param(
            "interact",
            {"action": "tap", "selector": {"css": "a"}},
            "click, double_click, right_click, hover, scroll_to",
            id="a-word-outside-a-closed-set-is-given-the-set",
        ),
    ],
)
async def test_a_refused_argument_names_what_the_tool_takes(server, tool, args, named):
    said = await refused(server, tool, args)
    assert named in said


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("interact", {"action": "click", "css": "button.go"}),
        ("interact", {"action": "click", "selector": {"id": "go"}}),
        ("navigate", {"url": 5}),
        # Past what the checker models - a selector's own field of the wrong
        # type - so this is the fallback to pydantic's messages.
        ("interact", {"action": "click", "selector": {"css": 5}}),
    ],
)
async def test_no_refusal_reads_like_pydantic(server, tool, arguments):
    said = await refused(server, tool, arguments)
    assert said.startswith(f"{tool} refused its arguments")
    assert "errors.pydantic.dev" not in said
    assert "type=" not in said and "input_value" not in said


async def test_a_step_and_a_call_are_refused_in_the_same_words(server):
    """A step's arguments ARE a tool call's arguments, so one mistake gets one
    sentence whichever door it came through."""
    call = await refused(server, "interact", {"action": "click", "css": "button.go"})
    tool = await server.mcp.get_tool("save_flow")
    with pytest.raises(ValueError) as saved:
        await tool.fn(
            name="x",
            steps=[
                {"tool": "interact", "args": {"action": "click", "css": "button.go"}}
            ],
        )
    assert 'it goes inside selector: selector={"css": "button.go"}' in call
    assert 'it goes inside selector: selector={"css": "button.go"}' in str(saved.value)


async def test_no_published_schema_carries_a_note_for_developers(server):
    """A model's docstring IS its schema description, in every tool that takes
    it. `Selector`'s cited the saga to every agent that listed the tools."""
    for tool in await server.mcp.server.list_tools():
        text = json.dumps(tool.parameters, ensure_ascii=False)
        assert "§" not in text, tool.name
        assert "Copilot" not in text, tool.name


async def test_the_flow_schema_has_no_reference_it_cannot_resolve(server):
    """Step schemas are copied out of tool schemas whose `$defs` stayed behind,
    so every selector in the published flow schema pointed at nothing."""
    from kubed.selenium_flow.flows import api

    document = await api._document_schema(api.Schemas(server.mcp))
    assert "$ref" not in json.dumps(document)
    selector = document["x-step-params"]["interact"]["properties"]["selector"]
    assert any("css" in (b.get("properties") or {}) for b in selector["anyOf"])


# ---- failures that are not about argument shape --------------------------------


def failing(server, exc):
    def act(*_args, **_kwargs):
        raise exc

    server.workspaces.act = act


async def test_a_caller_reads_the_failure_not_seleniums_stack_dump(server):
    from selenium.common.exceptions import WebDriverException

    failing(
        server, WebDriverException("no such window", stacktrace=["#0 0x55 <unknown>"])
    )
    said = await refused(server, "extract", {})
    assert said == "Error calling tool 'extract': no such window"


async def test_a_credential_in_a_failure_reaches_neither_caller_nor_log(
    server, mcp_log
):
    """#36 scrubbed this for HTTP callers only; the MCP surface quoted `str(exc)`
    and logged the raw traceback."""
    failing(server, ConnectionError("could not reach http://user:hunter2@grid:4444/wd"))
    said = await refused(server, "extract", {})
    assert "hunter2" not in said
    assert mcp_log and not any("hunter2" in text for _, text, _ in mcp_log)
    # Ours, so the operator still gets the frames — scrubbed, not dropped.
    level, text, _ = mcp_log[-1]
    assert level == logging.ERROR and "Traceback" in text


async def test_a_callers_mistake_is_one_warning_line_not_a_traceback(server, mcp_log):
    """A refused save is the caller's to fix; the pod log is for our faults."""
    await refused(
        server,
        "save_flow",
        {
            "name": "x",
            "steps": [{"tool": "navigate", "args": {"url": "u"}}],
            "timeout": 0,
        },
    )
    level, text, _ = mcp_log[-1]
    assert level == logging.WARNING
    assert "timeout must be a whole number" in text
    assert "Traceback" not in text


async def test_a_refused_argument_shape_is_one_warning_line_too(server, mcp_log):
    """FastMCP logs an argument refusal itself, as a warning with no traceback,
    before this module's filter could see it - so it must stay that way rather
    than be read as a fault (Copilot, #38)."""
    await refused(server, "interact", {"action": "click", "css": "button.go"})
    assert mcp_log, "nothing was logged for the refusal"
    assert all(level == logging.WARNING for level, _, _ in mcp_log)
    assert not any("Traceback" in text for _, text, _ in mcp_log)


# ---- reading a resource fails the same way -------------------------------------


async def test_a_failed_read_says_it_in_errors_words_to_either_reader(
    server, mcp_log, monkeypatch
):
    """FastMCP quotes a resource's exception verbatim, and a Grid failure names
    the Grid's URL — which reached a caller in #39's live check. A client's own
    resource reader and read_resource must both get the scrubbed sentence."""
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    def boom() -> str:
        raise ConnectionError(
            "could not reach http://user:hunter2@grid:4444/session/x/se/files"
        )

    calling_as(monkeypatch, "reader")
    server.mcp.resource("test://boom")(boom)
    async with Client(server.mcp.server) as client:
        with pytest.raises(Exception) as direct:
            await client.read_resource("test://boom")
        with pytest.raises(ToolError) as through_tool:
            await client.call_tool("read_resource", {"uri": "test://boom"})
    for said in (str(direct.value), str(through_tool.value)):
        assert "hunter2" not in said and "user:" not in said, said
        assert "Error reading resource 'test://boom'" in said
    assert not any("hunter2" in text for _, text, _ in mcp_log)


async def test_a_read_the_caller_got_wrong_is_one_warning_line(
    server, mcp_log, monkeypatch
):
    from fastmcp import Client

    calling_as(monkeypatch, "reader")
    from mcp.shared.exceptions import MCPError

    def nope() -> str:
        raise ValueError("no part 'nope': the parts are url, window")

    # A resource of the server's own, as `test://boom` above: a library's miss
    # is kubed-mcp's, logged at debug (flow://flows/nope, workspace://current/
    # nope), and every scheme this server reads moves into one (#280).
    server.mcp.resource("test://nope")(nope)
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError):
            await client.read_resource("test://nope")
    reads = [
        (level, text) for level, text, _ in mcp_log if "Error reading resource" in text
    ]
    assert reads, mcp_log
    level, text = reads[-1]
    assert level == logging.WARNING and "Traceback" not in text


async def test_a_credential_in_the_requested_uri_is_scrubbed_from_the_refusal(
    server, mcp_log, monkeypatch
):
    """The URI is the caller's, and it was quoted verbatim into the error and
    into FastMCP's log line (Copilot, #40).

    A URI matching nothing is refused by the protocol layer before any of this
    runs, and that refusal echoes the URI to the caller who sent it — nobody
    else. What is held here is every sentence this server composes, and the
    log, which is read by everyone else."""
    from fastmcp import Client
    from fastmcp.exceptions import ToolError
    from mcp.shared.exceptions import MCPError

    def broken(name: str) -> str:
        raise ConnectionError("upstream refused")

    calling_as(monkeypatch, "reader")
    server.mcp.resource("test://{name}")(broken)
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError) as found:
            await client.read_resource("test://user:hunter2@host")
        with pytest.raises(MCPError) as missing:
            await client.read_resource("nope://user:hunter2@host/x")
        with pytest.raises(ToolError) as through_tool:
            await client.call_tool(
                "read_resource", {"uri": "nope://user:hunter2@host/x"}
            )
    assert missing.value is not None
    for said in (str(found.value), str(through_tool.value)):
        assert "hunter2" not in said, said
    assert not any("hunter2" in text for _, text, _ in mcp_log), mcp_log


async def test_a_callers_mistake_with_a_credential_is_still_one_warning_line(
    server, mcp_log, monkeypatch
):
    """kubed-mcp masks userinfo in a traceback by clearing `exc_info`; this
    module's filter must see the exception first, or a 4xx logs as an ERROR."""
    from fastmcp import Client
    from mcp.shared.exceptions import MCPError

    def wrong(name: str) -> str:
        raise ValueError(f"refused http://user:hunter2@grid:4444/{name}")

    calling_as(monkeypatch, "reader")
    server.mcp.resource("wrong://{name}")(wrong)
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError):
            await client.read_resource("wrong://thing")
    reads = [
        (level, text) for level, text, _ in mcp_log if "Error reading resource" in text
    ]
    assert reads, mcp_log
    level, text = reads[-1]
    assert level == logging.WARNING and "Traceback" not in text, text
    assert not any("hunter2" in t for _, t, _ in mcp_log), mcp_log


async def test_a_resource_that_is_not_there_is_resource_not_found(server, monkeypatch):
    """R1-8: MCP's own code for a resource that does not exist is -32002; a
    read the caller got wrong in any other way is invalid params (-32602)."""
    from fastmcp import Client
    from mcp.shared.exceptions import MCPError

    from kubed.selenium_flow.faults import NotFound

    def gone(name: str) -> str:
        raise NotFound(f"no {name} here")

    def wrong(name: str) -> str:
        raise ValueError(f"{name} is not a name")

    calling_as(monkeypatch, "reader")
    server.mcp.resource("gone://{name}")(gone)
    server.mcp.resource("wrong://{name}")(wrong)
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError, match="no thing here") as missing:
            await client.read_resource("gone://thing")
        with pytest.raises(MCPError, match="is not a name") as refused:
            await client.read_resource("wrong://thing")
    assert missing.value.error.code == -32002
    assert refused.value.error.code == -32602


def test_a_503_over_mcp_is_one_warning_line_as_it_is_over_http():
    import logging
    import sys

    import requests

    from kubed.selenium_flow import errors
    from kubed.selenium_flow.mcp.failures import FAILED_CALL, QuietCallerMistakes

    try:
        raise requests.ConnectionError("grid down")
    except requests.ConnectionError:
        exc_info = sys.exc_info()
    assert errors.status_for(exc_info[1]) == 503
    record = logging.LogRecord(
        "fastmcp.server.server",
        logging.ERROR,
        __file__,
        1,
        f"{FAILED_CALL} 'navigate'",
        (),
        exc_info,
    )
    QuietCallerMistakes().filter(record)
    assert record.levelno == logging.WARNING
    assert "Traceback" not in record.getMessage()


async def test_a_blank_browser_beside_another_bad_argument_is_not_a_problem(server):
    said = await refused(server, "open_session", {"browser": "", "headless": "maybe"})
    assert "headless" in said
    assert "browser" not in said
