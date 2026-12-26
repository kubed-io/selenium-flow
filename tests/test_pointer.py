"""The pointer: where it is, how it gets somewhere, and what that changes.

Three faults from the second sortie meet here:

- a hover onto a target the pointer was already inside fired no `mouseover` and
  still reported `ok` — twice, to the same pilot, on the same menu;
- a click left the pointer where it was, so "the pointer is on what you clicked"
  was not true;
- and a drag had to be written as `execute_script`, which is worse at it.

The WebDriver calls themselves are covered by the `integration` tests at the
bottom, which need a Grid. Everything above them is the arithmetic and the
orchestration, which a double can prove and which is where the mistakes were.
"""

import os
from urllib.parse import quote

import pytest
from selenium.webdriver.remote.webelement import WebElement

from kubed.selenium_flow.core import browser, pointer
from kubed.selenium_flow.core.pointer import MemoryPointers, RedisPointers

pytestmark = pytest.mark.unit


# ---- the path -----------------------------------------------------------


def test_a_glide_ends_exactly_on_its_destination():
    """Rounding that stopped a pixel short would leave the pointer beside the
    element rather than on it, which is the whole property being bought."""
    assert pointer.path((0.0, 0.0), (630.0, 430.0))[-1] == (630, 430)


def test_a_long_move_gets_more_steps_than_a_short_one_and_both_are_bounded():
    short = pointer.path((0.0, 0.0), (10.0, 0.0))
    long = pointer.path((0.0, 0.0), (4000.0, 0.0))
    assert len(short) == pointer.MIN_STEPS
    assert len(long) == pointer.MAX_STEPS
    assert len(pointer.path((0.0, 0.0), (400.0, 0.0))) > pointer.MIN_STEPS


def test_the_path_is_monotonic_along_each_axis():
    """Eased, not overshooting: a step that went backwards would cross elements
    on the way that a hand never would."""
    points = pointer.path((0.0, 0.0), (300.0, 200.0))
    assert points == sorted(points)


def test_a_destination_outside_the_window_stops_at_its_edge():
    """A pointer move to a coordinate outside the viewport is an error, not a
    scroll, so an offset drag that would leave the window has to stop."""
    assert pointer.clamped((5000.0, -20.0), (800, 600)) == (799.0, 0.0)
    assert pointer.clamped((100.0, 100.0), (800, 600)) == (100.0, 100.0)


# ---- remembering it ------------------------------------------------------


def test_a_position_is_kept_per_browser_and_forgotten_on_demand():
    store = MemoryPointers()
    store.set("a", 10, 20)
    store.set("b", 30, 40)
    assert store.get("a") == (10, 20)
    assert store.get("b") == (30, 40)
    store.forget("a")
    assert store.get("a") is None
    assert store.get("b") == (30, 40)


def test_an_unknown_browser_has_no_position_rather_than_a_guessed_one():
    """Never a guessed start: a path plotted from the wrong origin crosses the
    wrong elements, which is worse than no path."""
    assert MemoryPointers().get("never-seen") is None


def test_a_position_expires_with_the_session_ttl():
    """A stale origin is worse than none: the browser it named is long gone."""
    now = [0.0]
    store = MemoryPointers(ttl=10, clock=lambda: now[0])
    store.set("a", 1, 2)
    assert store.get("a") == (1, 2)
    now[0] = 100.0
    assert store.get("a") is None


class _DeadRedis:
    """A client that is configured and unreachable."""

    def get(self, *_):
        raise ConnectionError("no route to host")

    def set(self, *_, **__):
        raise ConnectionError("no route to host")

    def delete(self, *_):
        raise ConnectionError("no route to host")


def test_an_unreachable_redis_costs_the_position_and_nothing_else():
    """Not knowing where the pointer is is a state this module handles. Raising
    here would turn every click into an outage."""
    dead = _DeadRedis()
    store = RedisPointers(lambda: dead)
    store.set("a", 1, 2)
    store.forget("a")
    assert store.get("a") is None


def test_a_failure_logged_with_a_traceback_is_scrubbed_of_credentials(actions, caplog):
    import logging
    from types import SimpleNamespace

    def refuse(session_id):
        raise ConnectionError("cannot reach http://drk:hunter2@grid.test:4444/session")

    actions.pointers = SimpleNamespace(get=refuse)
    with caplog.at_level(logging.DEBUG, logger="kubed.selenium_flow.core.actions"):
        actions._pointer("abc")
    assert caplog.records
    formatter = logging.Formatter()
    said = "\n".join(formatter.format(r) for r in caplog.records)
    assert "hunter2" not in said
    assert "Traceback" in said and "ConnectionError" in said


