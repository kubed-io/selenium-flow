"""The agent hears, on every MCP result, that a person has control of its browser."""

import asyncio
import base64
import json
import re
import threading

import anyio.from_thread
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

from kubed.selenium_flow.faults import BidiUnavailable, ScrubFailed
from kubed.selenium_flow.http import files as files_module
from kubed.selenium_flow.live.control import NOTICE_HELD, NOTICE_REQUESTED
from kubed.selenium_flow.live.tunnel import Tunnel
from kubed.selenium_flow.mcp import clients as clients_module
from kubed.selenium_flow.names import RECORDINGS_DIR
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace import locks

from . import test_control_read as reading
from .conftest import http
from .fakes import FakeCatalogue, FakePeer, held
from .test_control_read import (
    GRID,
    OUTLINE,
    Asked,
    built,
    hand_back,
    hold,
    over_http,
)

pytestmark = pytest.mark.unit

# The session a caller naming `w1` and no session reaches: its own, `default`.
W1 = "w1/default"

URI = "workspace://files/recordings/rec-20261008-1403.mp4"
# What the notice names for the caller's own session, and what a refusal does.
ADDRESS = "workspace://current/control"
WAITED = "workspace://current/control?wait=60s"


def make(tmp_path):
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}}
    )
    for name in ("w1", "w2"):
        server.flows.write_file(
            name, "rec-20261008-1403.mp4", b"\x00" * 64, RECORDINGS_DIR
        )
    return server


def name_as(monkeypatch, workspace):
    values = http({"workspace": workspace} if workspace else None)
    monkeypatch.setattr(clients_module, "request_values", lambda: values)


def keep(server, uri=URI):
    async def go():
        async with Client(server.mcp.server) as c:
            return await c.call_tool("keep_file", {"uri": uri})

    return asyncio.run(go())


def texts(result):
    return [c.text for c in result.content if c.type == "text"]


ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
HHMM = re.compile(r"\d\d:\d\d")


def hint_at(sentence, notice, address=ADDRESS):
    """``sentence`` as the notice says it, its HH:MM taken from the hint."""
    at = HHMM.search(notice["hint"]).group(0)
    return sentence.format(who=" and ".join(notice["who"]), at=at, address=address)


