"""One browser-driving call at a time per session, and `end_browser` still cuts in.

Two of our action sequences interleaved on one browser is unsafe, so a
session's calls take turns — but `end_browser` is the call that exists to stop a
long `assert`, so it never waits for one. Every test here goes through the real `Actions` on a scripted
driver: the lock lives in `Recipe.run`, and a double of an action would skip it.
"""

from __future__ import annotations

import gc
import threading
import time
from types import SimpleNamespace

import pytest
from selenium.common.exceptions import InvalidSessionIdException

from kubed.selenium_flow import secrets
from kubed.selenium_flow.core import cancel
from kubed.selenium_flow.core.actions import Actions
from kubed.selenium_flow.flows import run as flowrun
from kubed.selenium_flow.secrets import ALLOWED_URLS, Catalogue, FilesystemSource
from kubed.selenium_flow.workspace import locks
from kubed.selenium_flow.workspace.workspaces import Caller

from .conftest import NAMED, NAMED_KEY, OTHER, manager
from .fakes import TOKEN_SESSION, ScriptedDriver, record_of, seated, untabbed

pytestmark = pytest.mark.unit

SITE = "https://nc.example.com"
SECRET = {"name": "nextcloud", "key": "password"}
ENDED = "the browser was ended while this call was waiting"


class Driver(ScriptedDriver):
    """A `ScriptedDriver` that tells a test when a page load or a script runs."""

    def __init__(self, on_get=None, on_script=None, **settings):
        super().__init__(**settings)
        self.__dict__["on_get"] = on_get or (lambda url: None)
        self.__dict__["on_script"] = on_script or (lambda script: None)

    def get(self, url):
        self.on_get(url)
        super().get(url)

    def execute_script(self, script, *args):
        self.on_script(script)
        return super().execute_script(script, *args)


class Grid:
    """Scripted browsers by Grid id, which can be quit."""

    def __init__(self, **drivers):
        self.drivers = drivers
        self.quit_ = []

    def reconnect(self, session_id):
        return self.drivers[session_id]

    def is_alive(self, session_id):
        return session_id in self.drivers and session_id not in self.quit_

    def quit(self, session_id):
        self.quit_.append(session_id)


def wired(**browsers):
    """Real `Actions` and a `Workspaces` over ``name=(grid id, driver)``."""
    grid = Grid(**dict(browsers.values()))
    actions = Actions(grid)
    workspaces = manager(actions)
    for name, (gid, _) in browsers.items():
        seated(workspaces.store, name, session_id=gid)
    return actions, workspaces


def in_thread(work):
    """Run ``work`` in a thread; the thread, and a list its outcome lands in."""
    outcome = []

    def run():
        try:
            outcome.append(work())
        except Exception as exc:  # noqa: BLE001 - asserted on by the test
            outcome.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_two_workspaces_drive_their_browsers_at_the_same_time():
    """The lock is per session: a call on one never waits for another's."""
    both = threading.Barrier(2, timeout=5)  # broken unless both are inside at once

    def meet(_url):
        both.wait()

    actions, workspaces = wired(
        **{NAMED: ("b1", Driver(on_get=meet)), OTHER: ("b2", Driver(on_get=meet))}
    )
    runs = [
        in_thread(
            lambda name=name: workspaces.act(
                Caller(name), lambda s: actions.navigate(s, f"https://{name}.test/")
            )
        )
        for name in (NAMED, OTHER)
    ]
    for thread, _ in runs:
        thread.join(10)

    assert [outcome[0]["url"] for _, outcome in runs] == [
        f"https://{NAMED}.test/",
        f"https://{OTHER}.test/",
    ]


def test_end_browser_does_not_wait_for_an_assert_and_the_assert_lets_go():
    """A ten-second `assert` holds the session's browser. `end_browser` returns
    at once, and the assert lets go, saying its browser was ended, rather than
    polling a browser that is gone."""
    polling = threading.Event()
    driver = Driver(
        scripts={"return false": False}, on_script=lambda script: polling.set()
    )
    actions, workspaces = wired(**{NAMED: ("abc", driver)})

    started = time.monotonic()
    thread, outcome = in_thread(
        lambda: workspaces.act(
            Caller(NAMED),
            lambda s: actions.assert_(s, "return false", wait_timeout=10),
        )
    )
    assert polling.wait(5), "the assert never started"

    ended, _ = in_thread(lambda: workspaces.end_browser(Caller(NAMED)))
    ended.join(1)
    assert not ended.is_alive(), "end_browser waited for the assert"

    thread.join(5)
    assert not thread.is_alive()
    assert time.monotonic() - started < 5, "the assert ran on after its browser"
    (error,) = outcome
    assert isinstance(error, cancel.Ended)
    assert str(error) == ENDED
    assert actions.grid.quit_ == ["abc"]
    assert not record_of(workspaces.store, NAMED).attached