def test_a_debug_traceback_is_not_built_when_debug_is_off(actions, caplog, monkeypatch):
    import logging
    from types import SimpleNamespace

    from kubed.selenium_flow import faults

    built = []
    monkeypatch.setattr(
        faults.traceback, "format_exception", lambda *a, **k: built.append(a) or []
    )

    def refuse(session_id):
        raise ConnectionError("redis is down")

    actions.pointers = SimpleNamespace(get=refuse)
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.core.actions"):
        assert actions._pointer("abc") is None
    assert built == []


def test_a_redis_failure_is_logged_without_its_credentials(caplog):
    import logging

    class _Leaky:
        def __getattr__(self, _):
            def refuse(*args, **kwargs):
                raise ConnectionError("cannot reach redis://:hunter2@redis.test:6379")

            return refuse

    leaky = _Leaky()
    store = RedisPointers(lambda: leaky)
    with caplog.at_level(logging.DEBUG, logger="kubed.selenium_flow.core.pointer"):
        store.get("a")
        store.set("a", 1, 2)
        store.forget("a")
    assert len(caplog.records) == 3
    formatter = logging.Formatter()
    assert all("hunter2" not in formatter.format(r) for r in caplog.records)


class _Redis:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


def test_redis_round_trips_a_position_under_its_own_prefix():
    client = _Redis()
    store = RedisPointers(lambda: client, prefix="p:")
    store.set("abc", 12.5, 7.0)
    assert store.get("abc") == (12.5, 7.0)
    assert list(client.data) == ["p:abc"]


# ---- what an action does with it -----------------------------------------


class _Element(WebElement):
    """A real WebElement with a stub parent.

    Really one, because `ActionChains.double_click` type-checks its argument —
    so a duck-typed double would pass a test the browser would fail.
    """

    def __init__(self):
        super().__init__(None, "element-1")
        self.clicks = 0

    def click(self):
        self.clicks += 1


@pytest.fixture
def moving(actions, monkeypatch):
    """Record what `interact` asks the pointer to do, without a browser."""
    sent = []

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

        def execute(self, *_a, **_k):
            # What ActionChains.perform() reaches for. The gestures this
            # fixture does not fake still run for real up to the wire.
            return {"value": None}

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_element", lambda *a, **k: _Element()
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_shown",
        lambda *a, **k: browser.Found(_Element(), 0, 1),
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(_Element(), 0, 1),
    )

    def fake_move(driver, element, start=None, glide=False):
        sent.append({"start": start, "glide": glide})
        return {
            "at": (120.0, 80.0),
            "glided": bool(glide) and start is not None,
            "nudged": False,
            "unknown_start": bool(glide) and start is None,
        }

    monkeypatch.setattr(pointer, "move", fake_move)
    return sent


def test_a_click_leaves_the_pointer_on_what_it_clicked(actions, moving, monkeypatch):
    """Dr K's rule, and the thing WebDriver's element click does not do: it
    leaves the pointer where it was, measured on the live Grid."""
    clicked = []
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(
            type("E", (), {"click": lambda self: clicked.append(1)})(), 0, 1
        ),
    )
    actions.interact("abc", "click", selector={"css": "#go"})
    assert clicked == [1], "the element click still happens, and still first-class"
    assert len(moving) == 1, "and the pointer moved onto it before the click"
    assert actions.pointers.get("abc") == (120.0, 80.0)


def test_an_intercepted_click_names_the_match_and_probes_that_element(
    actions, moving, monkeypatch
):
    from selenium.common.exceptions import ElementClickInterceptedException

    seen = []

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, script, *args):
            seen.append(args)
            return {"reason": "unpainted", "detail": "rect.frame-background"}

    class _Blocked(_Element):
        def click(self):
            raise ElementClickInterceptedException(
                "element click intercepted: Element <g> is not clickable at point (1350, 546).\nmore"
            )

    el = _Blocked()
    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(el, 1, 2),
    )
    with pytest.raises(ElementClickInterceptedException) as refused:
        actions.interact("abc", "click", selector={"css": "g"})
    message = str(refused.value)
    assert (
        "element click intercepted: Element <g> is not clickable at point (1350, 546)."
        in message
    )
    assert (
        "The selector matched 2; this was [1], the first that could be used." in message
    )
    assert "paints nothing at its centre" in message
    assert (el,) in seen


@pytest.mark.parametrize("action", ["click", "double_click", "right_click", "hover"])
def test_every_pointer_gesture_moves_first(actions, moving, action):
    actions.interact("abc", action, selector={"css": "#go"})
    assert len(moving) == 1, action


