"""A page that lands off the sites lists is cleared and said (WS-104, WS-105).

The real `Actions` over a `ScriptedDriver`, with and without a BiDi channel: a
window in ``driver.pages`` is a tab, and moving its URL is the page moving.
The second half drives a real server, with a `workspace.yaml` on disk, so a
surface that skips a check is caught.
"""

import json
import logging
from urllib.parse import quote

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from selenium.common.exceptions import (
    InvalidSessionIdException,
    NoSuchElementException,
    TimeoutException,
    UnexpectedAlertPresentException,
    WebDriverException,
)
from selenium.webdriver.common.keys import Keys
from starlette.testclient import TestClient
from urllib3.exceptions import MaxRetryError, ProtocolError, ReadTimeoutError

from kubed.selenium_flow import errors, faults, secrets
from kubed.selenium_flow.core import browser
from kubed.selenium_flow.core.actions import EXTRACT_JS, FOCUSED
from kubed.selenium_flow.core.tabs import (
    CLEARING,
    Cleared,
    Clearing,
    names_url,
    refuse_landed,
    refuse_moved,
)
from kubed.selenium_flow.flows.places import parse_site
from kubed.selenium_flow.live.control import ANSWERS, Episode, back_notice
from kubed.selenium_flow.names import CONFIG_FILE
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace import locks, sessions
from kubed.selenium_flow.workspace.sites import SitesRule

from . import site_data_fakes
from .conftest import calling_as, log_lines
from .fakes import (
    BindingCatalogue,
    FakeChannel,
    ScriptedDriver,
    _ScriptedAlert,
    handed,
)

JUDGE = SitesRule(None, (parse_site("blocked.example"),)).refusal

HOME = "https://example.test/"
OK = "https://example.com/"
BAD = "https://blocked.example/secret?token=abc"
BLANK = "about:blank"


@pytest.fixture(params=[True, False], ids=["bidi", "no-bidi"])
def bidi(request):
    return request.param


def _browser(actions, scripted, bidi, **settings):
    """A browser whose first tab has been checked once, as a call before."""
    driver = scripted(**settings)
    if bidi:
        channel = FakeChannel()
        channel.windows = driver.pages
        actions.channels = site_data_fakes.channels_for(channel)
    actions.check_tabs("abc", JUDGE)
    return driver


def _tab(driver, handle, url):
    driver.pages[handle] = (url, "A page")


def _check(actions, **kwargs):
    return actions.check_tabs("abc", JUDGE, **kwargs)


def _verdicts(answer):
    return [(c.refused and c.refused.site, c.now) for c in answer[CLEARING].tabs]


def _current(actions):
    return actions.tabs.get("abc").current


def test_a_popup_a_faulted_check_left_is_judged_at_the_next(actions, scripted):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)
    _tab(driver, "w3", OK)
    driver.raising["current_url"] = MaxRetryError(None, "/url", "refused")
    assert _verdicts(_check(actions, after=True)) == [(None, "stuck")]
    driver.raising.clear()
    assert ("blocked.example", "closed") in _verdicts(_check(actions))
    assert "w2" not in driver.pages


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_a_tab_that_moved_off_the_lists_is_sent_to_blank(
    actions, scripted, bidi, after
):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", BAD)
    answer = _check(actions, after=after)
    assert ("get", BLANK) in driver.log
    assert _current(actions) == "t1" and "tab" not in answer
    assert _verdicts(answer) == [("blocked.example", "blank")]
    assert answer[CLEARING].url == BLANK


