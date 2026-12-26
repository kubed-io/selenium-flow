"""Where a workspace has been: the history on its record.

One entry per origin, newest first, and the current page is the top one. Only
a page with an origin enters it, and a URL withheld after a secret write
records nothing. Entries expire with the record's TTL, the top one
excepted."""

import json
import time
from types import SimpleNamespace

import pytest

from kubed.selenium_flow.workspace.store import (
    HISTORY_CAP,
    MemoryStore,
    RedisStore,
    Workspace,
)
from kubed.selenium_flow.workspace.workspaces import Caller

from .conftest import NAMED, NAMED_KEY, RecordingActions, manager
from .fakes import FakeRedis, record_of, seated, shared_of
from .test_workspaces import LOGIN_HINT

pytestmark = pytest.mark.unit

DAY = 86400.0

# `run_one` is canned in these tests; the run only looks the flow up first.
SOME_FLOW = SimpleNamespace(get=lambda workspace, name: {"steps": []})


def origins(record):
    return [v["origin"] for v in record.history]


def test_a_page_bumps_its_origin_to_the_top_with_its_url_and_time():
    record = (
        Workspace()
        .visited("https://a.test/1", now=10.0)
        .visited("https://b.test/", now=20.0)
    )
    record = record.visited("https://a.test/2", now=30.0)
    assert record.history == [
        {
            "origin": "https://a.test",
            "url": "https://a.test/2",
            "at": 30.0,
            "session": "default",
        },
        {
            "origin": "https://b.test",
            "url": "https://b.test/",
            "at": 20.0,
            "session": "default",
        },
    ]


def test_the_current_url_is_the_top_of_the_history():
    assert Workspace().page("default") == ""
    assert (
        Workspace().visited("https://a.test/x", now=1.0).page("default")
        == "https://a.test/x"
    )


def test_a_page_with_no_origin_or_a_withheld_url_records_nothing():
    record = Workspace().visited("https://a.test/x", now=1.0)
    for nowhere in (None, "", "about:blank", "data:text/html,hi"):
        assert record.visited(nowhere, now=2.0).history == record.history


def test_below_the_top_a_route_stays_and_a_token_goes():  # rulings 4, 9; Review Focus 2
    record = Workspace().visited("https://p.test/#/workspace?file-id=F", now=1.0)
    record = record.visited("https://o.test/cb#access_token=T", now=2.0)
    record = record.visited("https://q.test/#!/home", now=3.0)
    assert [v["url"] for v in record.history] == [
        "https://q.test/#!/home",
        "https://o.test/cb",
        "https://p.test/#/workspace",
    ]


def test_only_the_current_page_keeps_its_query_and_fragment():
    # An OAuth callback's code, a reset link's token: values that only a reopen
    # of the current page could need.
    record = Workspace().visited("https://u:p@a.test/cb?code=XYZ#state=1", now=1.0)
    assert record.page("default") == "https://u:p@a.test/cb?code=XYZ#state=1"
    record = record.visited("https://b.test/reset?token=T", now=2.0)
    assert [v["url"] for v in record.history] == [
        "https://b.test/reset?token=T",
        "https://a.test/cb",
    ]


def test_several_pages_are_recorded_in_order():
    record = Workspace().visited(
        "https://a.test/", "https://b.test/", "https://a.test/z", now=5.0
    )
    assert [v["url"] for v in record.history] == ["https://a.test/z", "https://b.test/"]


def test_an_entry_older_than_the_ttl_goes_but_the_top_one_stays():
    # The head's top: the head lasts as the workspace does (WS-87).
    record = (
        Workspace(sessions=["default"])
        .visited("https://old.test/", now=0.0)
        .visited("https://mid.test/", now=10.0)
    )
    later = record.visited(None, now=DAY + 20.0, ttl=DAY)
    assert origins(later) == ["https://mid.test"], (
        "both expired; the top is where a reopen goes"
    )


def test_at_most_a_hundred_entries_and_the_oldest_goes_first():
    record = Workspace()
    for i in range(HISTORY_CAP + 5):
        record = record.visited(f"https://h{i}.test/", now=float(i))
    assert len(record.history) == HISTORY_CAP
    assert record.history[0]["origin"] == f"https://h{HISTORY_CAP + 4}.test"
    assert record.history[-1]["origin"] == "https://h5.test"


@pytest.mark.parametrize(
    "store", [MemoryStore(), RedisStore(FakeRedis(), prefix="p:")], ids=lambda s: s.kind
)
def test_both_stores_round_trip_the_history(store):
    record = (
        Workspace(sessions=["default"])
        .visited("https://a.test/1", now=1.0)
        .visited("https://b.test/2", now=2.0)
    )
    store.set("k", record)
    assert shared_of(store, "k").history == record.history
    assert shared_of(store, "k").page("default") == "https://b.test/2"