def test_scroll_to_does_not_move_the_pointer(actions, moving):
    """It moves the PAGE. A pointer that followed a scroll_to would hover things
    on the way that nobody asked to hover."""
    result = actions.interact("abc", "scroll_to", selector={"css": "#go"})
    assert moving == []
    assert "glided" not in result


def test_a_glide_is_off_unless_asked_for(actions, moving):
    actions.interact("abc", "hover", selector={"css": "#go"})
    assert moving[0]["glide"] is False
    assert (
        actions.interact("abc", "hover", selector={"css": "#go"}, glide=True)["glided"]
        is True
    )


def test_the_first_glide_in_a_browser_is_a_jump_and_says_so(actions, moving):
    """Never a guessed start. The result has to admit the degrade, or a
    caller debugging a slider believes it sent movement it did not send."""
    result = actions.interact("abc", "hover", selector={"css": "#go"}, glide=True)
    assert result["glided"] is False
    assert "not known" in result["glide_note"]
    # And the next one has a start to plot from.
    assert (
        actions.interact("abc", "hover", selector={"css": "#go"}, glide=True)["glided"]
        is True
    )


@pytest.fixture
def lands(monkeypatch):
    """`pointer.move` answers with whatever a test sets on the returned dict."""
    answer = {
        "at": (10.0, 10.0),
        "glided": False,
        "nudged": False,
        "unknown_start": False,
    }
    monkeypatch.setattr(pointer, "move", lambda *a, **k: dict(answer))
    return answer


@pytest.mark.parametrize("action", ["hover", "scroll_to"])
def test_hover_and_scroll_to_wait_for_the_element_to_exist_only(
    actions, scripted, lands, action
):
    """Requiring clickability would refuse exactly the off-screen element
    scroll_to is for."""
    driver = scripted()
    actions.interact("abc", action, selector={"css": "#go"})
    assert ("find_elements", "css selector", "#go") in driver.log
    assert ("element", "is_displayed") not in driver.log


@pytest.mark.parametrize("action", ["click", "double_click", "right_click"])
def test_the_other_gestures_wait_for_the_element_to_be_clickable(
    actions, scripted, lands, action, monkeypatch
):
    class Chain:
        def __init__(self, driver):
            pass

        def __getattr__(self, name):
            return lambda *a, **k: self

    monkeypatch.setattr("kubed.selenium_flow.core.actions.ActionChains", Chain)
    driver = scripted()
    actions.interact("abc", action, selector={"css": "#go"})
    assert ("element", "is_displayed") in driver.log


def test_a_move_that_started_inside_the_target_says_it_stepped_out_first(
    actions, scripted, lands
):
    """Explains a hover that worked this time and did nothing last time."""
    scripted()
    lands["nudged"] = True
    result = actions.interact("abc", "hover", selector={"css": "#go"})
    assert result["nudged"] is True


@pytest.mark.parametrize(
    "key",
    [
        pytest.param(
            "nudged",
            id="a-move-that-started-outside-the-target-does-not-mention-a-nudge",
        ),
        pytest.param("glide_note", id="a-jump-that-was-asked-for-has-no-note"),
    ],
)
def test_a_move_that_needed_no_help_says_nothing_about_it(
    actions, scripted, lands, key
):
    scripted()
    assert key not in actions.interact("abc", "hover", selector={"css": "#go"})


def test_an_element_no_path_can_be_plotted_to_says_this_was_a_jump(
    actions, scripted, lands
):
    scripted()
    lands["unglideable"] = True
    result = actions.interact("abc", "hover", selector={"css": "#go"}, glide=True)
    assert (
        "does not fit in the window even scrolled to the middle" in result["glide_note"]
    )
    assert result["glided"] is False


def test_a_glide_that_was_not_delivered_for_another_reason_says_so_plainly(
    actions, scripted, lands
):
    scripted()
    result = actions.interact("abc", "hover", selector={"css": "#go"}, glide=True)
    assert result["glide_note"] == "this was a jump"


def test_a_move_that_cannot_be_sent_costs_the_position_and_not_the_gesture(
    actions, monkeypatch
):
    """New work in front of gestures that already worked. An element WebDriver
    will not move to - one taller than the window is the usual case - must not
    take a click that would have succeeded."""
    clicked = []

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(
            type("E", (), {"click": lambda self: clicked.append(1)})(), 0, 1
        ),
    )
    actions.pointers.set("abc", 5, 5)

    def explodes(*_a, **_k):
        raise RuntimeError("move target out of bounds")

    monkeypatch.setattr(pointer, "move", explodes)
    result = actions.interact("abc", "click", selector={"css": "#go"})
    assert clicked == [1], "the click still happened"
    assert "glided" not in result
    assert actions.pointers.get("abc") is None, "a stale origin is worse than none"