def test_a_refused_popup_is_closed(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w2", BAD)
    answer = _check(actions, after=True)
    assert list(driver.pages) == ["w1"] and driver.current == "w1"
    assert _current(actions) == "t1"
    assert not {"opened", "closed", "tab"} & set(answer)
    assert _verdicts(answer) == [("blocked.example", "closed")]
    assert answer[CLEARING].url == HOME


def test_several_popups_in_one_call_are_each_judged(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w2", "https://blocked.example/2")
    _tab(driver, "w3", OK)
    _tab(driver, "w4", "https://blocked.example:8443/4")
    answer = _check(actions, after=True)
    assert list(driver.pages) == ["w1", "w3"] and driver.current == "w1"
    assert answer["opened"] == [{"tab": "t3", "url": OK if bidi else None}]
    assert "closed" not in answer and "tab" not in answer
    assert _verdicts(answer) == [
        ("blocked.example:8443", "closed"),
        ("blocked.example", "closed"),
    ]


def test_the_tab_behind_an_allowed_popup_is_judged(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", BAD)
    _tab(driver, "w2", OK)
    answer = _check(actions, after=True)
    assert driver.pages["w1"][0] == BLANK
    assert _current(actions) == "t2" and driver.current == "w2"
    assert answer["tab"] == "t2" and answer["url"] == OK
    assert _verdicts(answer) == [("blocked.example", "blank")]
    assert answer[CLEARING].url == OK


def test_the_tab_a_closed_popup_leaves_is_judged_too(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", BAD)
    _tab(driver, "w2", BAD)
    answer = _check(actions)
    assert list(driver.pages) == ["w1"] and driver.pages["w1"][0] == BLANK
    assert _verdicts(answer) == [
        ("blocked.example", "closed"),
        ("blocked.example", "blank"),
    ]
    assert answer[CLEARING].url == BLANK


def test_a_popup_that_is_the_only_tab_left_is_blanked(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w2", BAD)
    del driver.pages["w1"]
    answer = _check(actions, after=True)
    assert ("close",) not in driver.log
    assert driver.pages["w2"][0] == BLANK
    assert _verdicts(answer) == [("blocked.example", "blank")]
    assert answer["closed"] == ["t1"] and answer["tab"] == "t2"
    assert answer["url"] == BLANK == answer[CLEARING].url
    assert answer["opened"] == [{"tab": "t2", "url": BLANK}]


def test_a_tab_the_call_opened_is_closed(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    actions.tab("abc", "open", url=OK)
    _tab(driver, "w2", BAD)
    answer = _check(actions, after=True)
    assert list(driver.pages) == ["w1"] and driver.current == "w1"
    assert _current(actions) == "t1"
    assert _verdicts(answer) == [("blocked.example", "closed")]


def test_a_tab_opened_by_an_earlier_call_is_blanked(actions, scripted):
    driver = _browser(actions, scripted, True)
    actions.tab("abc", "open", url=OK)
    _check(actions)
    _tab(driver, "w2", BAD)
    assert _verdicts(_check(actions, after=True)) == [("blocked.example", "blank")]
    assert list(driver.pages) == ["w1", "w2"]


def test_a_popup_gone_before_it_is_cleared_is_skipped(actions, scripted):
    driver = _browser(actions, scripted, False)

    def judge(url):
        if url == BAD:
            driver.pages.pop("w2", None)
        return JUDGE(url)

    _tab(driver, "w2", BAD)
    assert actions.check_tabs("abc", judge) == {}
    assert driver.current == "w1" and _current(actions) == "t1"


@pytest.mark.parametrize(
    "url", [BLANK, "about:srcdoc", "data:text/html,x", "blob:null/1"]
)
def test_a_page_with_no_site_is_left_alone(actions, scripted, bidi, url):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", url)
    assert _check(actions) == {}
    assert ("get", BLANK) not in driver.log


def test_a_blob_page_is_judged_by_its_origin(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", "blob:https://example.com/1")
    assert _check(actions) == {}
    _tab(driver, "w1", "blob:https://blocked.example/1")
    assert _verdicts(_check(actions)) == [("blocked.example", "blank")]


def test_a_page_whose_host_cannot_be_read_is_cleared(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", "https://a..example.com/")
    assert _verdicts(_check(actions)) == [(None, "blank")]
    assert driver.pages["w1"][0] == BLANK


def test_a_refused_page_under_a_dialog_is_cleared(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", BAD)
    driver.__dict__["dialog"] = "stay"
    answer = _check(actions)
    if not bidi:
        assert answer == {} and driver.dialog == "stay"
        return
    assert ("alert", "dismiss") in driver.log and driver.dialog is None
    assert driver.pages["w1"][0] == BLANK
    assert _verdicts(answer) == [("blocked.example", "blank")]


def test_a_tab_that_cannot_be_cleared_is_stuck(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    _tab(driver, "w1", BAD)

    def get(url):
        driver.log.append(("get", url))
        driver.__dict__["dialog"] = "again"
        raise UnexpectedAlertPresentException("dialog open")

    driver.__dict__["get"] = get
    answer = _check(actions)
    assert _verdicts(answer) == [("blocked.example", "stuck")]
    assert driver.log.count(("get", BLANK)) == 3
    answered = [e[1] for e in driver.log if e[0] == "alert" and e[1] != "text"]
    assert answered == ["dismiss", "accept", "accept"]


def test_a_popup_with_a_dialog_is_answered_and_closed(actions, scripted):
    driver = _browser(actions, scripted, True)
    _tab(driver, "w2", BAD)
    driver.__dict__["dialog"] = "stay"
    assert _verdicts(_check(actions)) == [("blocked.example", "closed")]
    assert list(driver.pages) == ["w1"]


def _unclosable(driver):
    def close():
        driver.log.append(("close",))
        raise WebDriverException("could not close https://blocked.example/secret")

    driver.__dict__["close"] = close


def _says_nothing_of_the_page(answer):
    """No path out of the check: the answer, the clearing, the refusals."""
    assert "secret" not in repr(answer)
    for names in (False, True):
        try:
            refuse_moved(answer, names)
        except faults.SiteMoved as exc:
            assert "secret" not in faults.message(exc) + repr(vars(exc))
    with pytest.raises(faults.SiteLanded) as caught:
        refuse_landed(answer, "click", None)
    assert "secret" not in str(caught.value) + repr(vars(caught.value))


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_a_popup_that_cannot_be_closed_is_stuck_and_its_url_is_not_said(
    actions, scripted, bidi, after
):
    driver = _browser(actions, scripted, bidi)
    _unclosable(driver)
    _tab(driver, "w2", BAD)
    answer = _check(actions, after=after)
    assert _verdicts(answer) == [("blocked.example", "stuck")]
    assert answer["tab"] == "t2"
    assert answer["url"] is None and answer["title"] is None
    assert answer[CLEARING].url is None
    assert answer["opened"] == [{"tab": "t2", "url": None}]
    _says_nothing_of_the_page(answer)


def test_a_page_still_unjudged_after_the_last_round_has_no_url(actions, scripted, bidi):
    """A page that opens another popup each time one is closed."""
    driver = _browser(actions, scripted, bidi)
    close = driver.close

    def closing():
        close()
        driver.__dict__["opened"] += 1
        _tab(driver, f"w{driver.opened + 1}", BAD)

    driver.__dict__["close"] = closing
    _tab(driver, "w2", BAD)
    answer = _check(actions, after=True)
    assert [c.now for c in answer[CLEARING].tabs] == ["closed"] * 3
    assert answer["url"] is None and answer["title"] is None
    assert answer[CLEARING].url is None
    assert [o["url"] for o in answer["opened"]] == [None]
    _says_nothing_of_the_page(answer)


def test_a_popup_opened_during_a_clearing_is_judged(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    close = driver.close

    def closing():
        close()
        driver.__dict__["close"] = close
        _tab(driver, "w3", BAD)

    driver.__dict__["close"] = closing
    _tab(driver, "w2", BAD)
    answer = _check(actions, after=True)
    assert list(driver.pages) == ["w1"] and driver.current == "w1"
    assert [c.now for c in answer[CLEARING].tabs] == ["closed", "closed"]


# ---- a check that goes wrong fails closed -------------------------------------


def test_a_tab_that_cannot_be_read_is_cleared_and_the_rest_judged(actions, scripted):
    """The call's own tab hangs after a popup of its was closed."""
    driver = _browser(actions, scripted, False)
    _tab(driver, "w1", BAD)
    _tab(driver, "w2", OK)
    _tab(driver, "w3", BAD)
    driver.hangs.add("w1")
    answer = _check(actions, after=True)
    assert driver.pages["w1"][0] == BLANK and list(driver.pages) == ["w1", "w2"]
    assert driver.current == "w1" and _current(actions) == "t1"
    assert _verdicts(answer) == [("blocked.example", "closed"), (None, "blank")]
    _says_nothing_of_the_page(answer)


def test_a_popup_that_cannot_be_read_does_not_spare_the_others(actions, scripted):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", OK)
    _tab(driver, "w3", BAD)
    _tab(driver, "w4", OK)
    driver.hangs.add("w2")
    answer = _check(actions, after=True)
    assert list(driver.pages) == ["w1", "w4"] and driver.current == "w4"
    assert _verdicts(answer) == [(None, "closed"), ("blocked.example", "closed")]


@pytest.mark.parametrize("said", ["the listing failed", "tab crashed"])
def test_a_failure_after_a_clearing_still_reports_it(actions, scripted, said):
    driver = _browser(actions, scripted, False)
    close = driver.close

    def closing():
        close()
        driver.__dict__["switch_to"] = _Failing(WebDriverException(said))

    driver.__dict__["close"] = closing
    _tab(driver, "w2", BAD)
    answer = _check(actions)
    assert _verdicts(answer) == [("blocked.example", "closed")]
    assert answer[CLEARING].url is None
    _says_nothing_of_the_page(answer)


@pytest.mark.parametrize(
    "failure", [WebDriverException(BAD), ConnectionError(BAD)], ids=["driver", "net"]
)
def test_a_check_that_cannot_reach_a_tab_refuses(actions, scripted, failure):
    """The switch to a popup fails before anything is judged."""
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)
    driver.__dict__["switch_to"] = _Failing(failure)
    answer = _check(actions, after=True)
    assert _verdicts(answer) == [(None, "stuck")]
    _says_nothing_of_the_page(answer)


# What a fault was, and the status it has with no lists set.
FAULTS = {
    "gone": (InvalidSessionIdException("no such session"), 404),
    "crashed": (WebDriverException("tab crashed"), 404),
    "unreachable": (ProtocolError("connection refused"), 503),
}
# Where the check meets it: the listing, a tab's read, a tab's clearing.
ASKED = ["window_handles", "current_url", "get"]


def _off_the_lists_somewhere(driver, asked):
    """A refused popup, or for ``get`` a refused tab, which is blanked."""
    _tab(driver, "w1" if asked == "get" else "w2", BAD)


def _all_allowed(driver):
    return all("blocked" not in url for url, _ in driver.pages.values())


@pytest.mark.parametrize("asked", ASKED)
@pytest.mark.parametrize("fault", list(FAULTS))
def test_a_fault_before_a_call_is_raised_as_it_is(actions, scripted, fault, asked):
    failure, status = FAULTS[fault]
    driver = _browser(actions, scripted, False)
    _off_the_lists_somewhere(driver, asked)
    driver.raising[asked] = failure
    with pytest.raises(Exception) as caught:
        _check(actions)
    assert errors.status_for(caught.value) == status
    if fault != "crashed":  # said as `NodeLost`, as with no lists
        assert caught.value is failure
    # What the failed check had not judged is still judged by the next.
    driver.raising.clear()
    assert _verdicts(_check(actions))[0][0] == "blocked.example"
    assert _all_allowed(driver)


@pytest.mark.parametrize("asked", ASKED)
@pytest.mark.parametrize("fault", ["gone", "crashed"])
def test_a_browser_gone_after_a_call_is_said_as_gone(actions, scripted, fault, asked):
    failure, status = FAULTS[fault]
    driver = _browser(actions, scripted, False)
    _off_the_lists_somewhere(driver, asked)
    driver.raising[asked] = failure
    with pytest.raises(Exception) as caught:
        _check(actions, after=True)
    assert errors.status_for(caught.value) == status


@pytest.mark.parametrize("asked", ASKED)
def test_a_grid_that_cannot_be_reached_after_a_call_refuses_it(
    actions, scripted, asked
):
    driver = _browser(actions, scripted, False)
    _off_the_lists_somewhere(driver, asked)
    driver.raising[asked] = FAULTS["unreachable"][0]
    with pytest.raises(faults.SiteLanded):
        refuse_landed(_check(actions, after=True), "click", None)


class _NoStore(Exception):
    pass


@pytest.mark.parametrize("op", ["get", "set"])
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
def test_a_store_that_fails(actions, scripted, monkeypatch, op, after):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)

    def fails(*args):
        raise _NoStore("the store is down")

    with monkeypatch.context() as patched:
        patched.setattr(actions.tabs, op, fails)
        if after:
            answer = _check(actions, after=True)
            assert _verdicts(answer) == [(None, "stuck")]
            return
        with pytest.raises(_NoStore):
            _check(actions)
    assert _verdicts(_check(actions)) == [("blocked.example", "closed")]


def _wedged(driver, handle):
    """``handle``'s page answers no read, and the tab will not close or move.

    Returns what mends it."""
    close, get = driver.close, driver.get
    driver.hangs.add(handle)

    def stuck(act):
        def asked(*args):
            if driver.current == handle:
                raise TimeoutException("the page did not answer")
            return act(*args)

        return asked

    driver.__dict__["close"], driver.__dict__["get"] = stuck(close), stuck(get)

    def mend():
        driver.hangs.discard(handle)
        driver.__dict__["close"], driver.__dict__["get"] = close, get

    return mend


def _refused_even_with_a_url(answer):
    with pytest.raises(faults.SiteMoved) as caught:
        refuse_moved(answer, True)
    assert "end this browser with end_browser" in str(caught.value)


def test_a_fault_after_a_clearing_before_a_call_still_refuses_it(actions, scripted):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)
    _tab(driver, "w3", BAD)
    mend = _wedged(driver, "w2")
    answer = _check(actions)
    assert _verdicts(answer) == [("blocked.example", "closed"), (None, "stuck")]
    _refused_even_with_a_url(answer)
    mend()
    assert _verdicts(_check(actions)) == [("blocked.example", "closed")]
    assert list(driver.pages) == ["w1"]


def test_a_tab_that_hangs_beside_refused_popups_spares_none(actions, scripted):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", OK)
    _tab(driver, "w3", BAD)
    _tab(driver, "w4", BAD)
    driver.hangs.add("w2")
    answer = _check(actions)
    assert list(driver.pages) == ["w1"]
    assert [c.now for c in answer[CLEARING].tabs] == ["closed"] * 3


@pytest.mark.parametrize("handle", ["w1", "w2"], ids=["own-tab", "popup"])
@pytest.mark.parametrize("ends", ["answers", "closes"])
def test_a_tab_that_hangs_refuses_until_it_answers_or_is_gone(
    actions, scripted, handle, ends
):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", OK)
    if handle == "w1":
        _check(actions)
        actions.tab("abc", "switch", id="t1")
    mend = _wedged(driver, handle)
    for _ in range(2):
        answer = _check(actions)
        assert _verdicts(answer) == [(None, "stuck")]
        _refused_even_with_a_url(answer)
    if ends == "answers":
        mend()
    else:
        del driver.pages[handle]
    assert CLEARING not in _check(actions)
    assert CLEARING not in _check(actions, after=True)


def test_a_popup_left_stuck_is_judged_again_from_another_tab(actions, scripted):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)
    _tab(driver, "w3", OK)
    mend = _wedged(driver, "w2")
    assert _verdicts(_check(actions)) == [(None, "stuck")]
    assert _current(actions) == "t3"
    mend()
    assert _verdicts(_check(actions)) == [("blocked.example", "closed")]
    assert list(driver.pages) == ["w1", "w3"]


@pytest.mark.parametrize(
    "failure",
    [
        ReadTimeoutError(None, "/", "read timed out"),
        MaxRetryError(None, "/", ReadTimeoutError(None, "/", "read timed out")),
    ],
    ids=["read", "retried"],
)
def test_a_read_that_times_out_is_the_tabs_not_the_grids(actions, scripted, failure):
    driver = _browser(actions, scripted, False)
    _tab(driver, "w2", BAD)
    driver.raising["current_url"] = failure  # on every tab
    assert _verdicts(_check(actions))[0] == (None, "closed")


def test_ending_the_browser_forgets_what_was_left(actions, scripted, monkeypatch):
    driver = _browser(actions, scripted, False)
    monkeypatch.setattr(actions.grid, "quit", lambda session_id: None)
    _tab(driver, "w2", BAD)
    _wedged(driver, "w2")
    _check(actions)
    actions.end_browser("abc")
    assert not actions.unjudged


class _Failing:
    """A ``switch_to`` whose every switch raises."""

    def __init__(self, failure):
        self.failure = failure

    def window(self, handle):
        raise self.failure


@pytest.mark.parametrize("kind", ["landed", "moved"])
def test_a_stuck_tab_behind_the_one_named_still_says_to_end_the_browser(kind):
    change = _change("blank", "stuck")
    with pytest.raises(faults.Conflict) as caught:
        if kind == "landed":
            refuse_landed(change, "click", None)
        else:
            refuse_moved(change, True)
    assert "could not be cleared: end this browser with end_browser. " in str(
        caught.value
    )
    assert caught.value.site == "blocked.example"


def test_a_check_before_that_judges_nothing_forgets_what_began(actions, scripted):
    """A person held the browser for the check before and let go mid-call."""
    driver = _browser(actions, scripted, True)
    actions.tab("abc", "open", url=OK)
    actions.check_tabs("abc")
    _tab(driver, "w2", BAD)
    assert _verdicts(_check(actions, after=True)) == [("blocked.example", "blank")]
    assert list(driver.pages) == ["w1", "w2"]


def test_a_lost_node_while_blanking_still_raises(actions, scripted):
    driver = _browser(actions, scripted, True)
    _tab(driver, "w1", BAD)

    def get(url):
        raise WebDriverException("tab crashed")

    driver.__dict__["get"] = get
    with pytest.raises(faults.NodeLost):
        _check(actions)


def test_with_bidi_the_verdict_costs_no_read(actions, scripted):
    driver = _browser(actions, scripted, True)
    driver.log.clear()
    actions.check_tabs("abc")
    plain = driver.names()
    driver.log.clear()
    _check(actions)
    assert driver.names() == plain


def test_without_bidi_the_verdict_costs_one_read(actions, scripted):
    driver = _browser(actions, scripted, False)
    driver.log.clear()
    actions.check_tabs("abc")
    plain = driver.names()
    driver.log.clear()
    _check(actions)
    assert driver.names() == [*plain, "current_url"]


def test_an_allowed_page_keeps_the_frame(actions, scripted, bidi):
    driver = _browser(actions, scripted, bidi)
    driver.switch_to.frame(0)
    _check(actions)
    _check(actions, after=True)
    assert driver.frames == 1


def test_ending_the_browser_forgets_what_began(actions, scripted, monkeypatch):
    scripted()
    monkeypatch.setattr(actions.grid, "quit", lambda session_id: None)
    _check(actions)
    assert "abc" in actions.began
    actions.end_browser("abc")
    assert "abc" not in actions.began


# ---- what a clearing is refused with ----------------------------------------

FIX = {
    "allow": "An admin adds it in workspace.yaml",
    "block": "An admin removes the entry that matches it in workspace.yaml",
}
NOW = {
    "blank": "is now on about:blank",
    "closed": "is now closed",
    "stuck": "could not be cleared: end this browser with end_browser",
}


@pytest.mark.parametrize("config_url", [None, "https://example.com/config"])
@pytest.mark.parametrize("now", list(NOW))
@pytest.mark.parametrize("kept_by", list(FIX))
def test_what_each_refusal_says(kept_by, now, config_url):
    refused = faults.SiteRefused("blocked.example", kept_by, config_url)
    fix = f"{FIX[kept_by]}: {config_url}" if config_url else FIX[kept_by]
    site = f"may visit (sites.{kept_by})"
    page = "https://elsewhere.example/path"
    said = {
        faults.SiteLanded("click", refused, now, page): (
            f"the click call left a tab on blocked.example, which this workspace "
            f"may not visit (sites.{kept_by}), and that tab {NOW[now]}. {fix}"
        ),
        faults.SiteMoved(refused, now, page): (
            f"the page this session is on, blocked.example, is not one this "
            f"workspace {site}; it moved there since the last call, and the tab "
            f"{NOW[now]}. {fix}"
        ),
        faults.SiteUnread(refused): (
            f"the page this call read, blocked.example, is not one this workspace "
            f"{site}, so nothing read from it is returned. {fix}"
        ),
    }
    for exc, text in said.items():
        assert str(exc) == text
        assert errors.status_for(exc) == 409
        assert exc.site == "blocked.example" and "elsewhere" not in str(exc)


@pytest.mark.parametrize("now", list(NOW))
def test_what_a_page_that_cannot_be_read_is_refused_with(now):
    site = "a page whose host or port cannot be read"
    said = {
        faults.SiteLanded("click", None, now, BAD): (
            f"the click call left a tab on {site}, which this workspace may not "
            f"visit, and that tab {NOW[now]}"
        ),
        faults.SiteMoved(None, now, BAD): (
            f"the page this session is on, {site}, is not one this workspace may "
            f"visit; it moved there since the last call, and the tab {NOW[now]}"
        ),
        faults.SiteUnread(None): (
            f"the page this call read, {site}, is not one this workspace may "
            f"visit, so nothing read from it is returned"
        ),
    }
    for exc, text in said.items():
        assert str(exc) == text and exc.site is None
        assert errors.status_for(exc) == 409


@pytest.mark.parametrize(
    "tool, arguments, named",
    [
        ("navigate", {"url": OK}, True),
        ("extract", {"url": OK}, True),
        ("extract", {}, False),
        ("extract", {"url": "  "}, False),
        ("extract", {"url": None}, False),
        ("tab", {"action": "open", "url": OK}, True),
        ("tab", {"action": " Open ", "url": OK}, True),
        ("tab", {"action": "open"}, False),
        ("tab", {"action": "switch", "url": "example"}, False),
        ("tab", {"url": OK}, False),
    ],
)
def test_names_url(tool, arguments, named):
    assert names_url(tool, arguments) is named


def _change(*nows, url=BLANK):
    refused = faults.SiteRefused("blocked.example", "block")
    tabs = tuple(Cleared(refused, now) for now in nows)
    return {CLEARING: Clearing(tabs, url)}


def test_a_call_that_names_no_url_is_refused_after_a_move():
    with pytest.raises(faults.SiteMoved) as caught:
        refuse_moved(_change("blank"), False)
    assert (caught.value.site, caught.value.page) == ("blocked.example", BLANK)


def test_a_call_that_names_a_url_goes_on_unless_a_tab_is_stuck():
    refuse_moved({}, False)
    refuse_moved(_change("blank", "closed"), True)
    with pytest.raises(faults.SiteMoved):
        refuse_moved(_change("blank", "stuck"), True)


def test_a_refused_call_says_where_the_session_moved_before_it():
    change = {**_change("closed"), "tab": "t1", "url": HOME}
    with pytest.raises(faults.SiteMoved) as caught:
        refuse_moved(change, False)
    assert caught.value.__notes__ == [
        f"The session moved to tab t1 ({HOME}) before this call."
    ]


def test_a_landing_replaces_the_calls_failure_and_logs_its_type(caplog):
    refuse_landed({}, "click", None)
    caplog.set_level("DEBUG")
    with pytest.raises(faults.SiteLanded) as caught:
        refuse_landed(_change("blank"), "click", ValueError("secret text"))
    assert caught.value.__context__ is None
    assert "ValueError" in caplog.text and "secret text" not in caplog.text


# ---- every single call, over a real server --------------------------------

WS = "landing"
KEY = sessions.key_of(WS, sessions.DEFAULT)
ALLOWED = "https://example.com/"
NEXT = "https://example.com/next"
GO = "https://example.com/go"
REFUSED_PAGE = "https://other.example/secret?token=t"
ALLOW_ONLY = "sites:\n  allow: [example.com]\n"
ADDS = "An admin adds it in workspace.yaml"
REMOVES = "An admin removes the entry that matches it in workspace.yaml"
UNREAD = (
    "the page this call read, other.example, is not one this workspace may visit "
    f"(sites.allow), so nothing read from it is returned. {ADDS}"
)


def landed(tool, now="is now on about:blank", kept_by="allow", site="other.example"):
    fix = ADDS if kept_by == "allow" else REMOVES
    return (
        f"the {tool} call left a tab on {site}, which this workspace may not "
        f"visit (sites.{kept_by}), and that tab {now}. {fix}"
    )


def moved(now="is now on about:blank", kept_by="allow", site="other.example"):
    fix = ADDS if kept_by == "allow" else REMOVES
    return (
        "the page this session is on, "
        f"{site}, is not one this workspace may visit (sites.{kept_by}); it moved "
        f"there since the last call, and the tab {now}. {fix}"
    )


def build(root, monkeypatch, config):
    """A server over one scripted browser, on an allowed page, whose workspace
    has ``config`` as its `workspace.yaml`, or none."""
    folder = root / "workspaces" / WS
    folder.mkdir(parents=True)
    if config is not None:
        (folder / CONFIG_FILE).write_text(config)
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "data": {"dir": str(root)}}
    )
    driver = ScriptedDriver(url=ALLOWED)
    # What a bound write's leash check asks of the page.
    driver.scripts[browser.ORIGIN_HERE] = "https://example.com"
    for name, does in (
        ("open", lambda *a, **k: driver),
        ("reconnect", lambda _id: driver),
        ("quit", lambda _id: None),
    ):
        monkeypatch.setattr(server.actions.grid, name, does)
    calling_as(monkeypatch, WS)
    server.driver, server.folder = driver, folder
    return server


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server whose workspace allows only example.com."""
    return build(tmp_path, monkeypatch, ALLOW_ONLY)


@pytest.fixture
def caplog_all(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def lands(server, handle="w1", url=REFUSED_PAGE):
    server.driver.pages[handle] = (url, "Private")


def on_click(server, *handles):
    def go():
        for handle in handles or ("w1",):
            lands(server, handle)

    server.driver.element.on_click = go


def on_script(server, needle, do):
    server.driver.on_script = lambda script: needle in script and do()


def page_of(server):
    return server.driver.pages["w1"][0]


def says_nothing(text):
    for word in ("secret", "token", "Private"):
        assert word not in text


async def opened(client, **arguments):
    await client.call_tool("open_session", arguments)


async def refused(client, tool, arguments):
    with pytest.raises(ToolError) as said:
        await client.call_tool(tool, arguments)
    return str(said.value).removeprefix(f"Error calling tool '{tool}': ")


def http_of(server):
    return TestClient(server.mcp.server.http_app(), headers={"Sf-Workspace": WS})


CLICK = {"action": "click", "selector": {"css": "#go"}}
ROUTES = {"interact": "interact/click", "execute_script": "script"}


def _click_moves(server):
    on_click(server)


def _click_opens(server):
    on_click(server, "w2")


def _script_moves(server):
    on_script(server, "location", lambda: lands(server))


def _script_opens(server):
    on_script(server, "open(", lambda: [lands(server, h) for h in ("w2", "w3")])


@pytest.mark.parametrize(
    "tool, arguments, moves, now",
    [
        ("interact", CLICK, _click_moves, "is now on about:blank"),
        ("interact", CLICK, _click_opens, "is now closed"),
        (
            "execute_script",
            {"script": "location = 1"},
            _script_moves,
            "is now on about:blank",
        ),
        ("execute_script", {"script": "open(1)"}, _script_opens, "is now closed"),
    ],
    ids=["click", "click-popup", "script", "script-popups"],
)
@pytest.mark.parametrize("surface", ["mcp", "http"])
async def test_each_way_a_call_moves_the_tab_is_a_409_that_says_so(
    server, surface, tool, arguments, moves, now
):
    async with Client(server.mcp.server) as client:
        await opened(client)
        moves(server)
        if surface == "mcp":
            said = await refused(client, tool, arguments)
    if surface == "http":
        answered = http_of(server).post(f"/browser/{ROUTES[tool]}", json=arguments)
        assert answered.status_code == 409, answered.text
        said = answered.json()["error"]
    assert said == landed(tool, now)
    says_nothing(said)
    assert [u for u, _ in server.driver.pages.values()] == (
        [ALLOWED] if now == "is now closed" else ["about:blank"]
    )


@pytest.mark.parametrize(
    "tool, arguments, now",
    [
        ("navigate", {"url": GO}, "is now on about:blank"),
        ("extract", {"selector": {"css": "h1"}, "url": GO}, "is now on about:blank"),
        ("tab", {"action": "open", "url": GO}, "is now closed"),
    ],
)
async def test_a_url_that_redirects_off_the_lists_is_a_409(
    server, tool, arguments, now
):
    server.driver.redirects[GO] = REFUSED_PAGE
    async with Client(server.mcp.server) as client:
        await opened(client)
        said = await refused(client, tool, arguments)
    # The `tab` call's also says the session went back to the tab it was on.
    assert said.split(" The session moved to ")[0] == landed(tool, now)


async def test_a_call_that_failed_there_says_the_landing_and_not_its_own_failure(
    server, caplog_all, mcp_log
):
    def breaks():
        lands(server)
        raise WebDriverException("the page says Private words")

    server.driver.element.on_click = breaks
    async with Client(server.mcp.server) as client:
        await opened(client)
        with log_lines("kubed", logging.DEBUG) as lines:
            said = await refused(client, "interact", CLICK)
    assert said == landed("interact")
    logged = [r.getMessage() for r in caplog_all.records]
    logged += [text for _, text, _ in (*lines, *mcp_log)]
    assert not any("Private words" in text for text in logged)
    assert any(
        level == logging.DEBUG and "WebDriverException" in text
        for level, text, _ in lines
    )


def _read(server, since):
    return [e for e in server.driver.log[since:] if e[0] == "find_element"]


async def test_a_page_that_moved_while_idle_is_cleared_before_the_next_call(server):
    selector = {"selector": {"css": "h1"}}
    async with Client(server.mcp.server) as client:
        await opened(client)
        lands(server)
        since = len(server.driver.log)
        assert await refused(client, "extract", selector) == moved()
        assert not _read(server, since) and page_of(server) == "about:blank"

        lands(server)
        await client.call_tool("navigate", {"url": NEXT})
        assert page_of(server) == NEXT

        lands(server)
        await client.call_tool("extract", {**selector, "url": NEXT})
        assert page_of(server) == NEXT

        lands(server)
        switch = {"action": "switch", "url": "example"}
        assert await refused(client, "tab", switch) == moved()


async def test_a_change_to_the_lists_reaches_an_open_tab_at_the_next_call(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        (server.folder / CONFIG_FILE).write_text("sites:\n  block: [example.com]\n")
        said = await refused(client, "extract", {"selector": {"css": "h1"}})
    assert said == moved(kept_by="block", site="example.com")


async def test_a_call_keeps_the_rule_it_started_with(server):
    def allows_it_and_moves():
        (server.folder / CONFIG_FILE).write_text(
            "sites:\n  allow: [example.com, other.example]\n"
        )
        lands(server)

    server.driver.element.on_click = allows_it_and_moves
    async with Client(server.mcp.server) as client:
        await opened(client)
        assert await refused(client, "interact", CLICK) == landed("interact")
        lands(server)
        await client.call_tool("extract", {"selector": {"css": "h1"}})


async def test_going_back_from_a_cleared_tab_is_cleared_again(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        on_click(server)
        await refused(client, "interact", CLICK)
        on_script(server, "history.back()", lambda: lands(server))
        back = {"script": "history.back()"}
        assert await refused(client, "execute_script", back) == landed("execute_script")
    assert page_of(server) == "about:blank"


async def test_a_sub_session_is_judged_the_same(server, caplog_all, mcp_log):
    on_click(server)
    async with Client(server.mcp.server) as client:
        await opened(client, session="tester-7f3a")
        said = await refused(client, "interact", {**CLICK, "session": "tester-7f3a"})
    assert said == landed("interact")
    logged = [r.getMessage() for r in caplog_all.records]
    logged += [text for _, text, _ in mcp_log]
    assert not any("7f3a" in text for text in logged)


def _files(server):
    return [
        p.name
        for p in server.folder.rglob("*")
        if p.is_file() and p.suffix in (".png", ".pdf", ".html")
    ]


@pytest.mark.parametrize(
    "tool, arguments",
    [("screenshot", {}), ("print", {}), ("print", {"format": "html"})],
    ids=["screenshot", "pdf", "html"],
)
async def test_nothing_read_there_is_kept(server, tool, arguments):
    server.driver.redirects[GO] = REFUSED_PAGE
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool(tool, arguments)
        assert _files(server), "an allowed page is kept"
        for name in server.folder.rglob("*"):
            if name.is_file() and name.name != CONFIG_FILE:
                name.unlink()
        await refused(client, tool, {**arguments, "url": GO})
    assert not _files(server)


@pytest.fixture
def _not_ending():
    yield
    locks.hold("abc").ending.clear()


@pytest.mark.parametrize("case", ["ending", "check-fails"])
async def test_nothing_read_there_is_returned_when_the_tab_check_is_skipped_or_fails(
    server, monkeypatch, case, _not_ending
):
    server.driver.redirects[GO] = REFUSED_PAGE
    if case == "ending":
        on_script(server, EXTRACT_JS, lambda: locks.hold("abc").ending.set())
    else:
        check = server.actions.check_tabs

        def fails_after(*args, after=False):
            if after:
                raise RuntimeError("no answer")
            return check(*args)

        monkeypatch.setattr(server.actions, "check_tabs", fails_after)
    async with Client(server.mcp.server) as client:
        await opened(client)
        said = await refused(client, "extract", {"selector": {"css": "h1"}, "url": GO})
    assert said == UNREAD
    assert "the text" not in said


async def test_a_call_that_passed_is_refused_when_the_check_after_cannot_finish(
    server, monkeypatch
):
    check = server.actions.check_tabs

    def fails_after(*args, after=False):
        if after:
            raise RuntimeError("no answer")
        return check(*args)

    monkeypatch.setattr(server.actions, "check_tabs", fails_after)
    on_click(server, "w2")
    async with Client(server.mcp.server) as client:
        await opened(client)
        said = await refused(client, "interact", CLICK)
    assert said == (
        "the interact call left a tab on a page whose host or port cannot be read, "
        "which this workspace may not visit, and that tab could not be cleared: "
        "end this browser with end_browser"
    )


def _write(server, catalogue, **extra):
    kwargs = {
        "selector": {"css": "#p"},
        "secret": {"name": "demo", "key": "password"},
        **extra,
    }
    return secrets.perform_write(
        catalogue, server.actions, server.workspaces, KEY, kwargs
    )


@pytest.fixture
def catalogue():
    return BindingCatalogue(
        {"https://example.com": {("demo", "password"): "alpha-11"}},
        on="https://example.com",
    )


async def test_a_bound_write_on_a_refused_page_types_nothing(server, catalogue):
    async with Client(server.mcp.server) as client:
        await opened(client)
    lands(server)
    since = len(server.driver.log)
    with pytest.raises(faults.SiteMoved) as said:
        _write(server, catalogue)
    assert str(said.value) == moved()
    assert not _read(server, since)
    assert not any(e[:2] == ("element", "send_keys") for e in server.driver.log)


async def test_a_bound_write_whose_submit_lands_off_the_lists_is_a_409(
    server, catalogue, monkeypatch
):
    async with Client(server.mcp.server) as client:
        await opened(client)

    def keys(*sent):
        if sent == (Keys.RETURN,):
            lands(server, url="https://other.example/?q=alpha-11")

    monkeypatch.setattr(server.driver.element, "send_keys", keys)
    with pytest.raises(faults.SiteLanded) as said:
        _write(server, catalogue, submit=True)
    assert faults.message(said.value) == landed("write")


async def test_the_record_stays_on_the_last_allowed_page(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
        on_click(server)
        await refused(client, "interact", CLICK)
        assert server.workspaces.context(KEY)["url"] == NEXT
        await client.call_tool("end_browser", {})
        await opened(client)
    assert gets(server)[-1] == NEXT


def gets(server):
    return [args[0] for name, *args in server.driver.log if name == "get"]


async def test_the_record_follows_the_tab_the_call_left_allowed(server):
    def moves_and_opens():
        lands(server, "w1", NEXT)
        lands(server, "w2")

    server.driver.element.on_click = moves_and_opens
    async with Client(server.mcp.server) as client:
        await opened(client)
        assert await refused(client, "interact", CLICK) == landed(
            "interact", "is now closed"
        )
    assert server.workspaces.context(KEY)["url"] == NEXT


async def test_a_url_that_carries_a_value_is_not_recorded(
    server, catalogue, monkeypatch
):
    # The server's scrubber knows the value, as with secrets configured.
    server.workspaces.scrubber._catalogue = catalogue
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})

    def keys(*sent):
        if sent == (Keys.RETURN,):
            lands(server, "w1", "https://example.com/done?q=alpha-11")
            lands(server, "w2")

    monkeypatch.setattr(server.driver.element, "send_keys", keys)
    with pytest.raises(faults.SiteLanded):
        _write(server, catalogue, submit=True)
    assert server.workspaces.context(KEY)["url"] == NEXT


class Held:
    """A control that answers as `Controls.refusal` does while a person holds
    the browser."""

    def __init__(self):
        self.held = True

    def refusal(self, session_id, tool):
        if not self.held or tool == "paste" or tool in ANSWERS:
            return None
        return faults.Controlled("a person holds this browser", key=KEY)

    def holder(self, key):
        return {"holder": "person" if self.held else "agent"}


@pytest.fixture
def held(server):
    control = Held()
    server.workspaces.control = server.workspaces.calls.control = control
    server.actions.control = control
    control.held = False
    return control


async def test_while_a_person_holds_the_browser_nothing_is_cleared(server, held):
    server.driver.scripts[FOCUSED] = server.driver.element
    async with Client(server.mcp.server) as client:
        await opened(client)
        held.held = True
        lands(server)
        said = await refused(client, "extract", {"selector": {"css": "h1"}})
        assert said == UNREAD
    assert server.workspaces.paste(KEY, "hello") == {"typed": 5}
    assert "about:blank" not in gets(server)
    assert page_of(server) == REFUSED_PAGE


async def test_the_first_call_after_a_hand_back_is_judged(server, held):
    async with Client(server.mcp.server) as client:
        await opened(client)
        held.held = True
        lands(server)
        held.held = False
        assert await refused(client, "interact", CLICK) == moved()
    assert page_of(server) == "about:blank"


async def test_a_hand_back_that_comes_first_says_so_and_reads_no_outline(server, held):
    async with Client(server.mcp.server) as client:
        await opened(client)
    lands(server)
    since = len(server.driver.log)
    told = server.workspaces.handed_back(KEY, handed())
    assert told["page_error"] == moved()
    assert "outline" not in told and not _read(server, since)
    assert not any(e[0] == "find_elements" for e in server.driver.log[since:])


async def test_with_no_list_nothing_more_is_asked(tmp_path, monkeypatch):
    asked = []
    for name, config in (("none", None), ("no-sites", "sites: {}\n")):
        server = build(tmp_path / name, monkeypatch, config)
        async with Client(server.mcp.server) as client:
            await opened(client)
            del server.driver.log[:]
            await client.call_tool("interact", CLICK)
        asked.append(server.driver.log[:])
    assert asked[0] == asked[1]


@pytest.mark.parametrize("config", [None, "sites: {}\n"], ids=["none", "no-sites"])
async def test_with_no_list_a_failed_call_asks_nothing_more(
    tmp_path, monkeypatch, config
):
    server = build(tmp_path, monkeypatch, config)

    def breaks():
        raise WebDriverException("no")

    server.driver.element.on_click = breaks
    async with Client(server.mcp.server) as client:
        await opened(client)
        del server.driver.log[:]
        await refused(client, "interact", CLICK)
    log = server.driver.log
    # The check after comes next: no `current_url` of the failure's own.
    assert log[log.index(("element", "click")) + 1] == ("window_handles",)


# ---- a refused page is shown by its site only, held or not -----------------

OFF = "other.example is off this workspace's sites"


def says_only_the_site(*texts):
    said = " ".join(str(t) for t in texts)
    assert "other.example" in said
    for word in ("secret?", "/secret", "token=", "Private"):
        assert word not in said


@pytest.fixture
def everything_logged(caplog_all, mcp_log):
    with log_lines("kubed", logging.DEBUG) as lines:
        yield lambda: [
            *(r.getMessage() for r in caplog_all.records),
            *(text for _, text, _ in (*lines, *mcp_log)),
        ]


def quiet(texts):
    for text in texts:
        for word in ("secret?", "token=t", "/secret", "Private"):
            assert word not in text


@pytest.mark.parametrize(
    "tool, arguments",
    [("extract", {"selector": {"css": "h1"}}), ("screenshot", {})],
    ids=["extract", "screenshot"],
)
async def test_a_read_while_held_with_a_refused_popup_names_only_its_site(
    server, held, everything_logged, tool, arguments
):
    async with Client(server.mcp.server) as client:
        await opened(client)
        held.held = True
        lands(server, "w2")
        said = await refused(client, tool, arguments)
    says_only_the_site(said)
    assert OFF in said
    quiet(everything_logged())
    assert server.workspaces.context(KEY)["url"] in ("", ALLOWED)


async def test_control_asked_for_mid_call_says_and_records_nothing_of_the_popup(
    server, held, everything_logged
):
    def opens_and_is_asked_for():
        lands(server, "w2")
        held.held = True

    server.driver.element.on_click = opens_and_is_asked_for
    async with Client(server.mcp.server) as client:
        await opened(client)
        result = (await client.call_tool("interact", CLICK)).structured_content
    says_only_the_site(result)
    assert result["opened"] == [{"tab": "t2", "url": None, "off_sites": OFF}]
    assert (result["url"], result["title"], result["off_sites"]) == (None, None, OFF)
    quiet(everything_logged())
    assert server.workspaces.context(KEY)["url"] in ("", ALLOWED)
    assert "other.example" not in str(server.workspaces.history(KEY))


def _with_bidi(server):
    channel = FakeChannel(titles={"w1": "Private", "w2": "Example"})
    channel.windows = server.driver.pages
    server.actions.channels = site_data_fakes.channels_for(channel)
    return channel


async def _resource(client, uri):
    return (await client.read_resource(uri))[0].text


@pytest.mark.parametrize("uri", ["workspace://current", "workspace://current/tabs"])
async def test_the_status_shows_a_refused_current_tab_by_its_site(
    server, everything_logged, uri
):
    async with Client(server.mcp.server) as client:
        await opened(client)
        lands(server)
        text = await _resource(client, uri)
    says_only_the_site(text)
    assert OFF in text and page_of(server) == REFUSED_PAGE
    quiet(everything_logged())


async def test_a_session_resource_shows_a_refused_tab_by_its_site(server):
    async with Client(server.mcp.server) as client:
        await opened(client, session="tester-7f3a")
        lands(server)
        text = await _resource(client, "session://tester-7f3a/tabs")
    says_only_the_site(text)


async def test_a_background_tab_is_shown_by_its_site_and_an_allowed_one_as_it_is(
    server, everything_logged
):
    _with_bidi(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("tab", {"action": "open", "url": NEXT})
        server.driver.pages["w2"] = (NEXT, "Example")
        lands(server)
        status = json.loads(await _resource(client, "workspace://current"))
        listed = (await client.call_tool("tab", {})).structured_content
        switch = {"action": "switch", "url": "oken=t"}
        no_match = await refused(client, "tab", switch)
    for tabs in (status["tabs"], listed["tabs"]):
        assert tabs[0] == {
            "tab": "t1",
            "url": None,
            "title": None,
            "current": False,
            "off_sites": OFF,
        }
        assert tabs[1]["url"] == NEXT and tabs[1]["title"] == "Example"
    assert f"t1 ({OFF})" in no_match
    says_only_the_site(status, listed)
    quiet(everything_logged())
    assert page_of(server) == REFUSED_PAGE, "shown, never cleared"


async def test_tab_list_with_the_current_tab_refused_names_only_its_site(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        lands(server)
        said = await refused(client, "tab", {})
    assert said == moved()


async def test_a_remembered_page_the_lists_now_refuse_is_not_shown(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
        (server.folder / CONFIG_FILE).write_text("sites:\n  allow: [other.example]\n")
        status = json.loads(await _resource(client, "workspace://current"))
        joined = (await client.call_tool("open_session", {})).structured_content
    assert "/next" not in json.dumps([status, joined])
    assert joined["off_sites"] == "example.com is off this workspace's sites"
    assert status["sessions"][0]["off_sites"] == joined["off_sites"]


async def test_a_hand_back_shows_a_refused_page_the_person_reached_by_its_site(
    server, everything_logged
):
    async with Client(server.mcp.server) as client:
        await opened(client)
    pages = [
        {"url": REFUSED_PAGE, "title": "Private"},
        {"url": NEXT, "title": "Next"},
        {"url": REFUSED_PAGE, "title": "Private"},
    ]
    told = server.workspaces.handed_back(KEY, handed(followed=True, pages=pages))
    assert told["visited"] == [
        {"url": None, "off_sites": OFF},
        {"url": NEXT, "title": "Next"},
        {"url": None, "off_sites": OFF},
    ]
    says_only_the_site(told)
    quiet(everything_logged())


async def test_a_route_that_names_a_url_goes_on_after_a_move(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
    lands(server)
    answered = http_of(server).post("/browser/navigate", json={"url": NEXT})
    assert answered.status_code == 200, answered.text


async def test_an_open_that_joins_with_a_url_goes_on_after_a_move(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        lands(server)
        await opened(client, url=NEXT)
    assert page_of(server) == NEXT


# ---- a call that fails on a refused page says its site only ----------------

SELECTOR = {"selector": {"css": "h1"}, "wait_timeout": 0}


def breaks_on_find(server, monkeypatch, raising, moves=False):
    def find(*args, **kwargs):
        if moves:
            lands(server)
        raise raising

    for name in ("find_element", "find_elements"):
        monkeypatch.setitem(server.driver.__dict__, name, find)


@pytest.mark.parametrize("surface", ["mcp", "http"])
@pytest.mark.parametrize("tool", ["extract", "outline", "screenshot"])
@pytest.mark.parametrize("holds", [True, False], ids=["held", "not-held"])
async def test_a_wait_that_fails_on_a_refused_page_says_its_site_only(
    server, held, everything_logged, monkeypatch, holds, tool, surface
):
    breaks_on_find(server, monkeypatch, NoSuchElementException(), moves=not holds)
    async with Client(server.mcp.server) as client:
        await opened(client)
        if holds:
            held.held = True
            lands(server)
        if surface == "mcp":
            said = await refused(client, tool, SELECTOR)
    if surface == "http":
        answered = http_of(server).post(f"/browser/{tool}", json=SELECTOR)
        assert answered.status_code == 409, answered.text
        said = answered.json()["error"]
    assert said == (UNREAD if holds else landed(tool))
    quiet(everything_logged())


async def test_a_driver_error_that_quotes_a_refused_page_is_replaced(
    server, held, everything_logged, monkeypatch
):
    breaks_on_find(
        server, monkeypatch, WebDriverException(f"Reached error page: {REFUSED_PAGE}")
    )
    async with Client(server.mcp.server) as client:
        await opened(client)
        held.held = True
        lands(server)
        assert await refused(client, "extract", SELECTOR) == UNREAD
    quiet(everything_logged())


async def test_a_wait_that_fails_on_an_allowed_page_still_says_where(
    server, monkeypatch
):
    breaks_on_find(server, monkeypatch, NoSuchElementException())
    async with Client(server.mcp.server) as client:
        await opened(client)
        said = await refused(client, "extract", SELECTOR)
    assert repr(ALLOWED) in said


def test_a_hand_back_notice_keeps_the_off_sites_mark():
    episode = Episode(KEY, "abc", ["alex"], 0.0, "released")
    notice = back_notice(episode, {"tab": "t2", "off_sites": OFF})
    assert (notice["tab"], notice["off_sites"]) == ("t2", OFF)


# ---- a flow's steps ---------------------------------------------------------

CLICK_STEP = {"tool": "interact", "args": CLICK}
EXTRACT_STEP = {"tool": "extract", "args": {"selector": {"css": "h1"}}, "return": True}
WRITE_STEP = {"tool": "write", "args": {"selector": {"css": "#p"}, "text": "abc"}}
NEXT_STEP = {"tool": "navigate", "args": {"url": NEXT}}


async def ran(client, server, *steps):
    """The report of a flow of ``steps``, run in the open browser."""
    server.flows.save(WS, "trip", {"steps": list(steps)})
    answer = await client.call_tool("run_flow", {"name": "trip"}, raise_on_error=False)
    return answer.structured_content


def between_steps(server, monkeypatch, do):
    """``do`` once, after the next check that follows a step."""
    real = server.workspaces.followed
    left = [do]

    def followed(*args, after=False):
        found = real(*args, after=after)
        if after and left:
            left.pop()()
        return found

    monkeypatch.setattr(server.workspaces, "followed", followed)


@pytest.mark.parametrize(
    "step, moves, now",
    [
        (
            {"tool": "navigate", "args": {"url": GO}},
            lambda server: server.driver.redirects.update({GO: REFUSED_PAGE}),
            "is now on about:blank",
        ),
        (
            {"tool": "execute_script", "args": {"script": "location = 1"}},
            _script_moves,
            "is now on about:blank",
        ),
        (CLICK_STEP, _click_opens, "is now closed"),
        (
            {"tool": "execute_script", "args": {"script": "open(1)"}},
            _script_opens,
            "is now closed",
        ),
    ],
    ids=["redirect", "script", "popup", "popups"],
)
async def test_a_step_that_lands_off_the_lists_fails(
    server, everything_logged, step, moves, now
):
    moves(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        report = await ran(client, server, step, NEXT_STEP)
    (line,) = report["steps"]
    assert (line["tool"], line["ok"]) == (step["tool"], False)
    assert line["error"] == landed(step["tool"], now)
    assert report["status"] == "failed"
    assert NEXT not in gets(server)
    assert list(server.driver.pages) == ["w1"]
    says_only_the_site(report)
    quiet(everything_logged())


async def test_the_run_goes_on_from_a_cleared_page_when_told(server):
    on_click(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        report = await ran(
            client, server, {**CLICK_STEP, "onError": "continue"}, EXTRACT_STEP
        )
    first, second = report["steps"]
    assert (first["ok"], first["error"]) == (False, landed("interact"))
    assert second["ok"] is True
    assert second["result"]["url"] == BLANK
    assert report["status"] == "ok"


async def test_a_page_that_moved_between_two_steps(server, monkeypatch):
    async with Client(server.mcp.server) as client:
        await opened(client)
        between_steps(server, monkeypatch, lambda: lands(server))
        report = await ran(client, server, EXTRACT_STEP, WRITE_STEP)
    second = report["steps"][1]
    assert (second["ok"], second["error"]) == (False, moved())
    assert report["status"] == "failed"
    assert not any(e[:2] == ("element", "send_keys") for e in server.driver.log)
    assert page_of(server) == BLANK
    says_only_the_site(report)


async def test_a_step_that_names_a_url_goes_on_after_a_move(server, monkeypatch):
    async with Client(server.mcp.server) as client:
        await opened(client)
        between_steps(server, monkeypatch, lambda: lands(server))
        report = await ran(client, server, EXTRACT_STEP, NEXT_STEP)
    assert [line["ok"] for line in report["steps"]] == [True, True]
    assert page_of(server) == NEXT


async def test_a_run_keeps_the_rule_it_began_with(server, monkeypatch):
    config = server.folder / CONFIG_FILE
    wider = "sites:\n  allow: [example.com, other.example]\n"
    on_click(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        between_steps(server, monkeypatch, lambda: config.write_text(wider))
        report = await ran(client, server, EXTRACT_STEP, CLICK_STEP)
    assert config.read_text() == wider
    assert report["steps"][1]["error"] == landed("interact")


async def test_the_record_after_a_run_that_was_cleared(server):
    on_click(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        await ran(client, server, NEXT_STEP, CLICK_STEP)
        assert server.workspaces.context(KEY)["url"] == NEXT
        await client.call_tool("end_browser", {})
        await opened(client)
    assert gets(server)[-1] == NEXT


@pytest.mark.parametrize("config", [ALLOW_ONLY, None], ids=["lists", "none"])
async def test_a_step_that_fails_on_an_allowed_page_reports_it(
    tmp_path, monkeypatch, config
):
    server = build(tmp_path, monkeypatch, config)

    def breaks():
        raise WebDriverException("the click failed")

    server.driver.element.on_click = breaks
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
        report = await ran(client, server, CLICK_STEP)
    (line,) = report["steps"]
    assert (line["ok"], line["url"]) == (False, NEXT)
    assert (report["url"], report["title"]) == (NEXT, "Example")


@pytest.mark.parametrize("step", [CLICK_STEP, EXTRACT_STEP], ids=["click", "extract"])
async def test_a_step_refused_while_held_reports_nothing_of_the_page(
    server, held, everything_logged, step
):
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
        held.held = True
        lands(server)
        report = await ran(client, server, step)
    assert report["steps"][0]["ok"] is False
    assert "url" not in report["steps"][0]
    assert not {"url", "title"} & set(report)
    for word in ("secret?", "/secret", "token=", "Private"):
        assert word not in json.dumps(report)
    assert server.workspaces.context(KEY)["url"] == NEXT
    quiet(everything_logged())


@pytest.mark.parametrize("lands_there", [True, False], ids=["there", "unknown"])
async def test_a_step_whose_check_after_cannot_finish_fails(
    server, everything_logged, monkeypatch, lands_there
):
    real = server.actions.check_tabs

    def fails_after(*args, after=False):
        if after:
            raise WebDriverException(f"Reached error page: {REFUSED_PAGE}")
        return real(*args, after=after)

    if lands_there:
        on_click(server)
    async with Client(server.mcp.server) as client:
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
        monkeypatch.setattr(server.actions, "check_tabs", fails_after)
        report = await ran(client, server, CLICK_STEP, EXTRACT_STEP)
    (line,) = report["steps"]
    # A refusal of the page it read stands; else the tab is said to be stuck.
    assert line["ok"] is False
    assert (line["error"] == UNREAD) if lands_there else "end_browser" in line["error"]
    assert report["status"] == "failed"
    if lands_there:
        assert "url" not in line and not {"url", "title"} & set(report)
    for word in ("secret?", "/secret", "token=", "Private"):
        assert word not in json.dumps(report)
    assert server.workspaces.context(KEY)["url"] == NEXT
    quiet(everything_logged())


def test_the_refusal_that_replaces_a_failure_carries_none_of_it(
    actions, scripted, monkeypatch, caplog
):
    driver = scripted()
    driver.pages["w1"] = (BAD, "A page")

    def find(*args, **kwargs):
        raise WebDriverException(f"Reached error page: {BAD}")

    monkeypatch.setitem(driver.__dict__, "find_elements", find)
    monkeypatch.setitem(driver.__dict__, "find_element", find)

    def readable(url):
        raise faults.SiteUnread(JUDGE(url))

    actions.readable = readable
    caplog.set_level(logging.DEBUG)
    with pytest.raises(faults.SiteUnread) as said:
        actions.extract("abc", selector={"css": "h1"}, wait_timeout=0)
    logged = [r.getMessage() for r in caplog.records]
    for text in (str(said.value), faults.formatted(said.value), *logged):
        assert "/secret" not in text and "token" not in text


# ---- the first page of a browser -------------------------------------------

LED = (
    "the page this session was on leads to other.example, which this workspace "
    "may not visit, so the browser opened on about:blank"
)


def alive(server, monkeypatch, *answers):
    """The Grid answers ``answers`` in turn, then that the browser lives."""
    left = list(answers)
    monkeypatch.setattr(
        server.actions.grid, "is_alive", lambda _id: left.pop(0) if left else True
    )


async def answered(client, tool="open_session", arguments=None):
    return (await client.call_tool(tool, arguments or {})).structured_content


@pytest.mark.parametrize("surface", ["mcp", "http"])
async def test_an_open_whose_url_redirects_off_the_lists_is_a_409_and_stays_open(
    server, surface, monkeypatch, everything_logged
):
    alive(server, monkeypatch)
    server.driver.__dict__["_title"] = "Private"
    server.driver.redirects[GO] = REFUSED_PAGE
    if surface == "mcp":
        async with Client(server.mcp.server) as client:
            said = await refused(client, "open_session", {"url": GO})
    else:
        answer = http_of(server).post("/browser", json={"url": GO})
        assert answer.status_code == 409, answer.text
        said = answer.json()["error"]
    assert said == landed("open_session")
    assert page_of(server) == "about:blank"
    since = len(server.driver.log)
    async with Client(server.mcp.server) as client:
        again = await answered(client)
    assert again["joined"] is True
    assert not any(e[0] in ("get", "quit") for e in server.driver.log[since:])
    assert "other.example" not in str(server.workspaces.history(KEY))
    quiet([said, str(again), *everything_logged()])


async def test_an_open_that_joins_and_navigates_off_the_lists(server, monkeypatch):
    alive(server, monkeypatch)
    server.driver.redirects[GO] = REFUSED_PAGE
    async with Client(server.mcp.server) as client:
        await opened(client)
        assert await refused(client, "open_session", {"url": GO}) == landed("navigate")


@pytest.mark.parametrize(
    "lands_on, cleared",
    [
        (REFUSED_PAGE, LED),
        (
            "https://a..example.com/",
            "the page this session was on cannot be read, so the browser opened "
            "on about:blank",
        ),
    ],
    ids=["refused", "unread"],
)
async def test_a_remembered_page_that_leads_off_the_lists_opens_on_blank(
    server, lands_on, cleared, everything_logged
):
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        await client.call_tool("end_browser", {})
        server.driver.redirects[GO] = lands_on
        told = await answered(client)
    assert (told["url"], told["cleared"]) == ("about:blank", cleared)
    assert "left" not in told and "off_sites" not in told
    assert server.workspaces.context(KEY)["url"] == GO
    quiet([str(told), *everything_logged()])


async def test_a_reopen_whose_page_leads_off_the_lists_says_so_once(
    server, monkeypatch, everything_logged
):
    alive(server, monkeypatch, False)
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        server.driver.redirects[GO] = REFUSED_PAGE
        read = {"selector": {"css": "h1"}}
        first = await answered(client, "extract", read)
        second = await answered(client, "extract", read)
    assert first["reopened"] and first["cleared"] == LED
    assert "reopened" not in second and "cleared" not in second
    assert page_of(server) == "about:blank"
    assert server.workspaces.context(KEY)["url"] == GO
    quiet([str(first), str(second), *everything_logged()])


async def test_an_open_on_an_allowed_page_says_nothing(server):
    async with Client(server.mcp.server) as client:
        told = await answered(client, arguments={"url": GO})
    assert told["url"] == GO and "cleared" not in told and "left" not in told


# Each way the first page can fail once the tab is on a refused one.
def _go_fails(server, monkeypatch):
    real = ScriptedDriver.get

    def get(self, url):
        real(self, url)
        if url != "about:blank":
            lands(server)
            raise TimeoutException(f"timed out loading {REFUSED_PAGE} Private")

    monkeypatch.setattr(ScriptedDriver, "get", get)


def _read_fails(name):
    def breaks(server, monkeypatch):
        real = getattr(ScriptedDriver, name)
        failed = []

        def read(self):
            if not failed:
                failed.append(True)
                lands(server)
                raise WebDriverException(f"at {REFUSED_PAGE} Private")
            return real.fget(self)

        monkeypatch.setattr(ScriptedDriver, name, property(read))

    return breaks


def _a_dialog_hides_it(server, monkeypatch):
    real = ScriptedDriver.get

    def get(self, url):
        real(self, url)
        if url != "about:blank":
            lands(server)
            self.__dict__["dialog"] = "Private token"

    monkeypatch.setattr(ScriptedDriver, "get", get)


FIRST_PAGE_FAILS = [
    _go_fails,
    _read_fails("current_url"),
    _read_fails("title"),
    _a_dialog_hides_it,
]
FAILS_IDS = ["go", "url", "title", "dialog"]


def _quits(server, monkeypatch):
    monkeypatch.setattr(
        server.actions.grid, "quit", lambda _id: server.driver.log.append(("quit",))
    )


@pytest.mark.parametrize("breaks", FIRST_PAGE_FAILS, ids=FAILS_IDS)
async def test_a_first_page_that_fails_off_the_lists_says_its_site_only(
    server, monkeypatch, everything_logged, breaks
):
    async with Client(server.mcp.server) as client:
        _quits(server, monkeypatch)
        breaks(server, monkeypatch)
        since = len(server.driver.log)
        with log_lines("kubed", logging.DEBUG) as lines:
            said = await refused(client, "open_session", {"url": GO})
    assert said == UNREAD
    log = server.driver.log[since:]
    # The page is read while there is still a browser to read it from.
    reads = [i for i, entry in enumerate(log) if entry == ("current_url",)]
    assert reads and log.index(("quit",)) > reads[-1]
    assert "other.example" not in str(server.workspaces.history(KEY))
    quiet([said, *everything_logged(), *(text for _, text, _ in lines)])


@pytest.mark.parametrize("breaks", FIRST_PAGE_FAILS, ids=FAILS_IDS)
def test_the_failed_first_page_carries_nothing_of_it(server, monkeypatch, breaks):
    breaks(server, monkeypatch)
    judge = server.workspaces.sites_rule(KEY).refusal
    with pytest.raises(faults.SiteUnread) as said:
        server.actions.open_session(url=GO, judge=judge)
    quiet([str(said.value), faults.formatted(said.value)])


def test_a_first_page_that_fails_on_an_allowed_page_fails_as_it_did(
    server, monkeypatch
):
    server.driver.raising["get"] = TimeoutException("too slow")
    judge = server.workspaces.sites_rule(KEY).refusal
    with pytest.raises(TimeoutException):
        server.actions.open_session(url=GO, judge=judge)


async def test_a_first_page_that_cannot_be_cleared_says_to_end_the_browser(
    server, monkeypatch
):
    server.driver.redirects[GO] = REFUSED_PAGE
    monkeypatch.setattr(server.actions, "_blanked", lambda _driver: False)
    async with Client(server.mcp.server) as client:
        said = await refused(client, "open_session", {"url": GO})
    assert said == landed(
        "open_session", "could not be cleared: end this browser with end_browser"
    )


async def test_an_open_that_lost_the_bind_raises_nothing(server, monkeypatch):
    server.driver.redirects[GO] = REFUSED_PAGE
    real = server.workspaces.remember

    def raced(name, session_id, *args, **kwargs):
        # Another open binds first.
        real(name, "another", "", {}, replacing=kwargs.get("replacing"))
        return real(name, session_id, *args, **kwargs)

    quit_ = []
    monkeypatch.setattr(server.workspaces, "remember", raced)
    monkeypatch.setattr(server.actions.grid, "quit", quit_.append)
    async with Client(server.mcp.server) as client:
        told = await answered(client, arguments={"url": GO})
    assert "note" in told and "left" not in told
    assert quit_ == [server.driver.session_id]


STUCK = "could not be cleared: end this browser with end_browser"
STUCK_LED = (
    "the page this session was on leads to {site}, which this workspace may not "
    f"visit, and that tab {STUCK}"
)


def _keeps_a_dialog(server, monkeypatch, stays_up):
    """The refused page answers leaving it with a dialog. With ``stays_up``
    it is up again however it is answered. While one is up the window's size
    is not answered either."""
    real = ScriptedDriver.get
    real_size = ScriptedDriver.get_window_size

    def size(self):
        if self.dialog is not None:
            raise UnexpectedAlertPresentException(
                "unexpected alert open", alert_text=self.dialog
            )
        return real_size(self)

    monkeypatch.setattr(ScriptedDriver, "get_window_size", size)

    def get(self, url):
        if url == "about:blank" and self._page()[0] != "about:blank":
            if stays_up:
                self.__dict__["dialog"] = "Private alert"
            raise UnexpectedAlertPresentException(
                "unexpected alert open", alert_text="Private alert"
            )
        real(self, url)

    monkeypatch.setattr(ScriptedDriver, "get", get)
    if stays_up:
        for name in ("accept", "dismiss"):
            monkeypatch.setattr(_ScriptedAlert, name, lambda self: None)


async def _remembers(client, server, lands_on=REFUSED_PAGE):
    await opened(client, url=GO)
    await client.call_tool("end_browser", {})
    server.driver.redirects[GO] = lands_on


async def test_a_page_that_keeps_a_dialog_open_reaches_the_stuck_answer(
    server, monkeypatch, everything_logged
):
    server.driver.redirects[GO] = REFUSED_PAGE
    _keeps_a_dialog(server, monkeypatch, stays_up=True)
    async with Client(server.mcp.server) as client:
        said = await refused(client, "open_session", {"url": GO})
    assert said == landed("open_session", STUCK)
    quiet([said, *everything_logged()])


@pytest.mark.parametrize(
    "lands_on, site",
    [(REFUSED_PAGE, "other.example"), ("https://a..example.com/", faults.UNREAD_PAGE)],
    ids=["refused", "unread"],
)
@pytest.mark.parametrize("stays_up", [False, True], ids=["answered", "stays-up"])
async def test_a_remembered_page_that_cannot_be_cleared_says_so(
    server, monkeypatch, everything_logged, lands_on, site, stays_up
):
    alive(server, monkeypatch)
    off = OFF if lands_on == REFUSED_PAGE else "a page off this workspace's sites"
    async with Client(server.mcp.server) as client:
        await _remembers(client, server, lands_on)
        _keeps_a_dialog(server, monkeypatch, stays_up)
        told = await answered(client)
        again = await answered(client)
    assert told["cleared"] == STUCK_LED.format(site=site)
    for answer in (told, again):
        assert (answer["url"], answer["off_sites"]) == ("", off)
        assert "flows_here" not in answer
    # A join's answer never had a title.
    assert told["title"] is None and "title" not in again
    assert again["joined"] is True
    assert server.workspaces.context(KEY)["url"] == GO
    quiet([str(told), str(again), *everything_logged()])


async def test_a_named_open_that_is_stuck_is_shown_so_when_joined(server, monkeypatch):
    alive(server, monkeypatch)
    server.driver.redirects[GO] = REFUSED_PAGE
    _keeps_a_dialog(server, monkeypatch, stays_up=False)
    async with Client(server.mcp.server) as client:
        await refused(client, "open_session", {"url": GO})
        again = await answered(client)
    assert (again["url"], again["off_sites"]) == ("", OFF)


async def test_a_stuck_tab_that_is_cleared_later_is_no_longer_said(server, monkeypatch):
    alive(server, monkeypatch)
    async with Client(server.mcp.server) as client:
        await _remembers(client, server)
        with monkeypatch.context() as dialog:
            _keeps_a_dialog(server, dialog, stays_up=False)
            await answered(client)
        assert await refused(client, "interact", CLICK) == moved()
        again = await answered(client)
    assert "off_sites" not in again and again["url"] == GO


async def test_a_reopen_that_cannot_clear_its_page_says_one_thing(
    server, monkeypatch, everything_logged
):
    alive(server, monkeypatch, False)
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        server.driver.redirects[GO] = REFUSED_PAGE
        _keeps_a_dialog(server, monkeypatch, stays_up=False)
        said = await refused(client, "extract", {"selector": {"css": "h1"}})
        again = await answered(client)
    sentence = STUCK_LED.format(site="other.example")
    assert said.startswith(
        moved("could not be cleared: end this browser with end_browser").split(
            " An admin"
        )[0]
    )
    assert sentence[1:] in said and "about:blank" not in said
    assert (again["url"], again["off_sites"]) == ("", OFF)
    quiet([said, str(again), *everything_logged()])


@pytest.mark.parametrize("breaks", FIRST_PAGE_FAILS, ids=FAILS_IDS)
async def test_a_remembered_page_that_fails_off_the_lists_is_a_landing(
    server, monkeypatch, everything_logged, breaks
):
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        await client.call_tool("end_browser", {})
        breaks(server, monkeypatch)
        first = await answered(client)
        await client.call_tool("end_browser", {})
        server.driver.redirects[GO] = REFUSED_PAGE
        second = await answered(client)
    for told in (first, second):
        assert (told["url"], told["title"], told["cleared"]) == ("about:blank", "", LED)
    assert server.workspaces.context(KEY)["url"] == GO
    quiet([str(first), str(second), *everything_logged()])


NETERROR = "about:neterror?e=connectionFailure&u={}&c=UTF-8&d=Private"


def _ends_on(server, monkeypatch, page, error):
    """The first page fails, leaving the tab on the browser's ``page``."""
    real = ScriptedDriver.get

    def get(self, url):
        real(self, url)
        if url != "about:blank":
            lands(server, url=page)
            raise WebDriverException(error)

    monkeypatch.setattr(ScriptedDriver, "get", get)


def _neterror(server, monkeypatch):
    page = NETERROR.format(quote(REFUSED_PAGE, safe=""))
    _ends_on(server, monkeypatch, page, f"Reached error page: {page}")


def _no_url(failure):
    def breaks(server, monkeypatch):
        _ends_on(server, monkeypatch, REFUSED_PAGE, f"at {REFUSED_PAGE} Private")

        def read(self):
            raise failure

        monkeypatch.setattr(ScriptedDriver, "current_url", property(read))

    return breaks


UNOPENED = (
    "the page could not be opened, and where it stopped cannot be checked "
    "against this workspace's sites lists: retry with another url, or "
    "open_session(fresh=true)"
)


@pytest.mark.parametrize(
    "breaks, answer",
    [
        (_neterror, UNREAD),
        (
            _no_url(
                UnexpectedAlertPresentException("open", alert_text="Private alert")
            ),
            UNOPENED,
        ),
        (_no_url(TimeoutException(f"timed out on {REFUSED_PAGE}")), UNOPENED),
    ],
    ids=["neterror", "dialog", "timeout"],
)
@pytest.mark.parametrize("surface", ["mcp", "http"])
async def test_a_failed_first_page_says_nothing_of_where_it_stopped(
    server, monkeypatch, everything_logged, breaks, answer, surface
):
    breaks(server, monkeypatch)
    if surface == "mcp":
        async with Client(server.mcp.server) as client:
            said = await refused(client, "open_session", {"url": GO})
    else:
        response = http_of(server).post("/browser", json={"url": GO})
        assert response.status_code == 409, response.text
        said = response.json()["error"]
    assert said == answer
    logged = everything_logged()
    assert any("a first page" in line for line in logged)
    quiet([said, *logged])


async def test_a_neterror_on_a_remembered_page_is_a_landing(
    server, monkeypatch, everything_logged
):
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        await client.call_tool("end_browser", {})
        _neterror(server, monkeypatch)
        told = await answered(client)
    assert (told["url"], told["cleared"]) == ("about:blank", LED)
    quiet([str(told), *everything_logged()])


@pytest.mark.parametrize(
    "page",
    ["chrome-error://chromewebdata/", NETERROR.format(quote(ALLOWED, safe=""))],
    ids=["chrome-error", "neterror-allowed"],
)
async def test_an_error_page_that_quotes_nothing_refused_keeps_the_drivers_error(
    server, monkeypatch, page
):
    _ends_on(server, monkeypatch, page, "net::ERR_CONNECTION_REFUSED")
    async with Client(server.mcp.server) as client:
        said = await refused(client, "open_session", {"url": GO})
    assert "net::ERR_CONNECTION_REFUSED" in said


async def test_a_stuck_tab_that_moves_on_by_itself_is_no_longer_said(
    server, monkeypatch
):
    alive(server, monkeypatch)
    async with Client(server.mcp.server) as client:
        await _remembers(client, server)
        with monkeypatch.context() as dialog:
            _keeps_a_dialog(server, dialog, stays_up=False)
            await answered(client)
        lands(server, url=NEXT)
        await client.call_tool("interact", CLICK)
        again = await answered(client)
    assert "off_sites" not in again


# WS-106: the sites a workspace was refused lately.


def listed(server):
    """The config GET's `refused`, as the admin reads it."""
    answer = http_of(server).get(f"/admin/workspaces/{WS}/config")
    assert answer.status_code == 200, answer.text
    return answer.json()["refused"]


def brief(entries):
    return [(e["site"], e["list"], e["count"]) for e in entries]


def kept_on_record(server):
    record = server.workspaces.store.get(WS)
    return [] if record is None else brief(record.refused)


ELSEWHERE = [("other.example", "allow", 1)]


async def test_every_refusal_is_kept_once(server):
    ports = ("https://two.example/b?q=1", "https://other.example:8443/c#frag")
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        # WS-102, a named URL.
        await refused(client, "navigate", {"url": "https://one.example/a?token=t"})
        # WS-104, a landing with two popups.
        on_script(
            server,
            "open(",
            lambda: [
                lands(server, h, u) for h, u in zip(("w2", "w3"), ports, strict=True)
            ],
        )
        await refused(client, "execute_script", {"script": "open(1)"})
        # WS-105, a move between calls.
        lands(server, url="https://three.example/d")
        await refused(client, "interact", CLICK)
        # WS-103, a remembered page the lists now refuse.
        await client.call_tool("end_browser", {})
        (server.folder / CONFIG_FILE).write_text(
            "sites:\n  allow: [example.com]\n  block: [example.com]\n"
        )
        assert "cleared" in await answered(client)
    answer = listed(server)
    assert brief(answer) == [
        ("example.com", "block", 1),
        ("three.example", "allow", 1),
        # Two of one call, in the order the check cleared them.
        ("two.example", "allow", 1),
        ("other.example:8443", "allow", 1),
        ("one.example", "allow", 1),
    ]
    assert kept_on_record(server) == brief(answer)
    # WS-107: the site, and nothing else of the page.
    assert all(set(e) == {"site", "list", "count", "at"} for e in answer)
    assert all(type(e["at"]) is int for e in answer)
    stored = server.workspaces.store.get(WS).refused
    for text in (json.dumps(answer), json.dumps(stored)):
        for part in ("https", "/", "token", "q=1", "frag", "Private"):
            assert part not in text


@pytest.mark.parametrize("surface", ["mcp", "http"])
async def test_a_site_refused_again_is_counted(server, surface):
    async with Client(server.mcp.server) as client:
        await opened(client)
        for _ in range(2):
            if surface == "mcp":
                await refused(client, "navigate", {"url": REFUSED_PAGE})
            else:
                http_of(server).post("/browser/navigate", json={"url": REFUSED_PAGE})
    assert brief(listed(server)) == [("other.example", "allow", 2)]


def _writes(server, monkeypatch):
    """The key of every record the store writes. `_written` is the one place a
    `MemoryStore` stores one, whichever method asked."""
    written = []
    real = server.workspaces.store._written

    def write(key, *args):
        written.append(key)
        return real(key, *args)

    monkeypatch.setattr(server.workspaces.store, "_written", write)
    return written


async def test_a_refusal_adds_no_write(server, monkeypatch):
    async with Client(server.mcp.server) as client:
        await opened(client)
        writes = _writes(server, monkeypatch)
        await client.call_tool("navigate", {"url": NEXT})
        allowed = sorted(writes)
        writes.clear()
        await refused(client, "navigate", {"url": REFUSED_PAGE})
    assert WS in allowed and sorted(writes) == allowed
    assert kept_on_record(server) == ELSEWHERE


async def test_a_click_that_lands_off_the_lists_is_counted_once(server):
    # The read of the landing is refused too, and the tab check clears it.
    async with Client(server.mcp.server) as client:
        await opened(client)
        on_click(server)
        await refused(client, "interact", CLICK)
    assert brief(listed(server)) == ELSEWHERE


async def test_a_write_that_finds_no_record_loses_no_refusal(server, monkeypatch):
    alive(server, monkeypatch)
    async with Client(server.mcp.server) as client:
        await opened(client)
        # The workspace's record lapsed under a live session.
        server.workspaces.store.delete(WS)
        await refused(client, "navigate", {"url": REFUSED_PAGE})
        assert server.workspaces.store.get(WS) is None
        assert brief(listed(server)) == ELSEWHERE
        await opened(client)
        await client.call_tool("navigate", {"url": NEXT})
    assert kept_on_record(server) == ELSEWHERE
    assert brief(listed(server)) == ELSEWHERE


async def test_a_refused_open_shows_at_once_and_is_kept_by_the_next_call(server):
    async with Client(server.mcp.server) as client:
        await refused(client, "open_session", {"url": REFUSED_PAGE})
        assert server.workspaces.store.get(WS) is None
        assert brief(listed(server)) == ELSEWHERE
        await opened(client)
    assert kept_on_record(server) == ELSEWHERE
    assert brief(listed(server)) == ELSEWHERE


async def test_a_failed_write_loses_no_refusal(server, monkeypatch):
    async with Client(server.mcp.server) as client:
        await opened(client)
        real = server.workspaces.store.change
        failed = []

        def change(key, fn, **kwargs):
            if key == WS and not failed:
                failed.append(True)
                raise ConnectionError("the store is away")
            return real(key, fn, **kwargs)

        monkeypatch.setattr(server.workspaces.store, "change", change)
        await refused(client, "navigate", {"url": REFUSED_PAGE})
        assert failed and not kept_on_record(server)
        assert brief(listed(server)) == ELSEWHERE
        await client.call_tool("navigate", {"url": NEXT})
    assert kept_on_record(server) == ELSEWHERE


async def test_nothing_on_the_mcp_surface_lists_them(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        await refused(client, "navigate", {"url": REFUSED_PAGE})
        for uri in ("workspace://current", "workspace://current/config"):
            assert "other.example" not in await _resource(client, uri)
    assert kept_on_record(server) == ELSEWHERE


async def test_a_step_that_is_refused_is_kept(server):
    step = {"tool": "navigate", "args": {"url": REFUSED_PAGE}}
    async with Client(server.mcp.server) as client:
        await opened(client)
        await ran(client, server, step)
    assert kept_on_record(server) == ELSEWHERE


async def test_a_read_refused_while_held_is_kept(server, held):
    async with Client(server.mcp.server) as client:
        await opened(client)
        held.held = True
        lands(server)
        said = await refused(client, "extract", {"selector": {"css": "h1"}})
    assert said == UNREAD
    assert page_of(server) == REFUSED_PAGE
    assert kept_on_record(server) == ELSEWHERE


@pytest.mark.parametrize("remembered", [False, True], ids=["named", "remembered"])
async def test_an_open_that_lands_off_the_lists_is_kept(
    server, monkeypatch, remembered
):
    alive(server, monkeypatch)
    async with Client(server.mcp.server) as client:
        if remembered:
            await _remembers(client, server)
            await answered(client)
        else:
            server.driver.redirects[GO] = REFUSED_PAGE
            await refused(client, "open_session", {"url": GO})
    assert brief(listed(server)) == ELSEWHERE


async def test_a_reopen_that_lands_off_the_lists_is_kept(server, monkeypatch):
    alive(server, monkeypatch, False)
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        server.driver.redirects[GO] = REFUSED_PAGE
        await client.call_tool("extract", {"selector": {"css": "h1"}})
    assert kept_on_record(server) == ELSEWHERE


async def test_a_first_page_that_fails_off_the_lists_is_kept(server, monkeypatch):
    async with Client(server.mcp.server) as client:
        _quits(server, monkeypatch)
        _go_fails(server, monkeypatch)
        await refused(client, "open_session", {"url": GO})
    assert brief(listed(server)) == ELSEWHERE


async def test_a_page_with_no_readable_site_is_not_kept(server):
    async with Client(server.mcp.server) as client:
        await opened(client)
        lands(server, url="https://a..example.com/")
        await refused(client, "interact", CLICK)
    assert listed(server) == []


async def test_forgetting_a_workspace_drops_what_waits(server):
    async with Client(server.mcp.server) as client:
        await refused(client, "open_session", {"url": REFUSED_PAGE})
    server.workspaces.forget(WS)
    assert listed(server) == []


@pytest.mark.parametrize(
    "failure, raised",
    [
        (InvalidSessionIdException("gone"), InvalidSessionIdException),
        (MaxRetryError(None, "/url", "refused"), MaxRetryError),
        (WebDriverException(f"tab crashed at {REFUSED_PAGE}"), faults.NodeLost),
    ],
    ids=["gone", "unreachable", "lost"],
)
def test_a_first_page_whose_browser_is_gone_says_so_itself(server, failure, raised):
    server.driver.raising["get"] = failure
    server.driver.raising["current_url"] = failure
    judge = server.workspaces.sites_rule(KEY).refusal
    with pytest.raises(raised):
        server.actions.open_session(url=GO, judge=judge)


async def test_an_ended_browser_drops_its_stuck_mark(server, monkeypatch):
    server.driver.redirects[GO] = REFUSED_PAGE
    _keeps_a_dialog(server, monkeypatch, stays_up=False)
    async with Client(server.mcp.server) as client:
        await refused(client, "open_session", {"url": GO})
        assert server.workspaces._stuck
        await client.call_tool("end_browser", {})
    assert not server.workspaces._stuck


async def test_a_join_after_a_restart_shows_the_remembered_page(server, monkeypatch):
    alive(server, monkeypatch)
    async with Client(server.mcp.server) as client:
        await opened(client, url=GO)
        await client.call_tool("end_browser", {})
        server.driver.redirects[GO] = REFUSED_PAGE
        _keeps_a_dialog(server, monkeypatch, stays_up=False)
        assert (await answered(client))["off_sites"] == OFF
        # The mark is the process's: a restart is a process with none.
        server.workspaces._stuck.clear()
        again = await answered(client)
    assert again["joined"] is True
    assert again["url"] == GO and "off_sites" not in again