@pytest.fixture
def leashed(tmp_path):
    """A secret allowed on `SITE`, a browser on its login page, and a navigate
    that tries to land inside the bound write's page read.

    Once the write reads the frame's origin, another call navigates the same
    session away, and the read waits to see whether it lands: unlocked, it
    does, before the keystroke.
    """
    (tmp_path / "nextcloud").mkdir()
    (tmp_path / "nextcloud" / "password").write_text("hunter2")
    (tmp_path / "nextcloud" / ALLOWED_URLS).write_text(SITE)
    landed = threading.Event()
    racing = []

    def read_origin(script):
        if "location.origin" not in script or racing:
            return
        racing.append(
            in_thread(
                lambda: workspaces.act(
                    Caller(NAMED), lambda s: actions.navigate(s, f"{SITE}/elsewhere")
                )
            )
        )
        landed.wait(0.5)

    driver = Driver(
        url=f"{SITE}/login",
        scripts={"location.origin": SITE},
        on_script=read_origin,
        on_get=lambda url: landed.set(),
    )
    actions, workspaces = wired(**{NAMED: ("abc", driver)})
    return SimpleNamespace(
        catalogue=Catalogue([FilesystemSource(tmp_path)]),
        actions=actions,
        workspaces=workspaces,
        driver=driver,
        racing=racing,
    )


def moved_only_after_typing(leash):
    """The racing navigate ran, and only once the keystroke had landed."""
    ((thread, outcome),) = leash.racing
    thread.join(5)
    assert outcome and not isinstance(outcome[0], Exception), outcome
    names = [entry[:2] for entry in leash.driver.log]
    typed = names.index(("element", "send_keys"))
    moved = names.index(("get", f"{SITE}/elsewhere"))
    assert typed < moved, leash.driver.log


def test_a_navigate_cannot_land_between_a_secrets_check_and_its_keystrokes(leashed):
    """Copilot, #52: the origin read, the leash check and the typing are one
    turn on the browser, or the value is typed on a page nobody checked."""
    shown = secrets.perform_write(
        leashed.catalogue,
        leashed.actions,
        leashed.workspaces,
        NAMED_KEY,
        {"selector": {"css": "#p"}, "secret": SECRET},
    )
    assert shown["text_from"] == "secret"
    moved_only_after_typing(leashed)


def test_the_same_holds_for_a_secret_typed_by_a_flow_step(leashed):
    step = {"tool": "write", "args": {"selector": {"css": "#p"}, "secret": SECRET}}
    report = flowrun.run(
        leashed.actions,
        {"name": "login", "steps": [step]},
        "abc",
        catalogue=leashed.catalogue,
        library="a",
    )
    assert report["status"] == "ok", report
    moved_only_after_typing(leashed)


def test_a_flow_takes_the_browser_per_step_and_end_browser_stops_it(monkeypatch):
    """Between two steps the browser is free: another call on the session gets
    its turn, and `end_browser` is seen before the next step starts — which
    then never runs."""
    driver = Driver()
    actions, workspaces = wired(**{NAMED: ("abc", driver)})
    between = []

    def monotonic():
        # Read once for the deadline, then once before each step: the third
        # read is between step one and step two.
        between.append(None)
        if len(between) == 3:
            for work in (
                lambda: workspaces.act(
                    Caller(NAMED), lambda s: actions.navigate(s, "https://other.test/")
                ),
                lambda: workspaces.end_browser(Caller(NAMED)),
            ):
                thread, outcome = in_thread(work)
                thread.join(1)
                assert not thread.is_alive(), "waited for a flow between its steps"
                assert not isinstance(outcome[0], Exception), outcome
        return float(len(between))

    monkeypatch.setattr(flowrun, "time", SimpleNamespace(monotonic=monotonic))
    steps = [
        {"tool": "navigate", "args": {"url": "https://one.test/"}},
        {"tool": "navigate", "args": {"url": "https://two.test/"}},
    ]
    report = flowrun.run(actions, {"name": "two", "steps": steps}, "abc")

    assert report["status"] == "failed"
    assert report["steps"][-1]["error"] == "the run was cancelled before this step"
    visited = [entry[1] for entry in driver.log if entry[0] == "get"]
    assert visited == ["https://one.test/", "https://other.test/"]