def test_a_hover_falls_back_to_the_old_gesture_when_the_move_fails(
    actions, monkeypatch
):
    """For a hover the move IS the action, so a failed move must not mean a
    hover that never happened."""
    performed = []

    class _Chain:
        def __init__(self, _driver):
            pass

        def move_to_element(self, _element):
            performed.append("move_to_element")
            return self

        def perform(self):
            performed.append("perform")

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

        def execute(self, *_a, **_k):
            # What ActionChains.perform() reaches for. The gestures this
            # fixture does not fake still run for real up to the wire.
            return {"value": None}

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_element", lambda *a, **k: _Element()
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_shown",
        lambda *a, **k: browser.Found(_Element(), 0, 1),
    )
    monkeypatch.setattr("kubed.selenium_flow.core.actions.ActionChains", _Chain)
    monkeypatch.setattr(
        pointer, "move", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no"))
    )
    actions.interact("abc", "hover", selector={"css": "#go"})
    assert performed == ["move_to_element", "perform"]


def test_opening_a_browser_forgets_where_the_pointer_was(actions, monkeypatch):
    """A new browser's pointer is at (0,0) and nothing we sent put it there."""

    class _Driver:
        session_id = "new"
        current_window_handle = "w1"  # a new browser's one tab

        def get_window_size(self):
            return {"width": 800, "height": 600}

        def set_window_size(self, *_):
            pass

    monkeypatch.setattr(actions.grid, "open", lambda name=None, **_: _Driver())
    actions.pointers.set("new", 400, 300)
    actions.open_session()
    assert actions.pointers.get("new") is None


# ---- drag: the arguments it refuses --------------------------------------


def test_a_drag_with_no_destination_is_refused_before_the_browser_is_touched(actions):
    with pytest.raises(ValueError, match="destination is required"):
        actions.drag("abc", selector={"css": "#card"})


def test_a_drag_with_two_kinds_of_destination_is_refused(actions):
    with pytest.raises(ValueError, match="never both"):
        actions.drag("abc", selector={"css": "#card"}, to={"css": "#done"}, by_x=10)


def test_a_drag_to_where_it_already_is_is_refused(actions):
    with pytest.raises(ValueError, match="already is"):
        actions.drag("abc", selector={"css": "#card"}, by_x=0, by_y=0)


def test_a_source_the_pointer_cannot_reach_is_the_callers_to_fix(actions, monkeypatch):
    """400, not 500: it describes a geometry the caller can fix - resize,
    scroll, grab a smaller handle - and a 500 tells a workflow with
    Retry-On-Fail to send the identical drag again (Copilot, #31)."""
    from kubed.selenium_flow.errors import status_for

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(_Element(), 0, 1),
    )
    monkeypatch.setattr(actions, "_move_onto", lambda *a, **k: None)

    with pytest.raises(ValueError) as refused:
        actions.drag("abc", selector={"css": "#card"}, to={"css": "#done"})
    assert status_for(refused.value) == 400
    assert "resize" in str(refused.value)


# ---- against a real browser ----------------------------------------------
#
# Everything above fakes the WebDriver call. These are the tests that prove the
# call itself, so they need a Grid: marked
# `integration` and skipped without `GRID_URL`.

GRID_URL = os.environ.get("GRID_URL", "")

LIVE_PAGE = (
    "<style>body{margin:0}"
    "#a{position:absolute;left:20px;top:20px;width:60px;height:60px;background:#ccc}"
    "#b{position:absolute;left:600px;top:400px;width:60px;height:60px;background:#8cf}"
    "#cover{position:fixed;left:0;top:0;width:100%;height:200px;background:#eee}"
    "</style>"
    "<div id=a>A</div><div id=b>B</div><div id=cover>cookies</div>"
    "<script>"
    "window.moves=[];window.overs=0;window.clicked=0;"
    "document.addEventListener('pointermove',e=>window.moves.push([e.clientX,e.clientY]));"
    "document.getElementById('b').addEventListener('mouseover',()=>window.overs++);"
    "document.getElementById('b').addEventListener('click',()=>window.clicked++);"
    "</script>"
)