def on_loop(fn):
    """Run ``fn`` on the event loop, from a tool's worker thread or the loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return anyio.from_thread.run_sync(fn)
    return fn()


PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()


@pytest.fixture
def server(tmp_path, monkeypatch):
    name_as(monkeypatch, "w1")
    return make(tmp_path)


def test_a_controlled_workspace_s_result_carries_the_notice(server):
    held(server.tunnels, W1, "drk", "control")

    async def go():
        async with Client(server.mcp.server) as c:
            result = await c.call_tool("keep_file", {"uri": URI})
            return result, server.controls.notice(W1, ADDRESS)

    result, notice = asyncio.run(go())
    assert result.content[-1].text.startswith("drk has control of this browser since")
    assert result.content[-1].text.endswith(" UTC. Read workspace://current/control.")
    assert result.content[-1].text == notice["hint"]
    assert result.structured_content["uri"] == "workspace://files/rec-20261008-1403.mp4"
    assert result.structured_content["control"] == notice


def test_a_failed_call_carries_it_after_its_own_sentence(server):
    held(server.tunnels, W1, "drk", "control")

    async def go():
        async with Client(server.mcp.server) as c:
            with pytest.raises(ToolError) as caught:
                await c.call_tool(
                    "keep_file", {"uri": "workspace://files/recordings/nope.mp4"}
                )
            return str(caught.value), server.controls.notice(W1, ADDRESS)

    said, notice = asyncio.run(go())
    assert "nope.mp4" in said
    assert said.endswith("\n\n" + notice["hint"])
    assert said.count("has control of this browser") == 1


def test_a_workspace_with_no_controller_hears_nothing(server):
    result = keep(server)
    assert all("control of this browser" not in t for t in texts(result))


def test_another_workspace_hears_nothing(server, monkeypatch):
    held(server.tunnels, W1, "drk", "control")
    name_as(monkeypatch, "w2")
    assert all("control of this browser" not in t for t in texts(keep(server)))


def test_an_unnamed_caller_hears_nothing_and_its_answer_is_its_own(server, monkeypatch):
    held(server.tunnels, W1, "drk", "control")
    name_as(monkeypatch, None)
    with pytest.raises(ToolError) as caught:
        keep(server)
    assert "control of this browser" not in str(caught.value)


def test_a_fresh_server_hears_nothing(server, tmp_path):
    held(server.tunnels, W1, "drk", "control")
    fresh = make(tmp_path / "fresh")
    assert all("control of this browser" not in t for t in texts(keep(fresh)))


def test_the_http_surface_is_unchanged(server):
    web = TestClient(server.mcp.server.http_app())
    before = web.post("/browser", json={}, headers={"Sf-Workspace": "w1"})
    held(server.tunnels, W1, "drk", "control")
    after = web.post("/browser", json={}, headers={"Sf-Workspace": "w1"})
    assert (after.status_code, after.text) == (before.status_code, before.text)
    assert "control of this browser" not in after.text
    assert server.controls.notice(W1, ADDRESS) is not None


async def test_an_in_flight_call_carries_control_in_structured_content(
    server, monkeypatch
):
    """Asked mid-call: the call before the request still holds its turn, so the
    grant waits, and the call's result says ``requested``."""
    tunnel = Tunnel(FakePeer(), who="alex", workspace=W1, session="s", grace=1)
    server.tunnels.add("g1", tunnel)
    parse = files_module.parse_uri

    def asked_mid_call(uri):
        tunnel.mode = on_loop(tunnel.on_ask)
        return parse(uri)

    async def unavailable(*args, **kwargs):
        raise BidiUnavailable("no BiDi here")

    monkeypatch.setattr(files_module, "parse_uri", asked_mid_call)
    # Once the turn passes the grant waits on nothing, not a DNS failure on
    # grid.invalid: only the lock holds it back.
    monkeypatch.setattr(server.monitor, "attach_here", unavailable)
    # The call's own turn on the session. `turn` keeps the hold registered: the
    # registry is weak, so a bare `locks.hold("g1").lock` frees it on that line
    # (CPython's refcounting) and the grant marks a new, empty queue that never
    # makes it wait.
    turn = locks.hold("g1")
    async with Client(server.mcp.server) as c:
        with turn.lock:
            result = await c.call_tool("keep_file", {"uri": URI})
    control = result.structured_content["control"]
    assert control["state"] == "requested" and control["who"] == ["alex"]
    assert ISO.fullmatch(control["since"])
    assert control["hint"] == hint_at(NOTICE_REQUESTED, control)
    assert result.content[-1].text == control["hint"]
    assert result.structured_content["uri"] == "workspace://files/rec-20261008-1403.mp4"


async def test_a_read_while_held_carries_state_held(server):
    await asyncio.to_thread(held, server.tunnels, W1, "drk", "control")
    async with Client(server.mcp.server) as c:
        result = await c.call_tool("keep_file", {"uri": URI})
        assert server.controls.notice(W1, ADDRESS)["state"] == "held"  # said every time
    control = result.structured_content["control"]
    assert (control["state"], control["who"]) == ("held", ["drk"])
    assert ISO.fullmatch(control["since"])
    assert control["hint"] == hint_at(NOTICE_HELD, control)
    assert result.content[-1].text == control["hint"]


async def test_a_refusal_carries_no_second_notice(server, monkeypatch):
    await asyncio.to_thread(held, server.tunnels, W1, "drk", "control")

    def refused(name, call, **kw):
        raise server.controls.refusal("g1", "navigate")

    monkeypatch.setattr(server.workspaces, "act", refused)
    async with Client(server.mcp.server) as c:
        result = await c.call_tool(
            "navigate", {"url": "https://example.test"}, raise_on_error=False
        )
    [said] = texts(result)
    assert result.is_error and not result.structured_content
    assert said.count("has control of this browser") == 1
    assert said.count("Read ") == 1
    assert said.endswith(f" UTC. Read {WAITED} for the hand-back.")