def test_a_workspace_nobody_is_driving_holds_nothing():
    """The registry is weak: a hold lives while a call holds or waits for it."""
    actions, workspaces = wired(**{NAMED: ("idle", Driver())})
    workspaces.act(Caller(NAMED), lambda s: actions.navigate(s, "https://a.test/"))
    assert "idle" not in locks._holds
    locks.interrupt("idle")  # nothing to tell, and nothing is created
    assert "idle" not in locks._holds


# ---- what an ended call says ------------------------------------------------


def polling_driver():
    """A driver whose `assert` never comes true, and the event its first poll sets."""
    polling = threading.Event()
    driver = Driver(
        scripts={"return false": False}, on_script=lambda script: polling.set()
    )
    return driver, polling


def end_once_polling(workspaces, polling):
    """End ``NAMED``'s browser from another thread once its assert is polling."""

    def end():
        assert polling.wait(5), "the assert never started"
        workspaces.end_browser(Caller(NAMED))

    thread = threading.Thread(target=end)
    thread.start()
    return thread


@pytest.fixture
def ended_server(monkeypatch):
    """A real server whose workspace `NAMED` holds a browser that never says true."""
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import TOKEN, calling_as

    server = untabbed(
        SeleniumMCP(
            {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
        )
    )
    driver, polling = polling_driver()
    server.actions.grid = Grid(abc=driver)
    # The HTTP test's token and the MCP test's no-principal client each reach it.
    seated(server.workspaces.store, NAMED, session_id="abc")
    seated(server.workspaces.store, NAMED, TOKEN_SESSION, session_id="abc")
    calling_as(monkeypatch, NAMED)
    return server, polling, TOKEN


def test_an_ended_call_is_a_dead_browser_to_status_for():
    from kubed.selenium_flow import errors

    assert errors.status_for(cancel.Ended(ENDED)) == 404


def test_over_http_an_assert_whose_browser_was_ended_is_a_404(ended_server):
    """The fix is the dead browser's — open another — so is the status; an
    admin's End click is not a server failure."""
    from starlette.testclient import TestClient

    server, polling, token = ended_server
    client = TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": NAMED})
    ender = end_once_polling(server.workspaces, polling)
    response = client.post(
        "/browser/assert",
        json={"script": "return false", "wait_timeout": 10},
        headers={"Authorization": f"Bearer {token}"},
    )
    ender.join(5)
    assert response.status_code == 404, response.text
    assert response.json()["error"] == ENDED


async def test_over_mcp_an_assert_whose_browser_was_ended_says_so(ended_server):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    server, polling, _ = ended_server
    ender = end_once_polling(server.workspaces, polling)
    async with Client(server.mcp.server) as client:
        with pytest.raises(ToolError, match=ENDED):
            await client.call_tool(
                "assert", {"script": "return false", "wait_timeout": 10}
            )
    ender.join(5)


@pytest.mark.parametrize("how", ["stop", "end_browser"])
def test_a_flow_keeps_its_own_cancellation(how):
    """The run's flags are outermost, so a flow stopped mid-assert — by its
    caller or by its browser being ended — says what a cancelled run always
    has, and the step after never starts."""
    driver, polling = polling_driver()
    actions, workspaces = wired(**{NAMED: ("abc", driver)})
    stop = threading.Event()

    def cancel_it():
        assert polling.wait(5), "the assert never started"
        if how == "stop":
            stop.set()
        else:
            workspaces.end_browser(Caller(NAMED))

    canceller = threading.Thread(target=cancel_it)
    canceller.start()
    steps = [
        {"tool": "assert", "args": {"script": "return false", "wait_timeout": 10}},
        {"tool": "navigate", "args": {"url": "https://after.test/"}},
    ]
    report = flowrun.run(actions, {"name": "f", "steps": steps}, "abc", stop=stop)
    canceller.join(5)

    assert report["status"] == "failed"
    assert report["steps"][-1]["error"] == cancel.Cancelled.SAYS
    assert len(report["steps"]) == 1
    assert ("get", "https://after.test/") not in [e[:2] for e in driver.log]


# ---- first come, first served -------------------------------------------------


def test_a_call_queued_during_a_flow_step_runs_before_the_next_step():
    """A flow lets go between steps and asks again at once; an unfair lock lets
    it barge back in ahead of a call that queued during the step, which then
    waits the whole run. The queued call goes next."""
    steps = [
        {"tool": "navigate", "args": {"url": f"https://{n}.test/"}}
        for n in range(1, 11)
    ]
    queued = []

    def during_step_one(url):
        if url != "https://1.test/" or queued:
            return
        queued.append(
            in_thread(
                lambda: workspaces.act(
                    Caller(NAMED), lambda s: actions.navigate(s, "https://queued.test/")
                )
            )
        )
        # Until the queued call holds a ticket behind this step's (internals:
        # the one deterministic sign that it is waiting on the lock).
        turns = locks._holds["abc"].lock
        deadline = time.monotonic() + 5
        while turns._next - turns._serving < 2:
            assert time.monotonic() < deadline, "the call never queued"
            time.sleep(0.001)

    driver = Driver(on_get=during_step_one)
    actions, workspaces = wired(**{NAMED: ("abc", driver)})
    report = flowrun.run(actions, {"name": "ten", "steps": steps}, "abc")
    ((thread, outcome),) = queued
    thread.join(5)

    assert report["status"] == "ok", report
    assert not isinstance(outcome[0], Exception), outcome
    visited = [entry[1] for entry in driver.log if entry[0] == "get"]
    assert visited[:3] == ["https://1.test/", "https://queued.test/", "https://2.test/"]


def test_a_call_queued_when_end_browser_cuts_in_never_drives_the_browser():
    """Copilot, review 2: `end_browser` interrupts while a call waits its turn.
    The holder lets go while the Grid DELETE is still pending, and the waiter
    takes the lock — it must say its browser was ended, not reconnect and drive
    the browser being ended."""
    holding, release, deleted = threading.Event(), threading.Event(), threading.Event()

    def hold_until_released(url):
        if url == "https://holder.test/":
            holding.set()
            assert release.wait(5), "never released"

    driver = Driver(on_get=hold_until_released)
    actions, workspaces = wired(**{NAMED: ("queued", driver)})
    reconnects = []
    grid = actions.grid
    reattach, quit_ = grid.reconnect, grid.quit

    def counted(session_id):
        reconnects.append(session_id)
        return reattach(session_id)

    def pending_delete(session_id):
        assert deleted.wait(5), "the DELETE was never let through"
        quit_(session_id)

    grid.reconnect, grid.quit = counted, pending_delete

    def navigate(url):
        return lambda: workspaces.act(Caller(NAMED), lambda s: actions.navigate(s, url))

    holder, _ = in_thread(navigate("https://holder.test/"))
    assert holding.wait(5), "the holder never started"
    waiter, outcome = in_thread(navigate("https://waiter.test/"))
    turns = locks._holds["queued"].lock
    deadline = time.monotonic() + 5
    while turns._next - turns._serving < 2:
        assert time.monotonic() < deadline, "the call never queued"
        time.sleep(0.001)

    ender, _ = in_thread(lambda: workspaces.end_browser(Caller(NAMED)))
    deadline = time.monotonic() + 5
    while not locks._holds["queued"].ending.is_set():
        assert time.monotonic() < deadline, "end_browser never interrupted"
        time.sleep(0.001)
    reconnected = len(reconnects)
    release.set()
    holder.join(5)
    waiter.join(5)
    deleted.set()
    ender.join(5)

    (error,) = outcome
    assert isinstance(error, cancel.Ended), error
    assert str(error) == ENDED
    assert ("get", "https://waiter.test/") not in [e[:2] for e in driver.log]
    assert len(reconnects) == reconnected, "the waiter reconnected to the browser"


@pytest.mark.parametrize("when", ["between looks", "during the last look", "mid-look"])
def test_an_assert_with_a_message_says_its_browser_was_ended_not_its_message(when):
    """Found on the live server: an `assert` given a `message` and then ended
    reported the message — a sentence about a page condition, on a page that is
    gone. Whenever the end lands — between two looks, during the look that
    turns out to be the last, or while a look is still on the Grid and fails
    with it — the ending wins."""
    ended = threading.Event()

    def look(script):
        if when == "between looks" or ended.is_set():
            return
        ended.set()
        workspaces.end_browser(Caller(NAMED))
        if when == "mid-look":
            raise InvalidSessionIdException("session deleted as the browser closed")

    driver = Driver(scripts={"return false": False}, on_script=look)
    # A browser of its own: an ended hold another test's traceback still keeps
    # alive would end this one before its first look.
    actions, workspaces = wired(**{NAMED: (f"message {when}", driver)})
    polling = threading.Event()
    if when == "between looks":
        driver.__dict__["on_script"] = lambda script: polling.set()
        ender = end_once_polling(workspaces, polling)
    with pytest.raises(cancel.Ended, match=ENDED):
        workspaces.act(
            Caller(NAMED),
            lambda s: actions.assert_(
                s,
                "return false",
                message="the order shipped",
                wait_timeout=0 if when == "during the last look" else 10,
            ),
        )
    if when == "between looks":
        ender.join(5)
    assert ended.is_set() or polling.is_set(), "ended before it ever looked"


def test_a_flow_step_queued_when_end_browser_cuts_in_ends_the_run_with_its_report():
    """Review, I2: the turn's own check raised out of `flowrun.run` — a 500 with
    no report — for a step still waiting behind another call when its browser
    was ended. The run stops there and says so, like a step cancelled before
    it started."""
    holding, release = threading.Event(), threading.Event()

    def hold_until_released(url):
        if url == "https://holder.test/":
            holding.set()
            assert release.wait(5), "never released"

    driver = Driver(on_get=hold_until_released)
    actions, workspaces = wired(**{NAMED: ("queued flow", driver)})
    holder, _ = in_thread(
        lambda: workspaces.act(
            Caller(NAMED), lambda s: actions.navigate(s, "https://holder.test/")
        )
    )
    assert holding.wait(5), "the holder never started"
    steps = [{"tool": "navigate", "args": {"url": "https://step.test/"}}]
    flow, outcome = in_thread(
        lambda: flowrun.run(actions, {"name": "f", "steps": steps}, "queued flow")
    )
    turns = locks._holds["queued flow"].lock
    deadline = time.monotonic() + 5
    while turns._next - turns._serving < 2:
        assert time.monotonic() < deadline, "the step never queued"
        time.sleep(0.001)

    workspaces.end_browser(Caller(NAMED))
    release.set()
    holder.join(5)
    flow.join(5)

    (report,) = outcome
    assert isinstance(report, dict), report
    assert report["status"] == "failed"
    assert report["steps"][-1]["error"] == "the run was cancelled before this step"
    assert ("get", "https://step.test/") not in [e[:2] for e in driver.log]


def test_a_call_waiting_on_an_element_when_its_browser_ends_says_so():
    """Found live: an `extract` waiting for an element that never came was
    holding the browser when `end_browser` ran. Only `assert` polls for the
    ending, so the wait carried on into the Grid's failure for the deleted
    session and answered 500 with the node's own URL in it. The ending is the
    answer: `Ended`, a 404 like any dead browser."""
    from selenium.common.exceptions import WebDriverException

    waiting = threading.Event()
    gone = threading.Event()

    class Waiting(Driver):
        def find_element(self, by=None, value=None):
            if not gone.is_set():
                waiting.set()
                assert gone.wait(5)
            raise WebDriverException(
                "Failed to execute request (POST http://localhost:26538/session/w/element)"
            )

    actions, workspaces = wired(**{NAMED: ("waits for an element", Waiting())})
    thread, outcome = in_thread(
        lambda: workspaces.act(
            Caller(NAMED),
            lambda s: actions.extract(s, selector={"css": "h1"}, wait_timeout=10),
        )
    )
    assert waiting.wait(5), "the extract never started waiting"
    workspaces.end_browser(Caller(NAMED))
    gone.set()
    thread.join(5)

    (error,) = outcome
    assert isinstance(error, cancel.Ended), error
    assert str(error) == ENDED


def test_a_failure_with_no_ending_is_still_itself():
    """The rewrite is for an ending only: the same failure on a browser
    nobody ended is reported as what it is."""
    from selenium.common.exceptions import WebDriverException

    class Broken(Driver):
        def find_element(self, by=None, value=None):
            raise WebDriverException("the node went away")

    actions, workspaces = wired(**{NAMED: ("broken", Broken())})
    with pytest.raises(WebDriverException, match="the node went away"):
        workspaces.act(
            Caller(NAMED), lambda s: actions.extract(s, selector={"css": "h1"})
        )


# ---- the mark: control waits for the calls before it, holding no thread ------
#
# Spec 2026-10-27-live-control, ruling 25: the grant of control waits until
# every call that asked before it has had its turn, by polling from the event
# loop - so taking a place in the queue must never wait, and never hold a thread.


def holding(browser):
    """Hold ``browser``'s turn in a thread until the returned event is set."""
    held, release = threading.Event(), threading.Event()

    def run():
        with locks.driving(browser):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=run)
    thread.start()
    assert held.wait(5), "the holder never took its turn"
    return thread, release