def test_a_record_from_before_the_history_reads_as_having_been_nowhere():
    raw = '{"session_id": "s", "set_by": {}, "url": "https://a.test/x"}'
    old = Workspace.from_json(raw)
    assert (old.old.session.session_id, old.history, old.page("default")) == (
        "s",
        [],
        "",
    )


def test_a_malformed_entry_is_dropped_not_fatal():
    raw = (
        '{"session_id": "s", "history": ['
        '{"origin": "https://a.test", "url": "https://a.test/", "at": 1.0}, '
        '{"origin": 3}, "x", '
        '{"origin": "https://b.test", "url": "https://b.test/", "at": "soon"}]}'
    )
    assert Workspace.from_json(raw).history == [
        {
            "origin": "https://a.test",
            "url": "https://a.test/",
            "at": 1.0,
            "session": "default",
        }
    ]
    assert Workspace.from_json('{"session_id": "s", "history": {"a": 1}}').history == []


def test_a_stored_url_that_does_not_parse_is_dropped_not_tripped_on():
    raw = json.dumps(
        {
            "history": [
                {"origin": "https://a.test", "url": "https://a.test/", "at": 2.0},
                {"origin": "https://b.test", "url": "https://[broken/path", "at": 1.0},
            ]
        }
    )
    record = Workspace.from_json(raw)
    assert origins(record) == ["https://a.test"]
    assert origins(record.visited("https://c.test/", now=3.0)) == [
        "https://c.test",
        "https://a.test",
    ]


def test_touch_bumps_the_history_and_a_withheld_url_still_slides_the_ttl():
    clock = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: clock[0])
    workspaces = manager(store=store)
    seated(store, NAMED)
    workspaces.remember(NAMED_KEY, "abc", "https://a.test/")
    workspaces.touch(NAMED_KEY, "https://b.test/")
    clock[0] += 50
    workspaces.touch(NAMED_KEY, None)
    clock[0] += 50
    assert record_of(store, NAMED) is not None, (
        "the session expired while it was being used"
    )
    record = shared_of(store, NAMED)
    assert record is not None, "the workspace expired while it was being used"
    assert origins(record) == ["https://b.test", "https://a.test"]


def test_touch_from_a_browser_the_record_no_longer_names_records_nothing():
    workspaces = manager()
    seated(workspaces.store, NAMED)
    workspaces.remember(NAMED_KEY, "new", "https://a.test/")
    workspaces.touch(NAMED_KEY, "https://elsewhere.test/", browser="old")
    assert shared_of(workspaces.store, NAMED).page("default") == "https://a.test/"


def test_a_save_never_reads_an_origin_that_aged_out_since_the_last_call():
    # The save reads `visited` before its own touch prunes.
    m = manager(RecordingActions())
    now = time.time()
    seated(
        m.store,
        NAMED,
        history=[
            {"origin": "https://new.test", "url": "https://new.test/", "at": now},
            {
                "origin": "https://old.test",
                "url": "https://old.test/",
                "at": now - DAY - 10,
            },
        ],
    )
    assert m.visited(NAMED_KEY) == ["https://new.test"]


def test_opening_another_browser_keeps_where_the_workspace_has_been():
    workspaces = manager(RecordingActions())
    seated(workspaces.store, NAMED)
    workspaces.remember(NAMED_KEY, "one", "https://a.test/")
    workspaces.remember(NAMED_KEY, "two", "https://b.test/", replacing="one")
    assert origins(shared_of(workspaces.store, NAMED)) == [
        "https://b.test",
        "https://a.test",
    ]


def test_ending_a_browser_keeps_the_history():
    workspaces = manager(RecordingActions())
    seated(workspaces.store, NAMED)
    workspaces.remember(NAMED_KEY, "one", "https://a.test/")
    workspaces.end_browser(Caller(NAMED))
    assert shared_of(workspaces.store, NAMED).page("default") == "https://a.test/"


# ---- a flow run writes every page it reached, in one update ------------------


def run_reporting(monkeypatch, report):
    """`run_for` around a canned run report: what reaches the history is
    decided from the report alone, in one store write."""
    from kubed.selenium_flow.flows import api as flowapi

    monkeypatch.setattr(flowapi, "run_one", lambda *a, **kw: report)
    workspaces = manager(RecordingActions())
    workspaces.open_browser(Caller(NAMED), url="https://start.test/")
    writes = []
    real = workspaces.store.update

    def counting(key, fn):
        writes.append(key)
        return real(key, fn)

    monkeypatch.setattr(workspaces.store, "update", counting)
    flowapi.run_for(SOME_FLOW, workspaces.actions, workspaces, NAMED, "login")
    return workspaces, writes


