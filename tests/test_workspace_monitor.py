"""What the workspaces tell the monitor, and the Grid's idle timeout they keep."""

import json
from dataclasses import replace

import pytest

from kubed.selenium_flow.workspace.store import Session
from kubed.selenium_flow.workspace.workspaces import Caller, Workspaces

from .conftest import NAMED, NAMED_KEY, RecordingActions
from .fakes import WorkspaceActions, caller, record_of, seated

pytestmark = pytest.mark.unit

# The key of the session `caller()` reaches: its own, in the workspace `bot`.
BOT = "bot/default"


class Announced:
    """Stands in for the monitor: what the manager announced, in order."""

    def __init__(self):
        self.calls = []

    def opened(self, workspace, session_id, browser, grid_timeout, *, reopened=False):
        self.calls.append(
            ("opened", workspace, session_id, browser, grid_timeout, reopened)
        )

    def ended(self, workspace, session_id, cause):
        self.calls.append(("ended", workspace, session_id, cause))
        return True


def manager(monitor=None):
    return Workspaces(WorkspaceActions(), monitor=monitor)


def test_an_open_keeps_the_grids_timeout_and_announces_the_browser():
    announced = Announced()
    m = manager(announced)
    m.open_browser(caller(), browser="firefox")
    assert record_of(m.store, "bot").grid_timeout == 300
    assert announced.calls == [("opened", BOT, "grid0001", "firefox", 300, False)]


def test_a_timeout_the_grid_will_not_give_is_none_and_the_open_goes_on():
    m = manager()
    m.actions.grid.timeout_fails = True
    result = m.open_browser(caller())
    assert (
        result["workspace"] == "bot" and record_of(m.store, "bot").grid_timeout is None
    )


def test_the_timeout_survives_the_browser_and_is_described():
    m = manager()
    m.open_browser(caller())
    m.end_browser(caller())
    record = record_of(m.store, "bot")
    assert not record.attached and record.grid_timeout == 300
    assert m.describe(caller())["grid_timeout"] == 300


def test_a_status_with_no_record_has_no_timeout():
    assert manager().describe(caller())["grid_timeout"] is None


def test_end_announces_ended_and_a_failed_quit_announces_nothing():
    announced = Announced()
    m = manager(announced)
    m.open_browser(caller())
    m.end_browser(caller())
    assert announced.calls[-1] == ("ended", BOT, "grid0001", "ended")
    m.open_browser(caller())
    m.actions.quit_fails = True
    m.end_browser(caller())
    assert [c for c in announced.calls if c[0] == "ended"] == [
        ("ended", BOT, "grid0001", "ended")
    ]


def test_ended_is_announced_once_the_record_no_longer_names_the_browser():
    """A subscriber that redraws on `ended` (the admin broadcast) reads the
    store, and must not draw the session it was told had gone."""
    seen = []

    class Watching(Announced):
        def ended(self, workspace, session_id, cause):
            seen.append(m.store.get(workspace).attached)
            return super().ended(workspace, session_id, cause)

    m = manager(Watching())
    m.open_browser(caller())
    m.end_browser(caller())
    assert seen == [False]


def test_a_reap_found_by_a_call_is_lost_and_the_reopen_is_announced():
    announced = Announced()
    m = manager(announced)
    m.open_browser(caller())
    m.actions.grid.alive.clear()  # the Grid reaped it
    m.actions.grid.timeouts["grid0002"] = 600  # a node with another timeout
    assert m.resolve(BOT) == "grid0002"
    assert announced.calls[1:] == [
        ("ended", BOT, "grid0001", "lost"),
        ("opened", BOT, "grid0002", "chrome", 600, True),
    ]
    assert record_of(m.store, "bot").grid_timeout == 600


def test_a_racing_opens_loser_is_announced_ended_and_never_opened():
    announced = Announced()
    m = manager(announced)
    seated(m.store, "bot", session_id="winner")
    kept = m.remember(BOT, "loser", replacing=None)
    assert kept == "winner"
    assert announced.calls == [("ended", BOT, "loser", "ended")]


