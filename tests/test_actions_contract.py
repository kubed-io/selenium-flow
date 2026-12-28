"""What the browser layer promises that nothing else pinned.

Every other test stubs `act` or `_at`, so the behaviour *around* the driver —
what each action reports, what it refuses before touching the browser, what it
restores in a `finally` — could change without a test noticing. These go through
the real `Actions` against a `ScriptedDriver` that remembers every call, so a
refactor of the recipe every action shares (reconnect, maybe navigate, wait, act,
report) is provable rather than hoped for.
"""

import contextlib
import re
import tempfile
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from selenium.common.exceptions import (
    StaleElementReferenceException,
    UnexpectedAlertPresentException,
)
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import wait as selenium_wait

from kubed.selenium_flow.core import browser
from kubed.selenium_flow.core.actions import EXTRACT_JS, FIELD_LENGTH
from kubed.selenium_flow.core.browser import NAVIGATION_SETTLE
from kubed.selenium_flow.errors import status_for
from kubed.selenium_flow.faults import SiteRefused
from kubed.selenium_flow.flows.places import parse_site
from kubed.selenium_flow.workspace.sites import SitesRule

from .fakes import CountingDriver, ScriptedDriver, ScriptedElement

pytestmark = pytest.mark.unit

PAGE = "https://example.test/"
BOTH = {"css": "a", "xpath": "//a"}


# ---- X1: a dialog is state, never an error ----------------------------------

DIALOG = "Are you sure?"

EVERY_ACTION = {
    "navigate": lambda a: a.navigate("abc", PAGE),
    "interact": lambda a: a.interact("abc", "click", selector={"css": "#go"}),
    "write": lambda a: a.write("abc", "hi", selector={"css": "#q"}),
    "press_key": lambda a: a.press_key("abc", "Tab"),
    "extract": lambda a: a.extract("abc", selector={"css": "#x"}),
    "execute_script": lambda a: a.execute_script("abc", "return 1"),
    "assert": lambda a: a.assert_("abc", "return true", wait_timeout=0),
    "resize": lambda a: a.resize("abc", width=500),
    "frame": lambda a: a.frame("abc", "default"),
    "tab": lambda a: a.tab("abc"),
    "dialog": lambda a: a.dialog("abc", "read"),
    "screenshot": lambda a: a.screenshot("abc", save=False),
}


@pytest.mark.parametrize("name", sorted(EVERY_ACTION))
def test_an_open_dialog_is_reported_as_page_state_and_never_raised(
    actions, scripted, pointer_lands, name
):
    """The click landed and opened a prompt: failing the action for that would
    report a success as a failure, and the caller learns from `dialog` what to do."""
    driver = scripted(
        dialog=DIALOG, scripts={"readyState": "complete", "return true": True}
    )
    if name == "navigate":
        # A driver loads nothing under a dialog: the page it loads opens one.
        driver.__dict__["dialog"] = None
        driver.__dict__["get"] = lambda url: driver.__dict__.update(dialog=DIALOG)
    result = EVERY_ACTION[name](actions)
    assert result["url"] is None and result["title"] is None
    assert result["dialog"] == DIALOG
    assert "answer it with dialog" in result["hint"]


# ---- K6: settling is allowed to expire ---------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """Selenium's wait loop on a clock that only moves when it sleeps."""
    now = [0.0]
    monkeypatch.setattr(
        selenium_wait,
        "time",
        SimpleNamespace(
            monotonic=lambda: now[0],
            sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        ),
    )
    return now


def test_settling_on_a_page_that_never_navigates_expires_quietly(scripted, clock):
    """A form handled in JavaScript never goes stale, and that is the common
    case for Enter: expiring after NAVIGATION_SETTLE is an answer, not a fault."""
    driver = scripted()
    assert browser.settled(driver, driver.element) is None
    assert NAVIGATION_SETTLE <= clock[0] < NAVIGATION_SETTLE + 0.1
    assert not any("readyState" in str(e) for e in driver.log)


def test_settling_waits_for_the_new_document_once_the_old_one_is_gone(scripted, clock):
    driver = scripted(scripts={"readyState": "complete"})
    driver.element.fail_on["is_enabled"] = StaleElementReferenceException()
    browser.settled(driver, driver.element)
    assert any("readyState" in str(e) for e in driver.log)
    assert clock[0] < NAVIGATION_SETTLE


def test_settling_survives_the_session_going_away_mid_wait(scripted, clock):
    driver = scripted()
    driver.element.fail_on["is_enabled"] = RuntimeError("session gone")
    assert browser.settled(driver, driver.element) is None


# ---- #139: a same-document navigation reports its route's title ------------

LOGIN = "https://app.test/#/auth/login"
DASHBOARD = "https://app.test/#/dashboard/recent"
# Another document with the same title as the login screen: only `timeOrigin`
# tells that move from a route change.
SIGN_IN = "https://other.test/login"
# A docs page that moves within itself without changing screen (#142): an anchor,
# a query mirrored by `replaceState`, a trailing slash. Same title.
DOCS = "https://app.test/docs"
SAME_SCREEN = [
    "https://app.test/docs#section",
    "https://app.test/docs?q=selenium",
    "https://app.test/docs/",
]
# Moves to another screen without a new document: a path, a hashbang route.
SCREENS = {
    "https://app.test/docs/intro": "Intro",
    "https://app.test/docs#!/guide": "Guide",
}
# Penpot keeps the open file in its hash route's query, and titles the page by it.
FILE_A = "https://app.test/#/workspace?team-id=T&file-id=A"
FILE_B = "https://app.test/#/workspace?team-id=T&file-id=B"
ROUTE_TITLES = {
    LOGIN: "Login",
    DASHBOARD: "Dashboard",
    PAGE: "Example",
    SIGN_IN: "Login",
    DOCS: "Docs",
    FILE_A: "File A",
    FILE_B: "File B",
    **dict.fromkeys(SAME_SCREEN, "Docs"),
    **SCREENS,
}


class _RouterElement(ScriptedElement):
    """A link whose click runs the app's router: `pushState`, no new document."""

    def __init__(self, driver):
        super().__init__(driver.log)
        self._driver = driver

    def click(self):
        super().click()
        self._driver.route(DASHBOARD)