async def test_a_screenshot_image_gains_structured_content_with_only_control(
    server, monkeypatch
):
    await asyncio.to_thread(held, server.tunnels, W1, "drk", "control")
    monkeypatch.setattr(
        server.workspaces, "act", lambda name, call, **kw: {"image": PNG}
    )
    async with Client(server.mcp.server) as c:
        result = await c.call_tool("screenshot", {})
        notice = server.controls.notice(W1, ADDRESS)
    assert result.content[0].type == "image"
    assert result.structured_content == {"control": notice}
    assert result.content[-1].text == notice["hint"]


# ---- #281: the refusal names the wait; the notice says the hand-back ----------
#
# On `test_control_read`'s server: its browser `g1` live, its page read as
# `OUTLINE`, the pages a person reached heard as `PAGES`.

LOOK = "Look at the page before carrying on."
VISITED = [
    {"url": "https://idp.example/login", "title": "Sign in"},
    {"url": "https://app.example/home?tab=2", "title": "Home"},
]
KEPT = "rec-20261008-1403.mp4"


@pytest.fixture
def live(monkeypatch, tmp_path):
    name_as(monkeypatch, "w1")
    made = built(
        monkeypatch,
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(tmp_path)}},
    )
    made.flows.write_file("w1", KEPT, b"\x00" * 64, RECORDINGS_DIR)
    return made


def kept_again(server):
    server.flows.write_file("w1", KEPT, b"\x00" * 64, RECORDINGS_DIR)


async def test_a_refusal_names_the_wait_address(live):
    await hold(live)
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        with pytest.raises(ToolError) as caught:
            await c.call_tool("navigate", {"url": "https://example.test/"})
        result = await c.call_tool(
            "navigate", {"url": "https://example.test/"}, raise_on_error=False
        )
    at = HHMM.search(str(caught.value)).group(0)
    assert str(caught.value) == (
        f"Error calling tool 'navigate': alex has control of this browser since "
        f"{at} UTC. Read {WAITED} for the hand-back."
    )
    assert result.is_error
    assert not result.structured_content or "control" not in result.structured_content
    assert texts(result) == [str(caught.value)]


def refused_extract(server, monkeypatch):
    """An `extract` whose `url` would navigate: refused by `Actions._refuse`,
    inside the action, as a page other than the browser's is."""
    actions = server.actions

    def extract(session_id, **_kw):
        actions._refuse(session_id, "navigate")
        raise AssertionError("an extract that navigates was not refused")

    monkeypatch.setattr(actions, "extract", extract)


CALLS = {
    "navigate": ("navigate", {"url": "https://example.test/"}),
    "extract": ("extract", {"url": "https://example.test/other"}),
    "bound write": (
        "write",
        {"selector": {"css": "#p"}, "secret": {"name": "demo", "key": "password"}},
    ),
    "run_flow": ("run_flow", {"name": "trip"}),
}


@pytest.mark.parametrize("named", [True, False], ids=["named", "own"])
@pytest.mark.parametrize("call", sorted(CALLS))
async def test_a_refusal_names_the_session_it_refused(live, monkeypatch, call, named):
    """Review Focus 2: however the refusal arose, a call naming `tester` is
    sent to `session://tester/control`, its own session's to
    `workspace://current/control`."""

    refused_extract(live, monkeypatch)
    live.flows.save(
        "w1",
        "trip",
        {
            "steps": [
                {"tool": "navigate", "args": {"url": "https://example.test/a"}},
            ]
        },
    )
    if named:
        await reading.tester(live)
        address = "session://tester/control?wait=60s"
    else:
        await hold(live)
        address = WAITED
    tool, arguments = CALLS[call]
    arguments = {**arguments, **({"session": "tester"} if named else {})}
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool(tool, arguments, raise_on_error=False)
    ending = f" UTC. Read {address} for the hand-back."
    if tool == "run_flow":
        # The run answers its report; the step says the refusal.
        report = result.structured_content
        assert report["status"] == "failed", report
        assert report["steps"][-1]["error"].endswith(ending), report
    else:
        [said] = texts(result)
        assert result.is_error, said
        assert said.endswith(ending), said
        assert "has control of this browser" in said