def test_a_mark_on_an_idle_browser_has_passed_at_once():
    assert locks.behind("g1")()


def test_a_mark_passes_when_the_call_before_it_lets_go():
    thread, release = holding("g1")
    passed = locks.behind("g1")
    assert not passed()
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert passed()


def test_a_call_after_the_mark_does_not_wait_for_it():
    """The mark is a ticket nobody will take: the queue skips it, so a call
    that asked after it runs the moment the call before it lets go."""
    holder, release = holding("g1")
    passed = locks.behind("g1")
    turns = locks._holds["g1"].lock
    took = threading.Event()

    def after():
        with locks.driving("g1"):
            took.set()

    later = threading.Thread(target=after)
    later.start()
    # Until the later call holds a ticket behind the mark (internals: the one
    # deterministic sign that it is waiting on the lock).
    deadline = time.monotonic() + 5
    while turns._next < 3:
        assert time.monotonic() < deadline, "the later call never queued"
        time.sleep(0.001)
    assert not took.is_set()

    release.set()
    assert took.wait(5), "the call after the mark waited for it"
    holder.join(5)
    later.join(5)
    assert not holder.is_alive() and not later.is_alive()
    assert passed()


def test_a_mark_holds_no_thread():
    holder, release = holding("g1")
    try:
        before = threading.active_count()
        passed = locks.behind("g1")
        assert threading.active_count() == before
        assert not passed()
    finally:
        release.set()
        holder.join(5)
    assert passed()