class Router(CountingDriver):
    """A hash-routed app. A move that keeps the document keeps `timeOrigin`,
    and the router sets the new route's title only ``late`` title reads after
    the URL changed (never, when ``late`` is None). A move to another document
    gets a new `timeOrigin` and its title at once. Any script that reads
    `timeOrigin` is answered with where the document is; ``broken`` makes every
    script fail instead."""

    def __init__(self, late=3, broken=False, **settings):
        super().__init__(url=LOGIN, title="Login", **settings)
        d = self.__dict__
        d["origin"], d["late"], d["broken"], d["pending"] = 1000.25, late, broken, None
        d["element"] = _RouterElement(self)

    def route(self, url):
        """A same-document navigation: the URL first, the title later."""
        self.__dict__["_url"] = url
        self.__dict__["pending"] = [ROUTE_TITLES[url], self.late]

    def get(self, url):
        self.log.append(("get", url))
        if url.split("#")[0] == self._url.split("#")[0]:
            self.route(url)
        else:
            d = self.__dict__
            d["_url"], d["_title"], d["origin"] = url, ROUTE_TITLES[url], 2000.5

    @property
    def title(self):
        title = ScriptedDriver.title.fget(self)
        pending = self.pending
        if pending and pending[1] is not None:
            pending[1] -= 1
            if pending[1] <= 0:
                self.__dict__["_title"], self.__dict__["pending"] = pending[0], None
        return title

    def execute_script(self, script, *args):
        self.log.append(("execute_script", script))
        if self.broken:
            raise RuntimeError("the script could not run")
        if self.dialog is not None:
            raise UnexpectedAlertPresentException("dialog open")
        moved = re.search(r"history\.replaceState\(null, '', '([^']*)'\)", script)
        if moved:
            self.route(moved[1])
            return None
        if "location.hash" in script:
            self.route(DASHBOARD)
            return None
        if "timeOrigin" in script:
            url = self.__dict__.get("href", self._url)
            return {"origin": self.origin, "url": url, "title": self._title}
        return None

    def title_reads(self):
        return sum(1 for entry in self.log if entry == ("title",))


@pytest.fixture
def router(actions, monkeypatch):
    def use(**settings):
        driver = Router(**settings)
        monkeypatch.setattr(actions.grid, "reconnect", driver.reconnect)
        return driver

    return use


def test_navigate_to_another_route_reports_that_routes_title(actions, router, clock):
    """Reproduces #139: the URL changes at once and the router sets the title
    afterwards, so a read straight after `get` names the screen just left."""
    router()
    result = actions.navigate("abc", DASHBOARD)
    assert result == {"url": DASHBOARD, "title": "Dashboard"}
    assert clock[0] < browser.TITLE_SETTLE


def test_a_click_that_pushes_a_route_reports_that_routes_title(
    actions, router, clock, pointer_lands
):
    router()
    result = actions.interact("abc", "click", selector={"css": "a"})
    assert (result["url"], result["title"]) == (DASHBOARD, "Dashboard")


def test_a_script_that_sets_the_hash_reports_the_new_routes_title(
    actions, router, clock
):
    router()
    result = actions.execute_script("abc", "location.hash = '#/dashboard/recent'")
    assert (result["url"], result["title"]) == (DASHBOARD, "Dashboard")


def test_an_assertion_names_the_route_it_ended_on(actions, router, clock):
    """`assert` reads the page itself, through `at.state`, and gets the wait too."""
    driver = router()
    original = driver.execute_script

    def script(source, *args):
        if source.strip().startswith("return true"):
            driver.route(DASHBOARD)
            driver.log.append(("execute_script", source))
            return True
        return original(source, *args)

    driver.__dict__["execute_script"] = script
    result = actions.assert_("abc", "return true", wait_timeout=0)
    assert (result["url"], result["title"]) == (DASHBOARD, "Dashboard")


def test_a_full_page_load_does_not_wait_for_the_title(actions, router, clock):
    """A new document has a new `timeOrigin`: today's answer, with no wait."""
    driver = router()
    result = actions.navigate("abc", PAGE)
    assert result == {"url": PAGE, "title": "Example"}
    assert clock[0] == 0
    assert driver.title_reads() == 1


def test_a_call_that_leaves_the_url_alone_does_not_wait(actions, router, clock):
    driver = router()
    result = actions.extract("abc", selector={"css": "#x"})
    assert (result["url"], result["title"]) == (LOGIN, "Login")
    assert clock[0] == 0
    assert driver.title_reads() == 1


def test_a_route_that_keeps_its_title_is_answered_within_the_bound(
    actions, router, clock
):
    """A route may keep its title: expiring is an ordinary answer, not an error."""
    router(late=None)
    result = actions.navigate("abc", DASHBOARD)
    assert result == {"url": DASHBOARD, "title": "Login"}
    assert browser.TITLE_SETTLE <= clock[0] < browser.TITLE_SETTLE + 0.1


def test_a_new_document_with_the_same_title_does_not_wait(actions, router, clock):
    """The URL moved and the title did not, but `timeOrigin` says a new
    document loaded: its title is already its own."""
    driver = router()
    result = actions.navigate("abc", SIGN_IN)
    assert result == {"url": SIGN_IN, "title": "Login"}
    assert clock[0] == 0
    assert driver.title_reads() == 1


def test_a_url_spelt_differently_by_the_page_does_not_wait(actions, router, clock):
    """WebDriver's URL and `location.href` naming the same place two ways is
    not a move: the page's own spelling is asked before anything waits."""
    driver = router()
    driver.__dict__["href"] = LOGIN
    driver.__dict__["_url"] = "https://app.test/#/auth/log%69n"
    actions.extract("abc", selector={"css": "#x"})
    assert clock[0] == 0
    assert driver.title_reads() == 1


@pytest.mark.parametrize(
    "answer",
    [
        None,  # in a frame
        "https://app.test/",
        {"origin": True, "url": LOGIN, "title": "Login"},
        {"origin": 5, "url": LOGIN},
        {"origin": "5", "url": LOGIN, "title": "Login"},
    ],
)
def test_a_document_that_cannot_be_told_is_none(scripted, answer):
    driver = scripted(scripts={"timeOrigin": answer})
    assert browser.document(driver) is None


@pytest.mark.parametrize("origin", [1731520000123, 1731520000123.456])
def test_a_document_is_told_by_its_time_origin(scripted, origin):
    answer = {"origin": origin, "url": LOGIN, "title": "Login"}
    driver = scripted(scripts={"timeOrigin": answer})
    assert browser.document(driver) == answer


def test_a_failing_read_neither_waits_nor_fails_the_call(actions, router, clock):
    router(broken=True)
    result = actions.navigate("abc", DASHBOARD)
    assert result == {"url": DASHBOARD, "title": "Login"}
    assert clock[0] == 0