DRAG_PAGE = (
    "<style>body{margin:0}"
    "#src{position:absolute;left:20px;top:20px;width:80px;height:80px;background:#fc8}"
    "#dst{position:absolute;left:400px;top:300px;width:160px;height:160px;background:#cfc}"
    "</style>"
    "<div id=src>drag me</div><div id=dst>drop here</div>"
    "<input id=slider type=range min=0 max=100 value=0 "
    "style='position:absolute;left:20px;top:500px;width:300px'>"
    "<script>"
    "window.log=[];window.down=0;window.up=0;window.moves=0;"
    "document.addEventListener('pointermove',()=>window.moves++);"
    "src.addEventListener('pointerdown',()=>window.down++);"
    "document.addEventListener('pointerup',()=>window.up++);"
    "for (const n of ['dragstart','dragend']) src.addEventListener(n,e=>window.log.push(n));"
    "for (const n of ['dragover','drop']) dst.addEventListener(n,e=>{e.preventDefault();"
    "window.log.push(n)});"
    "</script>"
)


@pytest.fixture
def live(request):
    """A real browser on a page that logs every pointer event it receives."""
    from kubed.selenium_flow.core.actions import Actions
    from kubed.selenium_flow.core.browser import Grid

    page = getattr(request, "param", LIVE_PAGE)
    actions = Actions(Grid(GRID_URL))
    session = actions.open_session(
        url="data:text/html," + quote(page), width=900, height=700
    )["session_id"]
    try:
        yield actions, session
    finally:
        actions.end_browser(session)


needs_grid = pytest.mark.skipif(
    not GRID_URL, reason="needs a Selenium Grid; set GRID_URL"
)


@pytest.mark.integration
@needs_grid
def test_a_jump_delivers_one_move_and_a_glide_delivers_many(live):
    """Chrome does not interpolate: a pointerMove with a duration waits out the
    duration and delivers a single event, so anything watching movement sees a
    teleport. Many small moves in one sequence is the whole mechanism."""
    actions, session = live
    driver = actions.grid.reconnect(session)

    actions.interact(session, "hover", selector={"css": "#a"})
    driver.execute_script("window.moves = [];")
    actions.interact(session, "hover", selector={"css": "#b"})
    jumped = driver.execute_script("return window.moves.length")

    actions.interact(session, "hover", selector={"css": "#a"})
    driver.execute_script("window.moves = [];")
    result = actions.interact(session, "hover", selector={"css": "#b"}, glide=True)
    glided = driver.execute_script("return window.moves.length")

    assert result["glided"] is True
    assert glided > jumped
    assert glided >= pointer.MIN_STEPS


@pytest.mark.integration
@needs_grid
def test_a_glide_ends_on_the_element_it_was_aimed_at(live):
    actions, session = live
    driver = actions.grid.reconnect(session)
    actions.interact(session, "hover", selector={"css": "#a"})
    actions.interact(session, "hover", selector={"css": "#b"}, glide=True)
    assert driver.execute_script("return window.moves.slice(-1)[0]") == [630, 430]


@pytest.mark.integration
@needs_grid
def test_hovering_what_the_pointer_is_already_on_still_fires_mouseover(live):
    """The reason for the nudge: no movement means no
    `mouseover`, and the step reported `ok` either way. Measured twice, on both
    browsers, before this existed."""
    actions, session = live
    driver = actions.grid.reconnect(session)

    actions.interact(session, "hover", selector={"css": "#b"})
    driver.execute_script("window.overs = 0;")
    result = actions.interact(session, "hover", selector={"css": "#b"})

    assert result["nudged"] is True
    assert driver.execute_script("return window.overs") == 1


@pytest.mark.integration
@needs_grid
def test_after_a_click_the_pointer_is_on_what_was_clicked(live):
    """Dr K's rule. WebDriver's element click leaves the pointer where it was,
    so this is the move in front of it doing the work — and the element click
    is still the one that happens, which the next test is about."""
    actions, session = live
    driver = actions.grid.reconnect(session)

    actions.interact(session, "hover", selector={"css": "#a"})
    actions.interact(session, "click", selector={"css": "#b"})
    assert driver.execute_script("return window.clicked") == 1
    # `elementFromPoint` at the pointer's last known position is the only way
    # to ask the page where it is: WebDriver has no such command.
    at = actions.pointers.get(session)
    under = driver.execute_script(
        "return document.elementFromPoint(arguments[0], arguments[1]).id;", *at
    )
    assert under == "b"


@pytest.mark.integration
@needs_grid
def test_a_covered_click_is_still_refused_loudly(live):
    """The reason the click stays WebDriver's element click. A pointer-action
    click would press the overlay and report success."""
    from selenium.common.exceptions import ElementClickInterceptedException

    actions, session = live
    driver = actions.grid.reconnect(session)
    driver.execute_script(
        "document.getElementById('b').style.top = '40px';"
        "document.getElementById('b').style.left = '40px';"
    )
    with pytest.raises(ElementClickInterceptedException) as refused:
        actions.interact(session, "click", selector={"css": "#b"})
    assert "div#cover is on top of it" in str(refused.value)
    assert "like a cookie banner or an overlay" in str(
        refused.value
    )  # #cover is position:fixed
    assert driver.execute_script("return window.clicked") == 0


