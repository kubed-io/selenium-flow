"""A page that lands off the sites lists is cleared and said (WS-104, WS-105).

The real `Actions` over a `ScriptedDriver`, with and without a BiDi channel: a
window in ``driver.pages`` is a tab, and moving its URL is the page moving.
"""

import pytest
from selenium.common.exceptions import (
    InvalidSessionIdException,
    TimeoutException,
    UnexpectedAlertPresentException,
    WebDriverException,
)
from urllib3.exceptions import MaxRetryError, ProtocolError, ReadTimeoutError

from kubed.selenium_flow import errors, faults
from kubed.selenium_flow.core.tabs import (
    CLEARING,
    Cleared,
    Clearing,
    names_url,
    refuse_landed,
    refuse_moved,
)
from kubed.selenium_flow.flows.places import parse_site
from kubed.selenium_flow.workspace.sites import SitesRule

from . import site_data_fakes
from .fakes import FakeChannel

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