def test_an_open_dialog_neither_waits_nor_fails_the_call(actions, router, clock):
    driver = router()
    driver.__dict__["dialog"] = DIALOG
    result = actions.navigate("abc", DASHBOARD)
    assert result["dialog"] == DIALOG
    assert clock[0] == 0


def _at(driver, url):
    driver.__dict__["_url"], driver.__dict__["_title"] = url, ROUTE_TITLES[url]


def _move(to):
    return f"history.replaceState(null, '', '{to}')"


@pytest.mark.parametrize(
    ("url", "seen"),
    [
        ("https://app.test/docs", ("/docs", "")),
        ("https://app.test/docs/#", ("/docs", "")),
        ("https://app.test/docs#section", ("/docs", "")),
        ("https://app.test/docs?q=a#home", ("/docs", "")),
        ("https://app.test/#/", ("", "")),
        ("https://app.test/#/items/?id=2", ("", "/items?id=2")),
        ("https://app.test/#/items/", ("", "/items")),
        ("https://app.test/#!/guide", ("", "/guide")),  # the `!` is dropped (#137)
        ("https://app.test/#!/items/?id=2", ("", "/items?id=2")),
        ("http://[::1", ("http://[::1", "")),  # will not parse: itself
    ],
)
def test_a_screen_is_the_path_and_the_hash_route(url, seen):
    assert browser.screen(url) == seen


@pytest.mark.parametrize("to", SAME_SCREEN)
def test_a_move_within_the_same_screen_does_not_wait(actions, router, clock, to):
    """An anchor, a query, a trailing slash: the page did not change screen, so
    no new title is expected, and waiting for one would cost every such call
    the whole bound (#142)."""
    driver = router(late=None)
    _at(driver, DOCS)
    result = actions.execute_script("abc", _move(to))
    assert (result["url"], result["title"]) == (to, "Docs")
    assert clock[0] == 0


def test_a_hash_routes_own_query_is_part_of_its_screen(actions, router):
    """Penpot opens another file by changing only the route's query; read at
    once, the title would name the file just left (#134's report)."""
    driver = router()
    _at(driver, FILE_A)
    result = actions.execute_script("abc", _move(FILE_B))
    assert (result["url"], result["title"]) == (FILE_B, "File B")


@pytest.mark.parametrize("to", SCREENS)
def test_a_move_to_another_path_or_route_waits_for_its_title(
    actions, router, clock, to
):
    driver = router()
    _at(driver, DOCS)
    result = actions.execute_script("abc", _move(to))
    assert (result["url"], result["title"]) == (to, SCREENS[to])


# ---- X3, N1-N3: what navigation and reads return -----------------------------


def test_navigate_always_goes_even_when_it_is_already_there(actions, scripted):
    driver = scripted(url=PAGE)
    result = actions.navigate("abc", PAGE)
    assert ("get", PAGE) in driver.log
    assert result == {"url": PAGE, "title": "Example"}


def test_a_named_url_the_browser_is_already_on_is_not_navigated_to(actions, scripted):
    """Fragment and trailing slash do not make a different page."""
    driver = scripted(url="https://example.test/docs")
    actions.extract("abc", selector={"css": "#x"}, url="https://example.test/docs/#top")
    assert not [e for e in driver.log if e[0] == "get"]


def test_a_named_url_somewhere_else_is_navigated_to_before_the_act(actions, scripted):
    driver = scripted(url=PAGE)
    actions.extract("abc", selector={"css": "#x"}, url="https://other.test/")
    names = driver.names()
    assert ("get", "https://other.test/") in driver.log
    assert names.index("get") < names.index("find_element")


# ---- Ruling 4: a caller opens the web, and nothing else ---------------------

REFUSED_URLS = {
    "file:///etc/passwd": "file",
    "chrome://settings": "chrome",
    "view-source:https://example.test/": "view-source",
    "javascript:alert(1)": "javascript",
    "data:text/html,<b>hi</b>": "data",
}


@pytest.fixture
def untouched(actions, monkeypatch):
    """A browser that fails the test if it is reached: a refused URL is a 400
    about the input, and costs no reattach."""

    def reached(*_):
        raise AssertionError("the browser was reached")

    monkeypatch.setattr(actions.grid, "reconnect", reached)


@pytest.mark.parametrize("url", sorted(REFUSED_URLS))
def test_navigate_refuses_every_scheme_but_the_webs(actions, untouched, url):
    with pytest.raises(ValueError) as refused:
        actions.navigate("abc", url)
    assert str(refused.value) == (
        f"only http(s) URLs can be opened here; {REFUSED_URLS[url]}: cannot"
    )
    assert status_for(refused.value) == 400


@pytest.mark.parametrize("url", ["about:blank", "http://example.test/", PAGE])
def test_navigate_opens_the_web_and_a_blank_page(actions, scripted, url):
    driver = scripted()
    actions.navigate("abc", url)
    assert ("get", url) in driver.log


URL_TAKERS = {
    "extract": lambda a, url: a.extract("abc", selector={"css": "#x"}, url=url),
    "interact": lambda a, url: a.interact(
        "abc", "click", selector={"css": "#go"}, url=url
    ),
    "upload_file": lambda a, url: a.upload_file(
        "abc", selector={"css": "input"}, text="hi", url=url
    ),
    "execute_script": lambda a, url: a.execute_script("abc", "return 1", url=url),
}


@pytest.mark.parametrize("url", sorted(REFUSED_URLS))
@pytest.mark.parametrize("name", sorted(URL_TAKERS))
def test_every_url_argument_refuses_the_same_schemes(actions, untouched, name, url):
    with pytest.raises(ValueError) as refused:
        URL_TAKERS[name](actions, url)
    assert str(refused.value).startswith("only http(s) URLs can be opened here")
    assert status_for(refused.value) == 400


# ---- WS-102: every URL a caller names is judged before the browser -----------

BLOCKS = SitesRule(None, (parse_site("blocked.example"),))
SITE_TAKERS = {
    "navigate": lambda a, url: a.navigate("abc", url),
    "tab open": lambda a, url: a.tab("abc", "open", url=url),
    **URL_TAKERS,
}


@pytest.mark.parametrize("name", sorted(SITE_TAKERS))
def test_every_url_a_caller_names_is_judged_before_the_browser(
    actions, untouched, name
):
    def judged(url):
        refused = BLOCKS.refusal(url)
        if refused is not None:
            raise refused

    actions.sites = judged
    with pytest.raises(SiteRefused) as refused:
        SITE_TAKERS[name](actions, "https://blocked.example/")
    assert status_for(refused.value) == 409