def test_without_a_monitor_nothing_is_announced_and_nothing_fails():
    m = manager()
    m.open_browser(caller())
    m.end_browser(caller())
    assert record_of(m.store, "bot").grid_timeout == 300


def test_an_old_held_report_reads_as_reaped():  # Review Focus 2
    raw = {
        "session_id": "a",
        "set_by": {},
        "opened_at": 5.0,
        "reopened": {"browser": "a", "report": {"restored": ["x.test"]}},
    }
    record = Session.from_json(json.dumps(raw))
    assert record.called_at == 0.0
    assert record.notice == {"cause": "reaped", "report": {"restored": ["x.test"]}}
    assert replace(record, session_id="b").notice is None


@pytest.mark.parametrize(
    "raw, read",
    [
        ("12.5", 12.5),
        ('"x"', 0.0),
        ("null", 0.0),
        ("-5", 0.0),
        ("true", 0.0),
        (str(10**400), 0.0),
    ],
)
def test_a_stored_called_at_is_read_only_when_it_is_a_number(raw, read):
    record = Session.from_json(
        f'{{"session_id": "a", "set_by": {{}}, "called_at": {raw}}}'
    )
    assert record is not None and record.called_at == read


@pytest.mark.parametrize(
    "raw, read",
    [("12.5", 12.5), ('"x"', 0.0), ("null", 0.0), ("-5", 0.0), ("true", 0.0)],
)
def test_a_stored_pinged_at_is_read_as_called_at_is(raw, read):
    record = Session.from_json(
        f'{{"session_id": "a", "set_by": {{}}, "pinged_at": {raw}}}'
    )
    assert record is not None and record.pinged_at == read
    assert Session.from_json(record.to_json()).pinged_at == read


@pytest.mark.parametrize(
    "raw, read",
    [
        ("12.5", 12.5),
        ("-5", 0.0),
        ("true", 0.0),
        (str(10**400), 0.0),
        ("NaN", 0.0),
        ("Infinity", 0.0),
        ('"12.5"', 12.5),
        ('"nan"', 0.0),
        ('"inf"', 0.0),
        ('"-5"', 0.0),
    ],
)
def test_a_stored_opened_at_is_read_as_called_at_is_when_it_is_a_number(raw, read):
    """Not a number at all, the record is a miss instead."""
    record = Session.from_json(
        f'{{"session_id": "a", "set_by": {{}}, "opened_at": {raw}}}'
    )
    assert record is not None and record.opened_at == read


def test_a_stored_timeout_is_read_back_only_when_it_is_a_positive_int():
    assert Session.from_json('{"grid_timeout": 300}').grid_timeout == 300
    for raw in ('"300"', "0", "-5", "true", "1.5", "null"):
        record = Session.from_json(f'{{"grid_timeout": {raw}}}')
        assert record.grid_timeout is None, raw


class SpyMonitor:
    """Records what the manager tells the monitor."""

    def __init__(self):
        self.told = []

    def __getattr__(self, what):
        def record(*args, **kwargs):
            self.told.append((what, args))

        return record


class StuckActions(RecordingActions):
    """A Grid that answers the quit with an error other than 404."""

    def end_browser(self, session_id):
        raise RuntimeError("grid down")


def let_go(spy, session_id):
    """Whether the monitor was told to stop watching, or that it ended."""
    return any(
        what in ("release", "ended") and session_id in args for what, args in spy.told
    )


def test_a_failed_quit_lets_the_monitor_go_of_the_browser():
    spy = SpyMonitor()
    workspaces = Workspaces(StuckActions(), monitor=spy)
    workspaces.remember(NAMED_KEY, "one", "https://a.test/")
    workspaces.end_browser(Caller(NAMED))
    assert let_go(spy, "one")


def test_a_losing_open_whose_quit_fails_is_not_left_watched():
    spy = SpyMonitor()
    workspaces = Workspaces(StuckActions(), monitor=spy)
    workspaces.remember(NAMED_KEY, "winner", "https://a.test/")
    workspaces.remember(NAMED_KEY, "loser", "https://a.test/")
    assert let_go(spy, "loser")