@pytest.mark.integration
@needs_grid
def test_gliding_to_something_below_the_fold_still_glides(live):
    """Every point on a path is a coordinate, and a coordinate outside the
    window is an error rather than a scroll — so a path plotted to an element
    below the fold was a sequence WebDriver rejected, taking the whole move
    with it (Copilot, #31). The target is scrolled into view before the path is
    plotted."""
    actions, session = live
    driver = actions.grid.reconnect(session)
    driver.execute_script(
        "const far = document.createElement('div');"
        "far.id = 'far'; far.textContent = 'far';"
        "far.style.cssText = 'position:absolute;left:100px;top:3000px;"
        "width:80px;height:40px;background:#fca';"
        "document.body.appendChild(far);"
        "document.body.style.height = '4000px';"
    )
    actions.interact(session, "hover", selector={"css": "#a"})
    driver.execute_script("window.moves = [];")

    result = actions.interact(session, "hover", selector={"css": "#far"}, glide=True)

    assert result["glided"] is True, result.get("glide_note")
    assert driver.execute_script("return window.moves.length") >= pointer.MIN_STEPS
    # And it ended on the element, not at some clamped edge.
    at = actions.pointers.get(session)
    under = driver.execute_script(
        "return document.elementFromPoint(arguments[0], arguments[1]).id;", *at
    )
    assert under == "far"


@pytest.mark.integration
@needs_grid
def test_a_click_that_cannot_glide_still_clicks(live):
    """The degrade has to be the glide, never the gesture."""
    actions, session = live
    driver = actions.grid.reconnect(session)
    driver.execute_script(
        "const tall = document.createElement('div');"
        "tall.id = 'tall';"
        "tall.style.cssText = 'position:absolute;left:0;top:0;width:100%;"
        "height:5000px;background:rgba(0,0,0,0.02)';"
        "tall.addEventListener('click', () => window.clicked++);"
        "document.body.appendChild(tall);"
    )
    actions.interact(session, "hover", selector={"css": "#a"})
    result = actions.interact(session, "click", selector={"css": "#tall"}, glide=True)
    assert driver.execute_script("return window.clicked") == 1
    if not result["glided"]:
        assert "jump" in result["glide_note"]


@pytest.mark.integration
@needs_grid
@pytest.mark.parametrize("live", [DRAG_PAGE], indirect=True, ids=["drag-page"])
def test_a_drag_presses_travels_and_releases(live):
    actions, session = live
    driver = actions.grid.reconnect(session)
    driver.execute_script("window.moves = 0;")

    result = actions.drag(session, selector={"css": "#src"}, to={"css": "#dst"})

    assert driver.execute_script("return window.down") == 1
    assert driver.execute_script("return window.up") == 1
    assert driver.execute_script("return window.moves") > 1, "the travel was stepped"
    assert result["to"] == {"x": 480, "y": 380}


@pytest.mark.integration
@needs_grid
@pytest.mark.parametrize("live", [DRAG_PAGE], indirect=True, ids=["drag-page"])
def test_a_drag_by_an_offset_moves_a_range_slider(live):
    """The case `execute_script` cannot do: a slider only responds to real
    pointer input, which is why the pilot asked for incremental movement."""
    actions, session = live
    driver = actions.grid.reconnect(session)
    assert driver.execute_script("return slider.value") == "0"

    actions.drag(session, selector={"css": "#slider"}, by_x=100)

    assert int(driver.execute_script("return slider.value")) > 50


@pytest.mark.integration
@needs_grid
@pytest.mark.parametrize("live", [DRAG_PAGE], indirect=True, ids=["drag-page"])
def test_a_destination_outside_the_window_stops_at_the_edge_rather_than_failing(live):
    actions, session = live
    driver = actions.grid.reconnect(session)
    # The window is 900 wide and the viewport is not: a scrollbar is the
    # difference, which is why the edge is asked for rather than assumed.
    edge = driver.execute_script("return window.innerWidth;") - 1
    result = actions.drag(session, selector={"css": "#src"}, by_x=5000)
    assert "clamped" in result
    assert result["to"]["x"] == edge