def test_extract_returns_html_text_and_page_state_and_nothing_else(actions, scripted):
    driver = scripted()
    driver.element.text = "hello"
    driver.scripts[EXTRACT_JS] = "<i>hello</i>"
    result = actions.extract("abc", selector={"css": "#x"})
    assert result == {
        "html": "<i>hello</i>",
        "text": "hello",
        "url": PAGE,
        "title": "Example",
    }


def test_write_reads_back_nothing_from_a_password_field(actions, scripted):
    driver = scripted()
    element = driver.element
    answers = {"type": "password", "value": "hunter22"}
    element.get_attribute = lambda name: (
        element._do("get_attribute", name),
        answers.get(name),
    )[1]
    result = actions.write("abc", "hunter22", selector={"css": "#x"})
    assert result["value"] is None


class Controlled(ScriptedElement):
    """A field whose text a framework holds, as React's controlled inputs do:
    `clear()` empties the page's copy and fires nothing, so the next keystroke
    renders the held text back before it lands."""

    def __init__(self, log, held):
        super().__init__(log, value=held)
        self.held, self.selected = held, False

    def clear(self):
        super().clear()
        self.value = ""

    def send_keys(self, *keys):
        super().send_keys(*keys)
        self.value = self.held
        if keys == (Keys.CONTROL, "a"):
            self.selected = True
            return
        for key in keys:
            if key == Keys.BACKSPACE:
                self.value = "" if self.selected else self.value[:-1]
            else:
                self.value += key
            self.selected = False
        self.held = self.value


def _controlled(scripted, held):
    driver = scripted()
    driver.element = field = Controlled(driver.log, held)
    plain = driver.execute_script
    driver.execute_script = lambda script, *args: (
        len(field.value) if script == FIELD_LENGTH else plain(script, *args)
    )
    return driver, field


def test_write_replaces_the_text_a_framework_holds(actions, scripted):
    _, field = _controlled(scripted, "old@example.com")
    result = actions.write("abc", "new@example.com", selector={"css": "#x"})
    assert result["value"] == field.value == "new@example.com"


def test_write_into_an_empty_field_presses_no_delete(actions, scripted):
    """A chip input reads Backspace in an empty field as "remove the last chip"."""
    driver, field = _controlled(scripted, "")
    actions.write("abc", "smoke", selector={"css": "#x"})
    assert ("element", "send_keys", Keys.BACKSPACE) not in driver.log
    assert field.value == "smoke"


def test_extract_waits_for_presence_not_for_clickability(actions, scripted):
    driver = scripted()
    actions.extract("abc", selector={"css": "#x"})
    assert ("element", "is_displayed") not in driver.log


def test_execute_script_returns_whatever_the_page_answered_unshaped(actions, scripted):
    answer = {"a": [1, None, "two"], "b": float("nan") != 0}
    scripted(scripts={"return": answer})
    result = actions.execute_script("abc", "return x")
    assert result == {"result": answer, "url": PAGE, "title": "Example"}


def test_execute_script_with_no_answer_reports_none_not_a_missing_key(
    actions, scripted
):
    scripted()
    assert actions.execute_script("abc", "x()")["result"] is None


# ---- I2: a refused argument costs the browser nothing ------------------------

REFUSED = {
    "interact: unknown gesture": lambda a: a.interact(
        "abc", "bogus", selector={"css": "a"}, url=PAGE
    ),
    "interact: selector names both": lambda a: a.interact(
        "abc", "click", selector=BOTH, url=PAGE
    ),
    "interact: no selector": lambda a: a.interact("abc", "click", url=PAGE),
    "drag: no destination": lambda a: a.drag("abc", selector={"css": "a"}, url=PAGE),
    "write: selector names both": lambda a: a.write(
        "abc", "x", selector=BOTH, url=PAGE
    ),
    "press_key: unknown key": lambda a: a.press_key("abc", "Hyperspace", url=PAGE),
    "press_key: selector names both": lambda a: a.press_key(
        "abc", "Tab", selector=BOTH, url=PAGE
    ),
    "assert: hold leaves no room": lambda a: a.assert_(
        "abc", "return true", wait_timeout=5, stable_for=50, url=PAGE
    ),
    "dialog: send_text without text": lambda a: a.dialog("abc", "send_text"),
    "dialog: unknown action": lambda a: a.dialog("abc", "bogus"),
    "print: unknown format": lambda a: a.print_("abc", format="docx", url=PAGE),
    "tab: unknown action": lambda a: a.tab("abc", "bogus"),
    "tab: id and url both": lambda a: a.tab("abc", "switch", id="t1", url="x"),
    "tab: open takes no id": lambda a: a.tab("abc", "open", id="t1"),
    "tab: close takes no url": lambda a: a.tab("abc", "close", url="x"),
    "tab: list takes neither": lambda a: a.tab("abc", "list", id="t1"),
    "tab: an id is t<n>": lambda a: a.tab("abc", "switch", id="2"),
    "tab: open url scheme": lambda a: a.tab("abc", "open", url="javascript:alert(1)"),
    "frame: unknown action": lambda a: a.frame("abc", "bogus"),
    "frame: switch names no frame": lambda a: a.frame("abc", "switch"),
    "extract: selector names both": lambda a: a.extract("abc", selector=BOTH, url=PAGE),
    "frame: selector names both": lambda a: a.frame("abc", "switch", selector=BOTH),
    "screenshot: selector names both": lambda a: a.screenshot(
        "abc", selector=BOTH, url=PAGE
    ),
    "outline: selector names both": lambda a: a.outline("abc", selector=BOTH, url=PAGE),
    "upload_file: selector names both": lambda a: a.upload_file(
        "abc", selector=BOTH, text="x", url=PAGE
    ),
}


def _cases():
    cases = []
    for name, case in REFUSED.items():
        if hasattr(case, "values"):  # already a pytest.param
            cases.append(pytest.param(*case.values, marks=case.marks, id=name))
        else:
            cases.append(pytest.param(case, id=name))
    return cases


@pytest.mark.parametrize("refuse", _cases())
def test_a_refused_argument_is_refused_before_the_browser_is_touched(
    actions, scripted, monkeypatch, refuse
):
    """`_at` reconnects and may navigate, so an impossible request that is
    refused after it has already moved the caller's browser."""
    driver = scripted()
    touched = []
    monkeypatch.setattr(
        actions.grid,
        "reconnect",
        lambda session_id: touched.append(session_id) or driver,
    )
    with pytest.raises(ValueError):
        refuse(actions)
    assert touched == []