async def test_the_first_result_after_a_hand_back_says_the_summary_once(live):
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        first = await c.call_tool("keep_file", {"uri": URI})
        kept_again(live)
        second = await c.call_tool("keep_file", {"uri": URI})
    control = first.structured_content["control"]
    assert control["state"] == "handed_back" and control["who"] == ["alex"]
    assert control["ended"] is False
    assert ISO.fullmatch(control["since"]) and ISO.fullmatch(control["until"])
    assert isinstance(control["held_for"], int) and control["held_for"] >= 0
    assert control["visited"] == VISITED and control["dropped"] == 0
    assert control["page"] == {"url": OUTLINE["url"], "title": "Home"}
    assert control["outline"] == {
        "count": 1,
        "total": 1,
        "elements": OUTLINE["elements"],
    }
    assert re.fullmatch(
        r"alex handed back at \d\d:\d\d UTC after \d+s; visited lists the 2 pages "
        r"they reached, oldest first\. " + re.escape(LOOK),
        control["hint"],
    ), control["hint"]
    assert first.content[-1].text == control["hint"]
    assert first.structured_content["uri"].startswith("workspace://files/")
    # Said once: the next result carries nothing of it.
    assert "control" not in second.structured_content
    assert all("handed back" not in t for t in texts(second))
    # Read live, never reopened, nothing written to History.
    assert live.browser.read == [GRID] and live.browser.opened == 0


async def test_a_withdrawn_request_and_an_ended_browser_are_said_without_look(
    live, monkeypatch
):
    asked = Asked(live, monkeypatch)
    hand_back(asked.tunnel)
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        withdrawn = (await c.call_tool("keep_file", {"uri": URI})).structured_content
    kept_again(live)
    asked.following.set()  # the next grant is followed at once
    await hold(live)
    live.browser.alive.clear()
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        live.controls.ended(GRID)  # `session.ended`
        ended = (await c.call_tool("keep_file", {"uri": URI})).structured_content
    withdrawn = withdrawn["control"]
    assert withdrawn["held_for"] == 0 and withdrawn["ended"] is False
    assert re.fullmatch(
        r"alex withdrew the request for control at \d\d:\d\d UTC before it was "
        r"granted: nothing changed\.",
        withdrawn["hint"],
    ), withdrawn["hint"]
    ended = ended["control"]
    assert ended["ended"] is True
    assert (
        ended["hint"] == "the browser ended while alex had control: call open_session."
    )
    assert "page" not in ended and "outline" not in ended
    assert live.browser.opened == 0


async def test_end_browser_after_a_hand_back_says_the_agent_ended_it(live, monkeypatch):
    """Final review N6: the browser ended by this call, after the person
    handed back, is never said as ended while they had control."""
    hand_back(await hold(live))
    monkeypatch.setattr(live.grid, "quit", lambda sid: live.browser.alive.discard(sid))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool("end_browser", {})
    control = result.structured_content["control"]
    assert control["ended"] is True
    assert "while alex had control" not in control["hint"]
    assert re.fullmatch(
        r"alex handed back at \d\d:\d\d UTC after \d+s; visited lists the 2 pages "
        r"they reached, oldest first\. This call ended the browser\.",
        control["hint"],
    ), control["hint"]


async def test_a_failed_call_says_the_hint_and_spends_it(live):
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        failed = await c.call_tool(
            "keep_file",
            {"uri": "workspace://files/recordings/nope.mp4"},
            raise_on_error=False,
        )
        after = await c.call_tool("keep_file", {"uri": URI})
    [said] = texts(failed)
    assert failed.is_error and "nope.mp4" in said
    error, _, hint = said.partition("\n\n")
    assert error.startswith("Error calling tool 'keep_file': ")
    assert hint.startswith("alex handed back at ") and hint.endswith(LOOK)
    # Final review M3: it carries no `visited`, so its hint names none.
    assert re.fullmatch(
        r"alex handed back at \d\d:\d\d UTC after \d+s; they reached 2 pages\. "
        + re.escape(LOOK),
        hint,
    ), hint
    assert not failed.structured_content or "control" not in failed.structured_content
    assert "control" not in after.structured_content