# ---- an ended hold that outlives its use ------------------------------------------


def test_an_ended_hold_kept_alive_by_a_cycle_does_not_end_the_next_call():
    """Review, Task 5: an `Ended` kept in a reference cycle (`pytest.raises`,
    `in_thread`'s outcome) keeps the frame of the `driving` it was raised in,
    and with it the hold. An `end_browser` with nothing running then flags that
    leftover, and every call on the browser was told it ended until the
    collector ran. An ended hold nobody holds or waits for is replaced."""
    browser = "ended, and kept in a cycle"
    gc.disable()
    try:
        kept: list = []

        def ended_call():
            with locks.driving(browser) as turn:  # the frame keeps `turn`
                locks.interrupt(browser)
                cancel.check()
                return turn

        try:
            ended_call()
        except cancel.Ended as exc:
            kept.append(exc)  # its traceback keeps the frame
        kept.append(kept)
        locks.interrupt(browser)  # an end_browser with nothing running
        leftover = locks._holds.get(browser)
        assert leftover is not None and leftover.ending.is_set(), "nothing lingered"
        drove = []
        with locks.driving(browser):
            drove.append(True)
        assert drove
        assert locks._holds.get(browser) is not leftover
    finally:
        gc.enable()


def test_a_mark_on_a_hold_ended_under_its_holder_passes_when_the_holder_lets_go():
    """A grant's mark taken while the call it waits for is being ended: the
    hold is not idle, so not replaced, and the mark passes on it once the call
    lets go. Only then is the ended hold replaced, for the calls after."""
    browser = "marked, then ended"
    holder, release = holding(browser)
    ended = locks._holds[browser]
    passed = locks.behind(browser)
    locks.interrupt(browser)
    assert locks.hold(browser) is ended, "replaced while it was held"
    assert not passed()
    release.set()
    holder.join(5)
    assert not holder.is_alive()
    assert passed()
    with locks.driving(browser) as turn:
        assert turn is not ended and not turn.ending.is_set()
    assert passed()