# ---- R2: every action takes the same road, in the same order ----------------

OTHER = "https://other.test/"
AT = {"css": "#x"}

# Each action's whole sequence on its success path, reattach to page state:
# what `core/recipe.py` must leave exactly as it was. A navigation is asked for
# wherever an action takes `url`, so the step that may navigate is on the record.
# Every road starts with the reattach and one script reading which document the
# page is (`browser.document`, #139), before anything can move it.
ARRIVE = ["reconnect", "execute_script"]
ROADS = {
    "navigate": (
        {},
        lambda a: a.navigate("abc", OTHER),
        [*ARRIVE, "get", "current_url", "title"],
    ),
    "interact click": (
        {},
        lambda a: a.interact("abc", "click", selector=AT, url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute_script",
            "element.click",
            "current_url",
            "title",
        ],
    ),
    "interact hover": (
        {},
        lambda a: a.interact("abc", "hover", selector=AT),
        [*ARRIVE, "find_elements", "current_url", "title"],
    ),
    "drag": (
        {"scripts": {"innerWidth": [1000, 800]}},
        lambda a: a.drag("abc", selector=AT, by_x=5, url=OTHER),
        # Task 19: no `execute_script` between the wait and the drop. The
        # window's size comes back with the approach's landing (center.js),
        # so the separate viewport read is gone.
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute",
            "current_url",
            "title",
        ],
    ),
    "frame switch": (
        {},
        lambda a: a.frame("abc", "switch", selector=AT),
        [
            *ARRIVE,
            "find_element",
            "switch_to.frame",
            "execute_script",
            "current_url",
            "title",
        ],
    ),
    "frame default": (
        {},
        lambda a: a.frame("abc", "default"),
        [
            *ARRIVE,
            "switch_to.default_content",
            "execute_script",
            "current_url",
            "title",
        ],
    ),
    "resize": (
        {},
        lambda a: a.resize("abc", width=500),
        [
            *ARRIVE,
            "get_window_size",
            "set_window_size",
            "get_window_size",
            "current_url",
            "title",
        ],
    ),
    "dialog": (
        {"dialog": DIALOG},
        lambda a: a.dialog("abc", "accept"),
        [
            *ARRIVE,
            "switch_to.alert",
            "alert.text",
            "alert.accept",
            "current_url",
            "title",
        ],
    ),
    "upload_file": (
        {},
        lambda a: a.upload_file("abc", selector=AT, text="hi", url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "set.file_detector",
            "find_element",
            "element.send_keys",
            "current_url",
            "title",
        ],
    ),
    "write": (
        {},
        lambda a: a.write("abc", "hi", selector=AT, url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute_script",
            "element.send_keys",
            "element.get_attribute",
            "element.get_attribute",
            "current_url",
            "title",
        ],
    ),
    "press_key at an element": (
        {},
        lambda a: a.press_key("abc", "Tab", selector=AT, url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "element.send_keys",
            "current_url",
            "title",
        ],
    ),
    "press_key wherever focus is": (
        {},
        lambda a: a.press_key("abc", "Tab"),
        [
            *ARRIVE,
            "switch_to.active_element",
            "element.send_keys",
            "current_url",
            "title",
        ],
    ),
    "outline": (
        {"scripts": {"": {"elements": [], "total": 0}}},
        lambda a: a.outline("abc", selector=AT, url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_element",
            "execute_script",
            "current_url",
            "title",
        ],
    ),
    "execute_script": (
        {},
        lambda a: a.execute_script("abc", "return 1", url=OTHER),
        [*ARRIVE, "current_url", "get", "execute_script", "current_url", "title"],
    ),
    "assert": (
        {"scripts": {"return true": True}},
        lambda a: a.assert_("abc", "return true", wait_timeout=0, url=OTHER),
        [*ARRIVE, "current_url", "get", "execute_script", "current_url", "title"],
    ),
    "extract": (
        {},
        lambda a: a.extract("abc", selector=AT, url=OTHER),
        [
            *ARRIVE,
            "current_url",
            "get",
            "find_element",
            "execute_script",
            "current_url",
            "title",
        ],
    ),
    "screenshot": (
        {},
        lambda a: a.screenshot("abc", selector=AT, width=400, url=OTHER, save=False),
        [
            *ARRIVE,
            "current_url",
            "get",
            "get_window_size",
            "set_window_size",
            "find_element",
            "current_url",
            "title",
        ],
    ),
}

_NAMED_BY_PART = ("element", "switch_to", "alert", "set")


def _road(log):
    return [
        f"{entry[0]}.{entry[1]}" if entry[0] in _NAMED_BY_PART else entry[0]
        for entry in log
    ]


@pytest.mark.parametrize("name", sorted(ROADS))
def test_each_action_takes_its_road_in_the_same_order(
    actions, monkeypatch, pointer_lands, name
):
    """One reattach, then the navigation if one is due, the wait, the act and the
    page state, in exactly the order each action has always sent them."""
    settings, call, road = ROADS[name]
    driver = CountingDriver(**settings)
    monkeypatch.setattr(actions.grid, "reconnect", driver.reconnect)
    call(actions)
    assert _road(driver.log) == road
    assert driver.reconnects == 1


def test_press_key_with_no_selector_presses_at_the_focused_element(actions, scripted):
    """Element Send Keys focuses its target first, so keys sent to `<body>` took
    focus off the link a caller had focused, and Enter on it followed nothing
    (#135). The focused element is already active, so it keeps focus."""
    driver = scripted()
    focused = ScriptedElement(log=[])
    driver.__dict__["focused"] = focused

    actions.press_key("abc", "Tab")

    assert [entry[1] for entry in focused.log] == ["send_keys"]
    assert "find_element" not in driver.names()
    assert ("element", "send_keys") not in [entry[:2] for entry in driver.log]


def test_print_reads_the_page_before_it_is_kept(actions, monkeypatch):
    driver = CountingDriver()
    monkeypatch.setattr(actions.grid, "reconnect", driver.reconnect)
    monkeypatch.setattr(
        CountingDriver,
        "page_source",
        property(lambda d: d.log.append(("page_source",)) or "<html/>"),
        raising=False,
    )
    kept = []
    actions.keep = lambda name, data, folder: kept.append(driver.names()) or {}
    actions.print_("abc", format="html", url=OTHER)
    assert kept == [
        [*ARRIVE, "current_url", "get", "page_source", "current_url", "title"]
    ]
    assert _road(driver.log) == kept[0]