def test_the_pointer_store_is_built_from_the_workspace_store():
    """Not from a second reading of the environment. An injected Redis store
    with a memory environment would otherwise share workspace mappings and keep
    pointers process-local, so a glide on another replica silently starts as a
    jump (Copilot, #31)."""
    from kubed.selenium_flow.workspace.store import MemoryStore, RedisStore

    assert pointer.matching(MemoryStore()).kind == "memory"

    client = _Redis()
    paired = pointer.matching(RedisStore(client, prefix="sf:", ttl=99))
    assert paired.kind == "redis"
    paired.set("abc", 1, 2)
    # Same client, and a prefix derived from the store's own.
    assert list(client.data) == ["sf:pointer:abc"]


def test_a_server_given_a_shared_store_shares_its_pointers_too():
    """Through the constructor, which is where the mismatch actually lived."""
    from kubed.selenium_flow.server import SeleniumMCP
    from kubed.selenium_flow.workspace.store import RedisStore

    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}},
        store=RedisStore(_Redis(), prefix="sf:"),
    )
    assert server.actions.pointers.kind == "redis"


def test_an_injected_workspace_store_can_bring_a_matching_pointer_store():
    """The two are one decision. A caller that hands in a shared workspace store
    while the environment says memory would otherwise share workspace mappings
    across replicas and keep pointers local — and a cross-replica glide would
    silently degrade to a jump (Copilot, #31)."""
    from kubed.selenium_flow.server import SeleniumMCP
    from kubed.selenium_flow.workspace.store import MemoryStore

    mine = MemoryPointers()
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}},
        store=MemoryStore(),
        pointers=mine,
    )
    assert server.actions.pointers is mine


def test_a_dead_browser_during_a_move_is_not_reported_as_bad_geometry(
    actions, monkeypatch
):
    """`_move_onto` swallows a failed move so the gesture still runs, and that
    is right for geometry — but a dead browser has its own status and its own
    fix (404, "call /browser/open"). Swallowing it turned `drag` into a 400
    telling the caller their element was the wrong shape (Copilot, #31)."""
    from selenium.common.exceptions import InvalidSessionIdException

    from kubed.selenium_flow.errors import status_for

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(_Element(), 0, 1),
    )
    monkeypatch.setattr(
        pointer,
        "move",
        lambda *a, **k: (_ for _ in ()).throw(InvalidSessionIdException("gone")),
    )

    with pytest.raises(InvalidSessionIdException) as dead:
        actions.drag("abc", selector={"css": "#card"}, to={"css": "#done"})
    assert status_for(dead.value) == 404


def test_the_pointer_store_keeps_the_workspace_stores_retention():
    """Both backends expose `ttl` now. The memory path used to fall back to its
    own default, so a server configured for minutes held a pointer for a day
    (Copilot, #31)."""
    from kubed.selenium_flow.workspace.store import MemoryStore, RedisStore

    assert pointer.matching(MemoryStore(ttl=60))._ttl == 60
    assert pointer.matching(RedisStore(_Redis(), ttl=60))._ttl == 60


def test_a_custom_store_without_a_ttl_still_starts_the_server():
    """`SeleniumMCP` takes an injected store, and `WorkspaceStore` is a Protocol —
    so a store written before `ttl` joined the contract is still a valid one.
    Reading it directly turned that into a server that would not start
    (Copilot, #32). The contract asks for it; the fallback is for the ones that
    predate it."""
    from kubed.selenium_flow.server import SeleniumMCP
    from kubed.selenium_flow.workspace.store import Workspace

    class _Minimal:
        """Exactly the protocol as it was: kind, and the CRUD."""

        kind = "memory"

        def __init__(self):
            self._data: dict = {}

        def get(self, key):
            return self._data.get(key)

        def set(self, key, record: Workspace):
            self._data[key] = record

        def delete(self, key):
            self._data.pop(key, None)

        def records(self):
            return dict(self._data)

        def owners(self):
            return {}

    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}}, store=_Minimal()
    )
    assert server.actions.pointers.kind == "memory"