async def test_a_cancelled_call_leaves_the_hand_back_unsaid(live, monkeypatch):
    hand_back(await hold(live))
    reading, release = threading.Event(), threading.Event()
    summary = live.workspaces.handed_back

    def slow(*args, **kwargs):
        reading.set()
        release.wait(5)
        return summary(*args, **kwargs)

    monkeypatch.setattr(live.workspaces, "handed_back", slow)
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        call = asyncio.create_task(c.call_tool("keep_file", {"uri": URI}))
        assert await asyncio.to_thread(reading.wait, 5)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        release.set()
        for _ in range(200):
            if W1 in live.controls._unsaid:
                break
            await asyncio.sleep(0.01)
        # Nobody was told: the next result says it.
        kept_again(live)
        monkeypatch.setattr(live.workspaces, "handed_back", summary)
        again = await c.call_tool("keep_file", {"uri": URI})
    assert again.structured_content["control"]["state"] == "handed_back"


# A summary read that fails: `handed_back`'s scrub failing closed, or the store
# read under `_live`. Its text carries a value no log line may say.
LEAK = "redis://store.invalid:6379 hunter22-zz"


class StoreDown(ConnectionError):
    pass


def scrub_fails(server, monkeypatch):
    def failed(*_args, **_kwargs):
        raise ScrubFailed() from ValueError(LEAK)

    monkeypatch.setattr(server.workspaces, "handed_back", failed)


def store_fails(server, monkeypatch):
    def down(_name):
        raise StoreDown(LEAK)

    monkeypatch.setattr(server.workspaces, "_live", down)


SUMMARY_FAILS = {
    "scrub": (scrub_fails, "ScrubFailed"),
    "store": (store_fails, "StoreDown"),
}
SUCCEEDS = {
    "keep_file": ("keep_file", {"uri": URI}),
    "navigate": ("navigate", {"url": "https://example.test/next"}),
}