# ---- Task 19: a pointer move asks the page once per question -----------------

# The same roads with the pointer code running for real, so the scripts a move
# sends are on the record. Each move reads where it landed with center.js, which
# also answers the window's size: there is no separate viewport read.
CENTER = {"at": [10, 10], "scrolled": False, "outside": False, "viewport": [1000, 800]}
MOVES = {
    "interact click": (
        lambda a: a.interact("abc", "click", selector=AT),
        [
            *ARRIVE,
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute_script",
            "execute",
            "execute_script",
            "execute_script",
            "element.click",
            "current_url",
            "title",
        ],
    ),
    "interact hover glide": (
        lambda a: a.interact("abc", "hover", selector=AT, glide=True),
        [
            *ARRIVE,
            "find_elements",
            "execute_script",
            "execute_script",
            "execute",
            "execute_script",
            "current_url",
            "title",
        ],
    ),
    "drag by an offset": (
        lambda a: a.drag("abc", selector=AT, by_x=5),
        [
            *ARRIVE,
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute_script",
            "execute",
            "execute_script",
            "execute",
            "current_url",
            "title",
        ],
    ),
    "drag to an element": (
        lambda a: a.drag("abc", selector=AT, to={"css": "#y"}),
        [
            *ARRIVE,
            "find_elements",
            "element.is_displayed",
            "element.is_enabled",
            "execute_script",
            "execute",
            "execute_script",
            "find_elements",
            "execute_script",
            "execute",
            "current_url",
            "title",
        ],
    ),
}


@pytest.mark.parametrize("name", sorted(MOVES))
def test_a_pointer_move_reads_the_window_with_where_it_landed(
    actions, monkeypatch, name
):
    call, road = MOVES[name]
    driver = CountingDriver(scripts={"atX": {"inside": False}, "bringIntoView": CENTER})

    class _Pointable(ScriptedElement):
        """`ActionBuilder.move_to` refuses anything that is not a WebElement."""

        id = "element-1"

    WebElement.register(_Pointable)
    driver.__dict__["element"] = _Pointable(driver.log)
    monkeypatch.setattr(actions.grid, "reconnect", driver.reconnect)
    actions.pointers.set("abc", 1, 1)
    call(actions)
    assert _road(driver.log) == road


def test_a_wait_asks_again_every_fifth_of_a_second_and_names_what_it_waited_for(
    scripted, clock
):
    """Selenium's own default is half a second. The timeout, and the sentence a
    wait that expires is re-raised with, are what they were."""
    from selenium.common.exceptions import TimeoutException

    driver = scripted()
    asked = []
    with pytest.raises(TimeoutException) as expired:
        browser._waited(driver, lambda d: asked.append(clock[0]), 2, "no element x")
    gaps = {round(b - a, 6) for a, b in pairwise(asked)}
    assert gaps == {browser.WAIT_POLL} == {0.2}
    assert 2 <= clock[0] < 2 + browser.WAIT_POLL + 1e-9
    assert str(expired.value.msg).startswith(
        f"no element x within 2s. The browser is at {PAGE!r}"
    )


# ---- I8, I9 live in test_pointer.py -----------------------------------------


# ---- S3, S4: what open_session applies and says ------------------------------


def test_a_width_alone_keeps_the_browsers_own_height(actions, scripted):
    driver = scripted(window=(1000, 700))
    result = actions.open_session(width=640)
    assert ("set_window_size", 640, 700) in driver.log
    assert (result["width"], result["height"]) == (640, 700)


def test_a_height_alone_keeps_the_browsers_own_width(actions, scripted):
    driver = scripted(window=(1000, 700))
    actions.open_session(height="480")
    assert ("set_window_size", 1000, 480) in driver.log


def test_no_size_given_leaves_the_window_alone(actions, scripted):
    driver = scripted()
    actions.open_session()
    assert "set_window_size" not in driver.names()


def test_timeouts_are_applied_and_echoed_in_settings(actions, scripted):
    driver = scripted()
    result = actions.open_session(page_load_timeout="45", script_timeout=12)
    assert ("set_page_load_timeout", 45) in driver.log
    assert ("set_script_timeout", 12) in driver.log
    assert result["settings"]["page_load_timeout"] == 45
    assert result["settings"]["script_timeout"] == 12


def test_timeouts_not_given_are_neither_applied_nor_echoed(actions, scripted):
    driver = scripted()
    result = actions.open_session()
    assert "set_page_load_timeout" not in driver.names()
    assert "set_script_timeout" not in driver.names()
    assert set(result["settings"]) == {"browser", "width", "height"}


def test_a_timeout_that_cannot_be_read_falls_back_to_the_default_wait(
    actions, scripted
):
    """Applied at the fallback, and echoed as zero: what a refresh replays is
    what was asked for, and an unreadable value was not a request."""
    driver = scripted()
    result = actions.open_session(page_load_timeout="soon", script_timeout="later")
    assert ("set_page_load_timeout", 300) in driver.log
    assert ("set_script_timeout", 30) in driver.log
    assert result["settings"]["page_load_timeout"] == 0
    assert result["settings"]["script_timeout"] == 0


def test_a_new_browser_is_announced_before_any_step_that_can_fail(actions, scripted):
    """A failure after the Grid made the browser leaves it running: whoever
    accounts for it (a recording's note) hears of it before the window, the
    timeouts, a restore or the first page can fail (Copilot, #59)."""
    driver = scripted(session_id="fresh")

    def unreachable(url):
        raise RuntimeError("page load")

    driver.__dict__["get"] = unreachable
    told = []
    with pytest.raises(RuntimeError):
        actions.open_session(
            url="https://example.test/",
            width=640,
            page_load_timeout=5,
            on_created=lambda sid: told.append((sid, driver.names())),
        )
    assert told == [("fresh", [])]


def test_the_session_a_browser_opens_with_starts_with_no_pointer(actions, scripted):
    scripted(session_id="fresh")
    actions.pointers.set("fresh", 5, 5)
    actions.open_session()
    assert actions.pointers.get("fresh") is None


# ---- S10: ending a browser ---------------------------------------------------


class _Reply:
    def __init__(self, status):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


def test_ending_a_browser_forgets_where_its_pointer_was(actions, monkeypatch):
    sent = []
    monkeypatch.setattr(
        actions.grid.http,
        "delete",
        lambda url, timeout=None: sent.append(url) or _Reply(200),
    )
    actions.pointers.set("abc", 40, 50)
    result = actions.end_browser("abc")
    assert result == {"success": True, "session_id": "abc"}
    assert sent == ["http://grid.invalid:4444/session/abc"]
    assert actions.pointers.get("abc") is None