def run_hinting(monkeypatch, report, flush=None, settles=None, asked=None):
    """`run_for` around a canned run report, with a flow hinted for every
    page, so only the decision that a page is new keeps the field off: the
    report `run_for` answered. ``flush`` is the pages a save step's flush is
    handed, when the run has one; ``settles`` collects each settle's
    ``hint``, and ``asked`` each URL a hint was asked for, in order."""
    from kubed.selenium_flow.flows import api as flowapi

    def run_one(*a, **kw):
        if flush is not None:
            kw["before_save"](flush)
        return report

    monkeypatch.setattr(flowapi, "run_one", run_one)
    workspaces = manager(RecordingActions())
    workspaces.open_browser(Caller(NAMED), url="https://start.test/")

    def hints(name, url):
        if asked is not None:
            asked.append(url)
        return [LOGIN_HINT]

    workspaces.hints = hints
    if settles is not None:
        real = workspaces.settle

        def settle(name, result, **kw):
            settles.append(kw.get("hint", True))
            return real(name, result, **kw)

        monkeypatch.setattr(workspaces, "settle", settle)
    answered = flowapi.run_for(
        SOME_FLOW, workspaces.actions, workspaces, NAMED, "login"
    )
    return workspaces, answered


def test_a_run_hints_from_where_it_ended_against_where_it_began(
    monkeypatch,
):  # ruling 20
    asked = []
    _, report = run_hinting(
        monkeypatch,
        {
            "status": "ok",
            "steps": [{"n": 1, "ok": True, "url": "https://start.test/login"}],
            "url": "https://start.test/login",
        },
        asked=asked,
    )
    assert report["flows_here"] == [LOGIN_HINT]
    assert asked == ["https://start.test/login"], "asked once, for where it ended"


def test_a_run_that_ends_on_a_withheld_page_hints_nothing(monkeypatch):  # ruling 6
    asked = []
    _, report = run_hinting(
        monkeypatch,
        {
            "status": "ok",
            "steps": [
                {"n": 1, "ok": True, "url": "https://start.test/login"},
                {"n": 2, "ok": True},
            ],
            "url": "https://start.test/search?q=[hidden]",
            "url_redacted": True,
        },
        asked=asked,
    )
    assert "flows_here" not in report
    assert asked == [], "the login page is behind it: no hint for a page left"


def test_a_run_that_saved_and_came_back_hints_nothing(monkeypatch):  # Review Focus 5
    asked = []
    _, report = run_hinting(
        monkeypatch,
        {
            "status": "ok",
            "steps": [
                {"n": 1, "ok": True, "url": "https://start.test/login"},
                {"n": 2, "ok": True, "url": "https://start.test/"},
            ],
            "url": "https://start.test/",
        },
        flush=["https://start.test/login"],
        asked=asked,
    )
    assert "flows_here" not in report
    assert asked == [], "back where it began: no page to hint for"


def test_the_flush_before_a_save_never_hints(monkeypatch):  # ruling 20
    settles, asked = [], []
    run_hinting(
        monkeypatch,
        {
            "status": "ok",
            "steps": [{"n": 1, "ok": True, "url": "https://start.test/login"}],
            "url": "https://start.test/login",
        },
        flush=["https://start.test/login"],
        settles=settles,
        asked=asked,
    )
    assert settles == [False, True], "the flush, then the run's end"
    assert asked == ["https://start.test/login"], "only the run's end asked"


def test_a_flow_run_records_each_steps_page_in_order_in_one_write(monkeypatch):
    workspaces, writes = run_reporting(
        monkeypatch,
        {
            "status": "ok",
            "steps": [
                {"n": 1, "ok": True, "url": "https://app.test/login"},
                {"n": 2, "ok": True, "url": "https://sso.test/auth"},
                {"n": 3, "ok": True},
                {"n": 4, "ok": True, "url": "https://app.test/home"},
            ],
            "url": "https://app.test/home",
        },
    )
    assert [v["url"] for v in shared_of(workspaces.store, NAMED).history] == [
        "https://app.test/home",
        "https://sso.test/auth",
        "https://start.test/",
    ]
    # One update of each record for the whole run: the session's, then the
    # workspace's, which holds the history.
    assert writes == [NAMED_KEY, NAMED], "one update for the whole run"


def test_a_failed_step_and_a_redacted_end_record_nothing(monkeypatch):
    workspaces, _ = run_reporting(
        monkeypatch,
        {
            "status": "failed",
            "steps": [
                {"n": 1, "ok": True, "url": "https://app.test/login"},
                {"n": 2, "ok": False, "url": "https://other.test/?q=[hidden]"},
            ],
            "url": "https://other.test/?q=[hidden]",
            "url_redacted": True,
        },
    )
    assert [v["url"] for v in shared_of(workspaces.store, NAMED).history] == [
        "https://app.test/login",
        "https://start.test/",
    ]


def test_a_run_that_went_nowhere_still_slides_the_ttl(monkeypatch):
    workspaces, writes = run_reporting(
        monkeypatch, {"status": "ok", "steps": [{"n": 1, "ok": True}]}
    )
    assert writes == [NAMED_KEY, NAMED]
    assert shared_of(workspaces.store, NAMED).page("default") == "https://start.test/"