@pytest.mark.parametrize("fails", sorted(SUMMARY_FAILS))
@pytest.mark.parametrize("call", sorted(SUCCEEDS))
async def test_a_summary_that_cannot_be_read_never_fails_the_call(
    live, monkeypatch, caplog, call, fails
):
    """Final review I1: the call succeeded, so it answers its own result, and
    the hand-back is said on the next one."""
    monkeypatch.setattr(
        live.actions,
        "navigate",
        lambda sid, **kw: {"url": kw["url"], "title": "Next"},
    )
    hand_back(await hold(live))
    summary = live.workspaces.handed_back
    live_of = live.workspaces._live
    breaks, named = SUMMARY_FAILS[fails]
    breaks(live, monkeypatch)
    tool, arguments = SUCCEEDS[call]
    caplog.set_level("DEBUG")
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool(tool, arguments)
        monkeypatch.setattr(live.workspaces, "handed_back", summary)
        monkeypatch.setattr(live.workspaces, "_live", live_of)
        kept_again(live)
        after = await c.call_tool("keep_file", {"uri": URI})
    assert not result.is_error
    assert "control" not in (result.structured_content or {})
    assert all("handed back" not in t for t in texts(result))
    assert after.structured_content["control"]["state"] == "handed_back"
    assert after.structured_content["control"]["hint"].startswith(
        "alex handed back at "
    )
    said = [r.getMessage() for r in caplog.records if "hand-back" in r.getMessage()]
    assert len(said) == 1 and named in said[0], said
    assert all("store.invalid" not in r.getMessage() for r in caplog.records)
    assert all("hunter22" not in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("fails", sorted(SUMMARY_FAILS))
async def test_a_failed_call_whose_summary_cannot_be_read_keeps_its_own_error(
    live, monkeypatch, fails
):
    hand_back(await hold(live))
    summary = live.workspaces.handed_back
    live_of = live.workspaces._live
    SUMMARY_FAILS[fails][0](live, monkeypatch)
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        failed = await c.call_tool(
            "keep_file",
            {"uri": "workspace://files/recordings/nope.mp4"},
            raise_on_error=False,
        )
        monkeypatch.setattr(live.workspaces, "handed_back", summary)
        monkeypatch.setattr(live.workspaces, "_live", live_of)
        after = await c.call_tool("keep_file", {"uri": URI})
    [said] = texts(failed)
    assert failed.is_error and "nope.mp4" in said
    assert said.startswith("Error calling tool 'keep_file': ")
    assert "\n\n" not in said and "handed back" not in said
    assert after.structured_content["control"]["state"] == "handed_back"


async def test_the_summary_is_scrubbed(live, monkeypatch):
    secret = "hunter22-zz"
    origin = "https://app.example"
    monkeypatch.setattr(
        live.workspaces.scrubber,
        "_catalogue",
        FakeCatalogue({origin: {("app", "token"): secret}}),
    )
    monkeypatch.setattr(
        live.pages,
        "listed",
        lambda _gid: (
            [
                {"url": f"{origin}/home?token={secret}", "title": "Home"},
            ],
            0,
        ),
    )
    monkeypatch.setattr(
        live.actions,
        "outline",
        lambda sid, **_kw: {
            "url": f"{origin}/home",
            "title": "Home",
            "count": 1,
            "total": 1,
            "elements": [{"role": "button", "name": f"Copy {secret}", "css": "#go"}],
        },
    )
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool("keep_file", {"uri": URI})
    control = result.structured_content["control"]
    assert control["visited"] and control["outline"]["elements"]
    assert secret not in json.dumps(result.structured_content)
    assert all(secret not in t for t in texts(result))


async def test_a_page_that_cannot_be_read_is_said_as_page_error(live, monkeypatch):
    def unreadable(sid, **_kw):
        raise RuntimeError("no page at https://app.example/secret")

    monkeypatch.setattr(live.actions, "outline", unreadable)
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool("keep_file", {"uri": URI})
    control = result.structured_content["control"]
    assert "app.example/secret" in control["page_error"]
    assert "page" not in control and "outline" not in control
    assert control["visited"] == VISITED
    assert control["hint"].startswith("alex handed back at ")


async def test_a_hand_back_keeps_the_tab_moves_its_read_followed(live, monkeypatch):
    follows = iter(
        [
            {},
            {
                "opened": [{"tab": "t2", "url": "https://pay.example.test/?k=1"}],
                "closed": ["t3"],
                "tab": "t2",
                "url": OUTLINE["url"],
                "title": "Home",
                "in_frame": False,
            },
        ]
    )
    monkeypatch.setattr(live.actions, "check_tabs", lambda sid: next(follows, {}))
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool("keep_file", {"uri": URI})
    control = result.structured_content["control"]
    assert control["tab"] == "t2"
    assert control["opened"] == [{"tab": "t2", "url": "https://pay.example.test/?k=1"}]
    assert control["closed"] == ["t3"]


async def test_a_hand_back_with_no_tab_move_says_none(live):
    hand_back(await hold(live))
    async with asyncio.timeout(5), Client(live.mcp.server) as c:
        result = await c.call_tool("keep_file", {"uri": URI})
    assert not {"tab", "opened", "closed"} & set(result.structured_content["control"])


async def test_behind_a_prefix_the_refusal_and_the_notice_name_a_reading_address(
    live, monkeypatch
):
    """Review Focus 1: the gateway's writer prefixes the refusal, a failed
    call's notice and a result's, and the address it names reads."""

    await hold(live)
    async with over_http(
        live, "http://test/mcp?workspace=w1", headers={"Sf-Resource-Prefix": "sf+"}
    ) as c:
        refused = await c.call_tool(
            "navigate", {"url": "https://example.test/"}, raise_on_error=False
        )
        failed = await c.call_tool(
            "keep_file",
            {"uri": "workspace://files/recordings/nope.mp4"},
            raise_on_error=False,
        )
        noticed = await c.call_tool("keep_file", {"uri": URI})
        [said] = texts(refused)
        address = re.search(r"Read (\S+) for the hand-back\.$", said).group(1)
        read = await c.read_resource(address.replace("?wait=60s", "?wait=0"))
    assert refused.is_error
    assert address == "sf+workspace://current/control?wait=60s"
    assert failed.is_error
    assert texts(failed)[-1].endswith(" UTC. Read sf+workspace://current/control.")
    assert noticed.content[-1].text.endswith(
        " UTC. Read sf+workspace://current/control."
    )
    assert json.loads(read[0].text)["control"]["holder"] == "person"