def test_a_grid_that_refuses_to_end_a_browser_is_an_error_and_keeps_the_pointer(
    actions, monkeypatch
):
    monkeypatch.setattr(actions.grid.http, "delete", lambda *a, **k: _Reply(500))
    actions.pointers.set("abc", 40, 50)
    with pytest.raises(requests.HTTPError):
        actions.end_browser("abc")
    assert actions.pointers.get("abc") == (40, 50)


# ---- F2: frames --------------------------------------------------------------


def test_switching_to_a_frame_by_index_defaults_to_the_first(actions, scripted):
    driver = scripted(scripts={"window.top": True})
    result = actions.frame("abc", "switch", index="")
    assert ("switch_to", "frame", 0) in driver.log
    assert result["action"] == "switch"
    assert result["in_frame"] is True


def test_switching_to_a_frame_by_index_uses_the_number_given(actions, scripted):
    driver = scripted()
    actions.frame("abc", index="2")
    assert ("switch_to", "frame", 2) in driver.log


def test_switching_to_a_frame_by_selector_goes_into_the_element_found(
    actions, scripted
):
    driver = scripted()
    actions.frame("abc", selector={"css": "iframe"})
    assert ("switch_to", "frame", driver.element) in driver.log
    assert ("element", "is_displayed") not in driver.log


def test_leaving_a_frame_reports_it_is_out(actions, scripted):
    driver = scripted(scripts={"window.top": False})
    result = actions.frame("abc", "default")
    assert ("switch_to", "default_content") in driver.log
    assert result["in_frame"] is False


def test_a_page_that_cannot_say_whether_it_is_framed_is_reported_out(actions, scripted):
    driver = scripted()

    def refuse(script, *args):
        raise RuntimeError("session gone")

    driver.__dict__["execute_script"] = refuse
    assert actions.frame("abc", "parent")["in_frame"] is False


# ---- G1: dialogs -------------------------------------------------------------


def test_reading_a_dialog_returns_its_text_and_leaves_it_open(actions, scripted):
    driver = scripted(dialog=DIALOG)
    result = actions.dialog("abc", "read")
    assert result["action"] == "read"
    assert result["message"] == DIALOG
    assert not [e for e in driver.log if e[0] == "alert" and e[1] != "text"]


@pytest.mark.parametrize("action", ["accept", "dismiss"])
def test_answering_a_dialog_reads_its_text_before_closing_it(actions, scripted, action):
    driver = scripted(dialog=DIALOG)
    result = actions.dialog("abc", action)
    alerts = [e[1] for e in driver.log if e[0] == "alert"]
    assert result["message"] == DIALOG
    assert alerts == ["text", action]


def test_sending_text_to_a_prompt_types_then_accepts(actions, scripted):
    driver = scripted(dialog=DIALOG)
    actions.dialog("abc", "SEND_TEXT", text=7)
    alerts = [e[1:] for e in driver.log if e[0] == "alert"]
    assert alerts == [("text",), ("send_keys", "7"), ("accept",)]


def test_a_dialog_that_is_not_there_is_a_timeout_naming_what_was_waited_for(
    actions, scripted, clock
):
    from selenium.common.exceptions import NoAlertPresentException, TimeoutException

    driver = scripted()

    class _NoAlert:
        @property
        def alert(self):
            raise NoAlertPresentException()

    driver.__dict__["switch_to"] = _NoAlert()
    with pytest.raises(TimeoutException, match="no dialog"):
        actions.dialog("abc", "read", wait_timeout=1)


# ---- C2: the three ways to capture -------------------------------------------


def test_a_viewport_screenshot_resizes_nothing(actions, scripted):
    driver = scripted()
    result = actions.screenshot("abc", save=False)
    assert "set_window_size" not in driver.names()
    assert (result["width"], result["height"]) == (3, 4)
    assert result["image"] == driver.PNG
    assert "file" not in result


def test_a_sized_screenshot_leaves_the_window_at_the_size_asked_for(actions, scripted):
    driver = scripted(window=(1000, 700))
    actions.screenshot("abc", width=400, save=False)
    assert ("set_window_size", 400, 700) in driver.log
    assert driver.window == {"width": 400, "height": 700}


def test_a_selector_screenshot_captures_the_element_alone(actions, scripted):
    driver = scripted()
    driver.element.screenshot_as_base64 = driver.PNG
    result = actions.screenshot("abc", selector={"css": "#chart"}, save=False)
    assert result["image"] == driver.PNG
    assert "get_screenshot_as_base64" not in driver.names()
    assert ("element", "is_displayed") not in driver.log


def test_a_full_page_screenshot_grows_the_window_and_then_restores_it(
    actions, scripted
):
    driver = scripted(window=(1000, 700), scripts={"scrollWidth": [800, 3000]})
    actions.screenshot("abc", full_page=True, save=False)
    resizes = [e[1:] for e in driver.log if e[0] == "set_window_size"]
    assert resizes == [(1000, 3000), (1000, 700)]
    assert driver.window == {"width": 1000, "height": 700}


def test_a_full_page_screenshot_that_fails_still_restores_the_window(actions, scripted):
    driver = scripted(window=(1000, 700), scripts={"scrollWidth": [800, 3000]})

    def fail():
        raise RuntimeError("renderer crashed")

    driver.__dict__["get_screenshot_as_base64"] = fail
    with pytest.raises(RuntimeError, match="renderer crashed"):
        actions.screenshot("abc", full_page=True, save=False)
    assert driver.window == {"width": 1000, "height": 700}


# ---- U5, U6: staging an upload --------------------------------------------