# ---- a page that repaints under the action --------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda actions: actions.interact("abc", "click", selector={"css": "#row"}),
        lambda actions: actions.write("abc", "hello", selector={"css": "#row"}),
    ],
    ids=["interact", "write"],
)
def test_an_element_replaced_under_the_action_is_found_again(
    actions, monkeypatch, call
):
    """Found by the admin UI's own workspace list, which repaints on a two-second
    poll: the row was replaced between the wait and the click, and WebDriver
    called that a stale reference. Nothing was wrong with the selector — the
    element it found simply was not on the page any more — so the pair is
    retried together, once.
    """
    from selenium.common.exceptions import StaleElementReferenceException

    class _Typed(_Element):
        """Enough element for both actions, without a real browser behind it."""

        def send_keys(self, *_a):
            return None

        def clear(self):
            return None

        def get_attribute(self, _name):
            return "hello"

    class _Stale(_Typed):
        def click(self):
            raise StaleElementReferenceException("gone")

        def clear(self):
            raise StaleElementReferenceException("gone")

        def send_keys(self, *_a):
            raise StaleElementReferenceException("gone")

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

        def execute(self, *_a, **_k):
            return {"value": None}

    found = []

    def finding(*_a, **_k):
        # Stale the first time, ordinary the second — a page that repainted once.
        found.append(1)
        return _Stale() if len(found) == 1 else _Typed()

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(actions, "_move_onto", lambda *a, **k: None)
    monkeypatch.setattr("kubed.selenium_flow.core.browser.wait_for_element", finding)
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(finding(), 0, 1),
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_shown",
        lambda *a, **k: browser.Found(finding(), 0, 1),
    )
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.settled", lambda *a, **k: None
    )

    call(actions)
    assert len(found) == 2, "it reused the dead reference instead of finding it again"


def test_an_element_that_keeps_going_stale_is_reported_rather_than_looped(
    actions, monkeypatch
):
    """Once, not until it works. A page that replaces an element faster than we
    can act on it is a real finding, and a loop would bury it as a slow call."""
    from selenium.common.exceptions import StaleElementReferenceException

    class _AlwaysStale(_Element):
        def click(self):
            raise StaleElementReferenceException("gone")

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, *_a, **_k):
            return None

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr(actions, "_move_onto", lambda *a, **k: None)
    monkeypatch.setattr(
        "kubed.selenium_flow.core.browser.wait_for_clickable",
        lambda *a, **k: browser.Found(_AlwaysStale(), 0, 1),
    )
    with pytest.raises(StaleElementReferenceException):
        actions.interact("abc", "click", selector={"css": "#row"})


# ---- what received a click (spec 2026-11-13, rulings 13 and 14) ----------


@pytest.fixture
def receiving(actions, moving, monkeypatch):
    """`interact` with a receiver script that answers ``answer["hit"]``, and an
    ``order`` recording the receiver read against the gesture."""
    from kubed.selenium_flow.core import probe
    from tests.test_probe import HIT

    state = {
        "hit": {**HIT, "element": "rect.bg", "depth": 10, "painted": True},
        "order": [],
        "scripts": [],
    }

    class _Driver:
        current_url = "https://example.test/"
        title = "t"

        def execute_script(self, script, *args):
            state["scripts"].append(script)
            if script is probe.RECEIVER_JS:
                state["order"].append("receiver")
                return state["hit"]
            return None

        def execute(self, *_a, **_k):
            return {"value": None}

    class _El(_Element):
        def click(self):
            state["order"].append("click")

    class Chain:
        def __init__(self, driver):
            pass

        def perform(self):
            state["order"].append("perform")
            return self

        def __getattr__(self, name):
            return lambda *a, **k: self

    monkeypatch.setattr(actions, "_at", lambda *a, **k: _Driver())
    monkeypatch.setattr("kubed.selenium_flow.core.actions.ActionChains", Chain)
    for wait in ("wait_for_clickable", "wait_for_shown"):
        monkeypatch.setattr(
            f"kubed.selenium_flow.core.browser.{wait}",
            lambda *a, **k: browser.Found(_El(), 0, 1),
        )
    return state


@pytest.mark.parametrize("action", ["click", "double_click", "right_click"])
def test_each_click_gesture_says_what_received_it(actions, receiving, action):
    result = actions.interact("abc", action, selector={"css": "#go"})
    assert result["received_by"] == {"element": "rect.bg", "depth": 10, "painted": True}
    assert "warning" in result


def test_a_double_click_onto_a_cover_is_reported_not_refused(actions, receiving):
    from tests.test_probe import OUT

    receiving["hit"] = OUT
    result = actions.interact("abc", "double_click", selector={"css": "#go"})
    assert result["received_by"]["depth"] is None
    assert result["warning"].startswith("The double-click went to rect#hot")


@pytest.mark.parametrize("action", ["hover", "scroll_to"])
def test_hover_and_scroll_to_report_no_receiver(actions, receiving, action):
    from kubed.selenium_flow.core import probe

    result = actions.interact("abc", action, selector={"css": "#go"})
    assert "received_by" not in result
    assert probe.RECEIVER_JS not in receiving["scripts"]


@pytest.mark.parametrize(
    "action,gesture", [("click", "click"), ("double_click", "perform")]
)
def test_the_receiver_is_read_before_the_gesture(actions, receiving, action, gesture):
    actions.interact("abc", action, selector={"css": "#go"})
    assert receiving["order"] == ["receiver", gesture]