@pytest.fixture
def staging(tmp_path, monkeypatch):
    """Where `mkdtemp` stages an upload, and nowhere else."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _staged(folder: Path):
    return list(folder.glob("selenium-flow-*"))


def test_an_upload_takes_no_file_from_the_servers_disk(actions, untouched):
    """Ruling 3: `path` read any file the server user could, its config and
    mounted secrets included. A file comes as content or from the workspace's
    store; a server path is not an argument at all."""
    with pytest.raises(TypeError, match="path"):
        actions.upload_file("abc", selector={"css": "input"}, path="/etc/passwd")


def test_the_staging_directory_is_removed_once_the_upload_is_sent(
    actions, scripted, staging
):
    driver = scripted()
    seen = []
    send = driver.element.send_keys
    driver.element.send_keys = lambda p: seen.append(Path(p).read_text()) or send(p)
    result = actions.upload_file("abc", selector={"css": "input"}, text="hello")
    assert seen == ["hello"]
    assert result["bytes"] == 5
    assert _staged(staging) == []


def test_the_staging_directory_is_removed_when_the_upload_fails(
    actions, scripted, staging
):
    driver = scripted()
    driver.element.fail_on["send_keys"] = RuntimeError("node refused")
    with pytest.raises(RuntimeError, match="node refused"):
        actions.upload_file("abc", selector={"css": "input"}, text="hello")
    assert _staged(staging) == []


def test_an_unwritable_temp_directory_is_a_server_fault_naming_it(
    actions, scripted, tmp_path, monkeypatch
):
    gone = tmp_path / "no-such-mount"
    monkeypatch.setattr(tempfile, "tempdir", str(gone))
    scripted()
    with pytest.raises(RuntimeError) as caught:
        actions.upload_file("abc", selector={"css": "input"}, text="hello")
    assert str(gone) in str(caught.value)
    assert "TMPDIR" in str(caught.value)
    assert status_for(caught.value) == 500


# ---- a person in Control: reads that would move the page or window ---------


class _Held:
    """A control that refuses the one Grid id it holds, as `Controls.refusal` does."""

    def __init__(self, held="abc"):
        self.held, self.asked = held, []

    def refusal(self, session_id, tool):
        from kubed.selenium_flow.faults import Controlled

        self.asked.append((session_id, tool))
        if session_id == self.held:
            return Controlled("a person has control of this browser")
        return None


def _calls(driver, name):
    return [entry for entry in driver.log if entry[0] == name]


def test_extract_on_the_current_url_answers_while_controlled(actions, scripted):
    driver = scripted(scripts={"readyState": "complete"})
    actions.control = _Held()
    actions.extract("abc", selector={"css": "#x"}, url=driver.current_url)
    assert not _calls(driver, "get")


def test_extract_naming_another_url_is_refused_before_it_navigates(actions, scripted):
    from kubed.selenium_flow.faults import Controlled

    driver = scripted(scripts={"readyState": "complete"})
    actions.control = held = _Held()
    with pytest.raises(Controlled):
        actions.extract("abc", selector={"css": "#x"}, url="https://other.test/")
    assert not _calls(driver, "get")
    assert held.asked == [("abc", "navigate")]


def test_a_screenshot_with_a_width_is_refused_while_controlled(actions, scripted):
    from kubed.selenium_flow.faults import Controlled

    driver = scripted()
    actions.control = held = _Held()
    with pytest.raises(Controlled):
        actions.screenshot("abc", width=400, save=False)
    assert not _calls(driver, "set_window_size")
    assert held.asked == [("abc", "resize")]


def test_a_full_page_screenshot_is_refused_while_controlled(actions, scripted):
    from kubed.selenium_flow.faults import Controlled

    driver = scripted()
    actions.control = held = _Held()
    with pytest.raises(Controlled):
        actions.screenshot("abc", full_page=True, save=False)
    assert not _calls(driver, "set_window_size")
    assert held.asked == [("abc", "resize")]


def test_a_plain_screenshot_answers_while_controlled(actions, scripted):
    scripted()
    actions.control = _Held()
    assert actions.screenshot("abc", save=False)["image"]


def test_an_unreadable_frame_index_is_refused(actions, scripted):
    driver = scripted()
    with pytest.raises(ValueError):
        actions.frame("abc", "switch", index="abc")
    assert ("switch_to", "frame", 0) not in driver.log


def test_an_empty_text_file_can_be_uploaded(actions, scripted):
    scripted()
    result = actions.upload_file("abc", selector={"css": "input"}, text="")
    assert result["bytes"] == 0


def test_a_null_text_is_never_typed_as_the_word_none(actions, scripted):
    driver = scripted()
    sent = []
    driver.element.send_keys = lambda *keys: sent.append(keys)
    with contextlib.suppress(ValueError):
        actions.write("abc", None, selector={"css": "#q"})
    assert sent == []


@pytest.fixture
def blocked(scripted):
    """A browser whose every lookup is refused for a dialog that is open."""
    driver = scripted(dialog=DIALOG)

    def refuse(by=None, value=None):
        raise UnexpectedAlertPresentException("unexpected alert open")

    driver.__dict__["find_element"] = refuse
    driver.__dict__["find_elements"] = refuse
    return driver


def _dialog_refusal(exc):
    assert status_for(exc.value) == 400
    # The dialog's text is the page's: it stays out of a message that is logged.
    assert DIALOG not in str(exc.value)
    assert "read and answer it with dialog" in str(exc.value)


def test_extract_with_a_dialog_open_fails_naming_the_dialog_tool(actions, blocked):
    with pytest.raises(ValueError) as exc:
        actions.extract("abc", selector={"css": "#x"})
    _dialog_refusal(exc)


def test_a_named_url_with_a_dialog_open_fails_the_same_way(actions, scripted):
    driver = scripted(dialog=DIALOG)
    with pytest.raises(ValueError) as exc:
        actions.extract("abc", url="https://b.test/", selector={"css": "#x"})
    _dialog_refusal(exc)
    assert ("get", "https://b.test/") not in driver.log


def test_screenshot_with_a_dialog_open_fails_cleanly(actions, scripted):
    driver = scripted(dialog=DIALOG)

    def refuse(*_args):
        raise UnexpectedAlertPresentException("unexpected alert open")

    driver.__dict__["get_screenshot_as_base64"] = refuse
    with pytest.raises(ValueError) as exc:
        actions.screenshot("abc", save=False)
    _dialog_refusal(exc)


def test_assert_with_a_dialog_open_fails(actions, scripted):
    driver = scripted(dialog=DIALOG)

    def refuse(*_args):
        raise UnexpectedAlertPresentException("unexpected alert open")

    driver.__dict__["execute_script"] = refuse
    with pytest.raises(Exception) as exc:
        actions.assert_("abc", "return true", wait_timeout=0)
    assert "dialog" in str(exc.value)


def test_a_flow_step_with_a_dialog_open_fails_the_run(actions, blocked):
    from kubed.selenium_flow.flows import api  # noqa: F401 - sets up the toolbox
    from kubed.selenium_flow.flows.run import run

    document = {"steps": [{"tool": "extract", "args": {"selector": {"css": "#x"}}}]}
    report = run(actions, document, "abc")
    assert report["status"] != "ok"
    assert "answer it with dialog" in str(report)
