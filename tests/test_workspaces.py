"""Workspaces: the name a caller gives, and which browser that resolves to.

Naming is the whole contract now. The tests that matter most are the
ones proving a request that names nothing — or names two things — is *refused*
rather than quietly given a browser, because inventing an identity is how every
tool call opened a browser nobody closed.
"""

import json
import re
import time

import pytest
from pydantic import ValidationError

from kubed.selenium_flow import faults
from kubed.selenium_flow.config import RedisSettings, WorkspaceSettings
from kubed.selenium_flow.core import pointer
from kubed.selenium_flow.mcp import clients as clients_module
from kubed.selenium_flow.names import GLOBAL_WORKSPACE
from kubed.selenium_flow.principal import Principal
from kubed.selenium_flow.workspace.store import (
    DEFAULT_DB,
    MemoryStore,
    RedisStore,
    Session,
    StoreUnavailable,
    Workspace,
    from_settings,
)
from kubed.selenium_flow.workspace.workspaces import (
    BOTH,
    OLD_HEADERS,
    RENAMED,
    UNNAMED,
    WORKSPACE_ALIAS,
    Caller,
    Workspaces,
    values_of,
)

from .conftest import (
    NAMED,
    NAMED_KEY,
    OTHER,
    OTHER_KEY,
    RecordingActions,
    calling_as,
    http,
    manager,
)
from .fakes import FakeRedis, record_of, seated, shared_of, visits

pytestmark = pytest.mark.unit


@pytest.fixture
def workspaces():
    """A manager over `RecordingActions` whose Grid holds ``abc`` alive."""
    actions = RecordingActions()
    actions.grid.alive.add("abc")
    return manager(actions)


# ---- naming the workspace --------------------------------------------------


def caller_of(params=None, headers=None) -> Caller:
    """The caller a request carrying these describes, as the edge reads it."""
    return Caller.from_request(*http(params, headers))


def test_a_name_in_the_query_string_is_the_workspace():
    caller = caller_of({"workspace": "research"})
    assert (caller.name, caller.named_by) == ("research", "query")


@pytest.mark.parametrize(
    ("headers", "named"),
    [
        pytest.param(
            {"sf-workspace": "desk"},
            ("desk", "header"),
            id="a-name-in-the-header-is-the-workspace-too",
        ),
        pytest.param(
            {"sf-workspace": "drk", "x-workspace": "desk"},
            ("drk", "header"),
            id="the-gateways-name-beats-a-callers-x-workspace",
        ),
        pytest.param(
            {"x-workspace": "desk"}, ("desk", "header"), id="x-workspace-alone-names-the-workspace"
        ),
    ],
)
def test_a_header_names_the_workspace(headers, named):
    caller = caller_of(headers=headers)
    assert (caller.name, caller.named_by) == named


NEW = {"sf-workspace": "desk", "sf-browser": "firefox", "sf-version": "130",
       "sf-window-width": "1400", "sf-window-height": "900",
       "sf-page-load-timeout": "40", "sf-script-timeout": "20"}


def test_each_new_header_is_read():
    caller = caller_of(headers=NEW)
    assert (caller.name, caller.named_by) == ("desk", "header")
    assert caller.defaults == {"browser": "firefox", "version": "130", "width": 1400,
                               "height": 900, "page_load_timeout": 40, "script_timeout": 20}


def test_x_workspace_is_not_an_old_header():  # ruling 1
    assert WORKSPACE_ALIAS == "x-workspace"
    assert "X-Workspace" not in OLD_HEADERS
    assert list(OLD_HEADERS) == ["X-Browser", "X-Version", "X-Window-Width", "X-Window-Height",
                                 "X-Page-Load-Timeout", "X-Script-Timeout"]


@pytest.mark.parametrize("old, new", list(OLD_HEADERS.items()))
def test_each_old_header_is_refused_naming_its_new_one_even_beside_it(old, new):  # rulings 2, 9
    caller = caller_of(headers={"sf-workspace": "desk", old.lower(): "1"})
    with pytest.raises(ValueError) as exc:
        caller.name  # noqa: B018
    assert str(exc.value) == RENAMED.format(old=old, new=new) == (
        f"`{old}` is now `{new}`: rename the header")


def test_several_old_headers_are_one_refusal_in_the_tables_order():
    caller = caller_of(headers={"x-script-timeout": "5", "x-workspace": "desk", "x-browser": "chrome"})
    with pytest.raises(ValueError) as exc:
        caller.library  # noqa: B018
    assert str(exc.value) == (
        "`X-Browser` is now `Sf-Browser`: rename the header; "
        "`X-Script-Timeout` is now `Sf-Script-Timeout`: rename the header")


def test_a_blank_old_header_is_no_header():
    assert caller_of(headers={"sf-workspace": "desk", "x-browser": "  "}).name == "desk"


def test_x_workspace_and_a_query_name_is_both():  # ruling 3
    with pytest.raises(ValueError) as exc:
        caller_of({"workspace": "desk"}, {"x-workspace": "desk"}).name  # noqa: B018
    assert str(exc.value) == BOTH


@pytest.mark.parametrize(
    ("headers", "refusal"),
    [
        pytest.param(
            {"x-workspace": ["desk", "drk"]},
            "the request names two workspaces: desk, drk",
            id="x-workspace-given-twice-is-two-names",
        ),
        pytest.param(
            {"sf-workspace": ["drk", "desk"], "x-workspace": ["desk"]},
            "the request names two workspaces: drk, desk",
            id="sf-workspace-given-twice-is-refused-whatever-x-workspace-says",
        ),
    ],
)
def test_a_header_given_twice_is_refused(headers, refusal):
    caller = Caller.from_request({}, headers)
    with pytest.raises(ValueError, match=refusal):
        caller.name  # noqa: B018


def test_sf_workspace_wins_over_an_x_workspace_given_twice():  # ruling 2
    caller = Caller.from_request({}, {"sf-workspace": ["drk"], "x-workspace": ["desk", "other"]})
    assert caller.name == "drk"


def test_a_blank_x_workspace_is_no_name():
    with pytest.raises(ValueError) as exc:
        caller_of(headers={"x-workspace": "  "}).name  # noqa: B018
    assert str(exc.value) == UNNAMED


def test_x_workspace_beside_an_old_header_hears_only_that_one():  # Review Focus 5
    with pytest.raises(ValueError) as exc:
        caller_of(headers={"x-workspace": "desk", "x-browser": "chrome"}).name  # noqa: B018
    assert str(exc.value) == "`X-Browser` is now `Sf-Browser`: rename the header"


def test_an_old_version_header_is_refused_and_never_read():  # Review Focus 2, ruling 11
    caller = caller_of(headers={"sf-workspace": "desk", "x-version": "1.2"})
    with pytest.raises(ValueError, match=re.escape("`X-Version` is now `Sf-Version`")):
        caller.name  # noqa: B018
    assert "version" not in caller.defaults


@pytest.mark.parametrize("params, headers", [({}, {"x-session-key": "desk"}), ({"session": "desk"}, {})])
def test_a_session_name_is_no_name(params, headers):  # ruling 10, revised
    caller = caller_of(params, headers)
    with pytest.raises(ValueError) as exc:
        caller.name  # noqa: B018
    assert str(exc.value) == UNNAMED
    assert caller.library == GLOBAL_WORKSPACE


@pytest.mark.parametrize("params, headers", [({"workspace": "desk"}, {"x-session-key": "other"}),
                                             ({"workspace": "desk", "session": "other"}, {}),
                                             ({"session": "other"}, {"sf-workspace": "desk"})])
def test_a_session_name_beside_a_new_one_is_ignored(params, headers):  # ruling 10, revised
    assert caller_of(params, headers).name == "desk"


def test_a_session_name_beside_an_old_header_leaves_only_its_refusal():  # ruling 10, revised
    caller = caller_of({"session": "desk"}, {"x-browser": "chrome"})
    with pytest.raises(ValueError) as exc:
        caller.name  # noqa: B018
    assert str(exc.value) == "`X-Browser` is now `Sf-Browser`: rename the header"


@pytest.mark.parametrize("path, headers", [("/browser?session=desk", {}), ("/browser", {"X-Session-Key": "desk"})])
def test_a_session_name_is_unnamed_over_http(server, path, headers):  # ruling 10, revised
    from starlette.testclient import TestClient

    from .conftest import TOKEN

    client = TestClient(server.mcp.server.http_app(), headers={"Authorization": f"Bearer {TOKEN}", **headers})
    response = client.get(path)
    assert response.status_code == 400
    assert response.json() == {"error": UNNAMED}


def test_naming_it_twice_is_refused_rather_than_resolved():
    """Dr K's rule, and it replaces a precedence the old surface had. A request
    carrying both has two ideas about who is calling, and picking one hides that
    from whoever wired it up — including an admin who pinned a name in a
    credential and a caller that overrode it from the URL."""
    caller = caller_of({"workspace": "from-url"}, {"sf-workspace": "from-credential"})
    with pytest.raises(ValueError, match="name your workspace once"):
        caller.name  # noqa: B018 - the refusal is the point


def test_a_request_that_names_nothing_names_nothing():
    """None is a real answer, not a failure: it is what `library` turns into the
    shared library and what `name` refuses."""
    assert caller_of().named == ""


def test_stdio_is_one_client_so_a_constant_is_correct(monkeypatch):
    monkeypatch.setattr(clients_module, "request_values", lambda: None)
    assert clients_module.caller() == Caller.stdio()
    assert (Caller.stdio().name, Caller.stdio().named_by) == ("stdio", "stdio")


@pytest.mark.parametrize(
    ("refusal", "params"),
    [
        # A workspace name is a directory name, so it is validated once, here:
        # accepted for the browser and refused later for the library, `?session=my bot`
        # would drive a private browser while saving its flows into the shared library.
        pytest.param(
            "not a usable workspace name",
            {"workspace": "my bot"},
            id="an-unusable-name-is-refused-where-it-arrives",
        ),
        # `global` is read-only to everyone, so a caller that could name itself that
        # would own every workspace's shared flows.
        pytest.param(
            "reserved", {"workspace": "global"}, id="the-shared-library-cannot-be-claimed-as-a-name"
        ),
    ],
)
def test_a_name_that_cannot_be_a_workspace_is_refused(refusal, params):
    with pytest.raises(ValueError, match=refusal):
        caller_of(params).name  # noqa: B018


# ---- one contract, and it is "say who you are" -----------------------------


def test_a_caller_that_named_nothing_is_told_how_to():
    actions = RecordingActions()
    with pytest.raises(ValueError, match=r"\?workspace=") as raised:
        manager(actions).open_browser(caller_of())
    assert "Sf-Workspace" in str(raised.value)
    assert actions.opened == 0, "an unnamed caller must never open a browser"


def test_opening_on_a_page_that_is_not_the_web_costs_the_held_browser_nothing():
    """Ruling 4, and a rejected argument must cost nothing: refused before the
    browser being held is ended, as a typo in `browser=` is."""
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED))
    with pytest.raises(ValueError) as refused:
        workspaces.open_browser(Caller(NAMED), url="file:///etc/passwd")
    assert str(refused.value) == "only http(s) URLs can be opened here; file: cannot"
    assert actions.opened == 1 and actions.closed == []


def test_the_shared_library_is_the_one_thing_an_unnamed_caller_gets():
    """The other half of requiring a name, rather than an exception to it:
    `global` is read-only, so an unnamed caller can read the shared flows and can
    write nowhere at all."""
    assert caller_of().library == "global"


def test_a_named_caller_owns_its_own_library():
    assert caller_of({"workspace": "research"}).library == "research"


# ---- resolving, without any magic ------------------------------------------


def test_resolve_never_opens_a_browser():
    """open_session is the only place a browser is created.

    Opening on first use hid the one place a session's settings could be
    chosen, which is why it was removed.
    """
    actions = RecordingActions()
    with pytest.raises(ValueError, match="call open_session first"):
        manager(actions).resolve(NAMED_KEY)
    assert actions.opened == 0


def test_a_live_remembered_workspace_is_recalled(workspaces):
    workspaces.remember(NAMED_KEY, "abc")
    assert workspaces.resolve(NAMED_KEY) == "abc"
    assert workspaces.resolve(NAMED_KEY) == "abc"
    assert workspaces.actions.opened == 0


def test_clients_do_not_see_each_others_browsers():
    actions = RecordingActions()
    workspaces = manager(actions)
    actions.grid.alive.add("mine")
    workspaces.remember(NAMED_KEY, "mine")
    with pytest.raises(ValueError, match="call open_session first"):
        workspaces.resolve(OTHER_KEY)


# ---- refreshing a session the Grid has reaped ------------------------------


def test_a_reaped_workspace_is_reopened_where_it_left_off():
    """The Grid expires idle sessions, so a stored id can name a dead browser.

    Reopening at the last known URL is what makes that invisible to the caller.
    """
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(
        workspaces.store, NAMED, record=Session(session_id="dead"), history=visits("https://example.com/page")
    )
    assert workspaces.resolve(NAMED_KEY) == "generated-1"
    assert actions.opened_urls == ["https://example.com/page"]


def test_a_refresh_reopens_with_the_same_settings():
    """Otherwise a refresh silently swaps the browser's shape mid-task."""
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead", settings={"width": 1400, "height": 900},
    )
    workspaces.resolve(NAMED_KEY)
    assert actions.opened_settings == [{"width": 1400, "height": 900}]
    assert record_of(workspaces.store, NAMED).settings == {"width": 1400, "height": 900}


def test_a_refresh_reopens_on_the_same_browser():
    """The reason `browser` is stored as a setting rather than beside them.

    A Firefox session that the Grid reaped and that came back as Chrome would be
    exactly the silent change of shape the stored settings exist to prevent, and
    the caller would have no way to see it happen.
    """
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead", settings={"browser": "firefox"},
    )
    workspaces.resolve(NAMED_KEY)
    assert actions.opened_settings == [{"browser": "firefox"}]


def test_a_resize_is_remembered_so_a_refresh_replays_it():
    """`resize` is the only action that changes something the record *stores*.

    Left at the browser it would be undone the next time the Grid reaped that
    browser, which came back the size it was opened at — the silent shape change
    the stored settings exist to prevent, and the harder kind to notice because
    nothing errors.
    """
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "dead", "", {"browser": "firefox", "width": 800})
    workspaces.reshape(NAMED_KEY, {"width": 1024, "height": 768})

    record = record_of(workspaces.store, NAMED)
    assert record.window == "1024x768"
    assert record.settings["browser"] == "firefox", "a merge, not a swap"

    # "dead" was never added to the fake Grid, so this takes the refresh path.
    workspaces.resolve(NAMED_KEY)
    assert actions.opened_settings == [
        {"browser": "firefox", "width": 1024, "height": 768}
    ]


def test_the_refreshed_workspace_replaces_the_stored_one():
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead")
    workspaces.resolve(NAMED_KEY)
    assert record_of(workspaces.store, NAMED).session_id == "generated-1"
    assert actions.opened == 1, "a second resolve must not open another"
    assert workspaces.resolve(NAMED_KEY) == "generated-1"


def test_touch_records_the_page_for_a_later_refresh(workspaces):
    seated(workspaces.store, NAMED)
    workspaces.remember(NAMED_KEY, "abc")
    workspaces.touch(NAMED_KEY, "https://example.com/deep")
    assert shared_of(workspaces.store, NAMED).page("default") == "https://example.com/deep"


def test_touch_on_an_unknown_key_is_harmless():
    workspaces = manager()
    workspaces.touch(NAMED_KEY, "https://example.com")
    assert record_of(workspaces.store, NAMED) is None


# ---- ending a browser ------------------------------------------------------


def test_ending_a_browser_means_open_session_again(workspaces):
    """An agent is never told "your browser was taken". It is told it has none —
    the same branch as never having had one — so it calls open_session, which is
    the one path that opens one. resolve itself must never open anything."""
    workspaces.remember(NAMED_KEY, "abc")
    workspaces.end_browser(Caller(NAMED))
    opened_before = workspaces.actions.opened
    with pytest.raises(ValueError, match="call open_session first"):
        workspaces.resolve(NAMED_KEY)
    assert workspaces.actions.opened == opened_before, "resolve must never open one"


def test_ending_a_browser_never_removes_the_workspace():
    """Nothing removes one. A workspace expires on its TTL, and a named one comes
    straight back on the next call because the name is in the caller's URL.

    The record it leaves behind is also exactly what the next open_session
    inherits — the browser choice and the last page — so this is the same
    assertion as "ending keeps the context", made once."""
    workspaces = manager()
    seated(workspaces.store, NAMED)
    workspaces.remember(NAMED_KEY, "mine", "https://x/", {"browser": "firefox"})
    workspaces.end_browser(Caller(NAMED))
    record = record_of(workspaces.store, NAMED)
    assert record is not None
    assert not record.attached
    assert shared_of(workspaces.store, NAMED).page("default") == "https://x/"
    assert record.settings == {"browser": "firefox"}


def test_a_workspace_can_only_end_its_own_browser():
    """There is no id to pass any more, which is the point: the only browser a
    caller can name is the one its own workspace holds."""
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "mine")
    workspaces.remember(OTHER_KEY, "theirs")
    assert workspaces.end_browser(Caller(NAMED)) == "mine"
    assert actions.closed == ["mine"]
    assert record_of(workspaces.store, OTHER).session_id == "theirs"


def test_ending_a_browser_nobody_holds_is_harmless():
    actions = RecordingActions()
    workspaces = manager(actions)
    assert workspaces.end_browser(Caller(NAMED)) is None
    assert actions.closed == []


def test_the_backend_in_use_is_reported():
    assert manager().kind == "memory"
    assert manager(store=RedisStore(FakeRedis())).kind == "redis"


# ---- what the status resource says -----------------------------------------
#
# describe() is the Workspaces manager's, so it is tested here beside the rest of it.
# test_resources.py covers the other half of the question — which SHAPE a client
# gets this status in, a resource or a tool — and does not re-test the content.


def test_describe_reports_the_workspace_and_where_to_read_about_it(named_caller):
    status = manager().describe(clients_module.caller())
    assert status["workspace"] == NAMED
    assert "WORKSPACES.md" in status["guidance"]


def test_describe_never_names_the_grid_id(named_caller, workspaces):
    """The whole of E18 in one assertion: the browser id is how a browser is
    reached and is not part of what a caller is told."""
    workspaces.remember(NAMED_KEY, "abc", "https://example.com")
    assert "abc" not in repr(workspaces.describe(clients_module.caller()))


def test_describe_never_opens_a_browser(named_caller):
    """Reading a status resource must never create one."""
    actions = RecordingActions()
    status = manager(actions).describe(clients_module.caller())
    assert status["live"] is False
    assert status["workspace"] == NAMED
    assert actions.opened == 0


def test_describe_reports_a_held_workspace_and_whether_it_is_still_there(
    named_caller, workspaces
):
    """Whether the browser is still there is the question this resource is for."""
    seated(
        workspaces.store, NAMED, record=Session(session_id="abc"), history=visits("https://example.com")
    )
    status = workspaces.describe(clients_module.caller())
    assert status["url"] == "https://example.com"
    assert status["live"] is True
    assert status["named_by"] == "query"


def test_describe_flags_a_workspace_the_grid_has_reaped(named_caller):
    workspaces = manager()
    seated(workspaces.store, NAMED, session_id="dead")
    assert workspaces.describe(clients_module.caller())["live"] is False


@pytest.mark.parametrize(
    ("settings", "field", "expected"),
    [
        pytest.param(
            {"width": 1400},
            "settings",
            {"width": 1400},
            id="describe-reports-the-settings-a-workspace-was-opened-with",
        ),
        # Top level, not only inside settings: "which browser am I driving" is a
        # question this resource exists to answer, and a caller should not have to
        # know it happens to be stored as a setting.
        pytest.param(
            {"browser": "firefox"},
            "browser",
            "firefox",
            id="describe-reports-which-browser-is-being-driven",
        ),
        # A record with no browser really is the default one — there was nothing
        # else to be — so reporting chrome is more true than reporting None.
        pytest.param(
            {"width": 1400},
            "browser",
            "chrome",
            id="a-workspace-stored-before-browsers-were-selectable-reads-as-chrome",
        ),
    ],
)
def test_describe_reports_what_the_workspace_was_opened_with(
    named_caller, workspaces, settings, field, expected
):
    workspaces.remember(NAMED_KEY, "abc", "", settings)
    assert workspaces.describe(clients_module.caller())[field] == expected


def test_describe_reports_the_window_it_is_working_in(named_caller, workspaces):
    """Top level, for the same reason as `browser`.

    An agent deciding whether something is off-screen, or whether a layout has
    collapsed, needs the window size — and should not have to take a screenshot
    or know it is stored as a setting to find it. None when the workspace never
    named one: the window is then whatever the Grid node's default happens to
    be, and printing a number would claim we knew which.
    """
    workspaces.remember(NAMED_KEY, "abc", "", {"width": 1024, "height": 768})
    assert workspaces.describe(clients_module.caller())["window"] == "1024x768"

    workspaces.remember(NAMED_KEY, "abc", "", {"browser": "firefox"})
    assert workspaces.describe(clients_module.caller())["window"] is None


TABS = [
    {"tab": "t1", "url": "https://a.example.test/", "title": "A", "current": True},
    {"tab": "t2", "url": "https://b.example.test/", "title": "B", "current": False},
]


def test_the_context_lists_the_tabs_while_the_browser_is_live(named_caller, workspaces):
    workspaces.remember(NAMED_KEY, "abc", "", {})
    workspaces.actions.listing = TABS
    caller = clients_module.caller()
    assert workspaces.describe(caller)["tabs"] == TABS
    assert workspaces.describe_part(caller, "tabs") == {"workspace": named_caller, "tabs": TABS}


def test_with_no_live_browser_the_tabs_are_an_empty_list(named_caller, workspaces):
    workspaces.actions.listing = TABS
    caller = clients_module.caller()
    assert workspaces.describe(caller)["tabs"] == []
    workspaces.remember(NAMED_KEY, "abc", "", {})
    workspaces.actions.grid.alive.discard("abc")
    assert workspaces.describe(caller)["tabs"] == []


def test_a_failed_tabs_read_leaves_an_empty_list_and_never_fails_the_read(
    named_caller, workspaces
):
    workspaces.remember(NAMED_KEY, "abc", "", {"width": 1024, "height": 768})
    workspaces.actions.listing = RuntimeError("grid down")
    workspaces.actions.grid.reconnect = lambda sid: type(
        "D", (), {
            "get_window_size": lambda self: {"width": 800, "height": 600},
            "execute_script": lambda self, *a: False,
        },
    )()
    described = workspaces.describe(clients_module.caller())
    assert described["tabs"] == []
    assert described["window"] == "800x600"


def test_describe_reports_no_browser_when_there_is_no_workspace(named_caller):
    """Naming a browser for a workspace that does not exist would be a fiction."""
    assert manager().describe(clients_module.caller())["browser"] is None


# ---- the stores ------------------------------------------------------------


def test_redis_store_round_trips_a_record_and_expires_it():
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:", ttl=99)
    seated(store, "k", session_id="abc", history=visits("https://example.com"))
    record = record_of(store, "k")
    assert (record.session_id, shared_of(store, "k").page("default")) == (
        "abc", "https://example.com",
    )
    assert "p:k" in fake.data and "p:k/default" in fake.data, "the prefix must be applied"
    assert fake.expiries["p:k"] == 99, "entries must expire, not outlive the browser"
    assert fake.expiries["p:k/default"] == 99
    store.delete("k/default")
    assert record_of(store, "k") is None


def test_listing_redis_reads_every_record_in_one_round_trip():
    """Every open admin page asks for the list every two seconds; a GET per
    workspace made that one network round trip per workspace per poll."""
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    for key in ("a", "b", "c"):
        seated(store, key, session_id=key)
    fake.calls.clear()
    assert sorted(store.records()) == ["a", "b", "c"]
    assert fake.calls == ["mget"]


def test_a_corrupt_redis_entry_is_a_miss_not_a_crash():
    fake = FakeRedis()
    fake.data["p:k"] = b"not json"
    assert RedisStore(fake, prefix="p:").get("k") is None


def test_the_pointer_beside_a_workspace_does_not_empty_the_history():
    """The admin list went blank in production: the pointer store writes under
    the workspace prefix, `records()` read its `[x, y]` as a record, raised, and
    the page rendered the failure as an empty list. Built through the real
    pointer store, so a pointer namespace that moves is still covered."""
    from kubed.selenium_flow.core import pointer

    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    seated(store, "desktop", session_id="abc")
    pointer.matching(store).set("abc", 10.5, 20.0)

    assert list(store.records()) == ["desktop"]


def test_json_that_is_not_a_record_is_a_miss_not_a_crash():
    """A pointer's `[x, y]` parses as JSON and is not a record. `.get` on it
    raised AttributeError, which the parse guard did not catch - the other half
    of the blank admin list, and not reached by the namespace test (Copilot, #33)."""
    assert Workspace.from_json("[253.5, 226.0]") is None
    assert Workspace.from_json("42") is None


def test_the_memory_store_expires_like_redis_does():
    """Both backends must mean the same thing by SESSION_TTL."""
    now = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: now[0])
    seated(store, "k", session_id="abc")
    now[0] += 59
    assert record_of(store, "k").session_id == "abc"
    now[0] += 2
    assert record_of(store, "k") is None


def test_listing_collects_the_records_nobody_asks_for_again():
    """`get` only ever expires the one key it is handed, so a workspace named once
    and never revisited stayed in memory until the process restarted. Listing is
    the only pass over every entry, so it is where they are collected."""
    now = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: now[0])
    seated(store, "gone", session_id="a")
    seated(store, "stays", session_id="b")
    now[0] += 61
    seated(store, "stays", session_id="b")

    assert set(store.records()) == {"stays"}
    assert "gone" not in store._data, "the expired record was filtered, not freed"


# ---- update: a write applied to the record as it is at write time -----------


def _stores():
    return [MemoryStore(ttl=99), RedisStore(FakeRedis(), prefix="p:", ttl=99)]


# A session's key, for the store-level tests: its record is a `Session`.
K = "k/s"


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_update_applies_the_change_to_the_stored_record(store):
    store.set(K, Session(session_id="abc", called_at=3.0))
    got = store.update(K, lambda r: r.with_site_data({"cookies": []}))
    assert got == store.get(K)
    assert (got.session_id, got.called_at, got.site_data) == ("abc", 3.0, {"cookies": []})
    store.set("k", Workspace(sessions=["s"]).visited("https://a.test", session="s"))
    shared = store.update("k", lambda r: r.listing("t"))
    assert shared == store.get("k")
    assert (shared.sessions, shared.page("s")) == (["s", "t"], "https://a.test")


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_update_of_an_absent_workspace_writes_nothing(store):
    called = []
    assert store.update("k", lambda r: called.append(r) or r) is None
    assert called == [] and record_of(store, "k") is None


def test_an_update_that_changes_nothing_writes_nothing():
    now = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: now[0])
    seated(store, "k", session_id="abc")
    now[0] += 50
    assert store.update("k/default", lambda r: None).session_id == "abc"
    assert store._data["k/default"][0] == 1060, "no write, so no slide"

    fake = FakeRedis()
    redis_store = RedisStore(fake, prefix="p:")
    redis_store.set(K, Session(session_id="abc"))
    fake.expiries["p:" + K] = None
    assert redis_store.update(K, lambda r: None).session_id == "abc"
    assert fake.expiries["p:" + K] is None


def test_redis_update_slides_the_expiry_like_set_does():
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:", ttl=99)
    seated(store, "k", session_id="abc")
    fake.expiries["p:k/default"] = None
    store.update("k/default", lambda r: r.with_site_data({"a": 1}))
    assert fake.expiries["p:k/default"] == 99


def test_two_threads_updating_one_memory_workspace_lose_nothing():
    """Every site-data write goes through `update`; two at once — a save and
    a reopen's hint on another request — must both land."""
    import threading
    import time

    store = MemoryStore()
    seated(store, "k", settings={"a": 0, "b": 0})

    def bump(which):
        def fn(r):
            seen = r.settings[which]
            time.sleep(0.0005)  # the window a read-then-write loses a write in
            return r.reshaped({which: seen + 1})

        for _ in range(40):
            store.update("k/default", fn)

    threads = [threading.Thread(target=bump, args=(w,)) for w in ("a", "b", "a")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert record_of(store, "k").settings == {"a": 80, "b": 40}


def test_redis_update_retries_when_another_writer_lands_first():
    """Another replica binds a new browser between this read and this write:
    the change is re-applied to its record rather than reverting it."""
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    store.set(K, Session(session_id="old", called_at=1.0))

    def open_elsewhere():
        fake.interfere = None
        store.set(K, Session(session_id="new", called_at=2.0))

    fake.interfere = open_elsewhere
    got = store.update(K, lambda r: r.with_site_data({"a": 1}))
    assert (got.session_id, got.called_at, got.site_data) == ("new", 2.0, {"a": 1})
    assert store.get(K) == got


def test_two_first_writes_to_a_memory_key_cannot_both_land():
    """`upsert` on a key nobody has written: the second writer sees the first
    one's record, never None (Copilot, #50)."""
    import threading
    import time

    store = MemoryStore()
    seen = []

    def first_write(name):
        def fn(r):
            seen.append(r)
            time.sleep(0.01)  # the window a get-then-set loses a write in
            return Session(session_id=name)

        store.upsert(K, fn)

    threads = [threading.Thread(target=first_write, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r is None for r in seen] == [True, False], "the second saw the first"


def test_redis_upsert_on_an_absent_key_retries_when_another_first_write_lands():
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")

    def open_elsewhere():
        fake.interfere = None
        seated(store, "k", session_id="other")

    fake.interfere = open_elsewhere
    seen = []

    def fn(r):
        seen.append(r.session_id if r else None)
        return Session(session_id="mine")

    store.upsert("k/default", fn)
    assert seen == [None, "other"], "the second try saw the record that landed"
    assert record_of(store, "k").session_id == "mine"


# ---- change: a write that answers ---------------------------------------------


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_change_returns_what_it_stored_and_what_it_found(store):
    seated(store, "k", session_id="abc")
    got, note = store.change(
        "k/default", lambda r: (r.with_site_data({"a": 1}), r.session_id)
    )
    assert (got, note) == (record_of(store, "k"), "abc")
    assert got.site_data == {"a": 1}


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_a_change_that_stores_nothing_still_answers(store):
    seated(store, "k", session_id="abc")
    got, note = store.change("k/default", lambda r: (None, "kept"))
    assert (got.session_id, note) == ("abc", "kept")


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_a_change_to_an_absent_workspace_runs_nothing_and_answers_nothing(store):
    called = []
    assert store.change("k", lambda r: called.append(r) or (r, "x")) == (None, None)
    assert called == [] and record_of(store, "k") is None


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_a_creating_change_writes_the_first_record_and_answers(store):
    got, note = store.change(
        "k/default", lambda r: (Session(session_id="new"), r is None), create=True
    )
    assert (got, note) == (record_of(store, "k"), True)
    assert got.session_id == "new"


def _retried_once(store, stale, landed):
    """The store's first run of `fn` sees `stale`, then `landed` is written by
    another writer (None: the record expires) and `fn` runs again: Redis by a
    refused EXEC, memory by the same sequence played through `upsert` (the
    RetryingStore pattern)."""

    def land():
        store.set(K, landed) if landed else store.delete(K)

    if store.kind == "redis":
        def elsewhere():
            store.client.interfere = None
            land()

        store.client.interfere = elsewhere
        return
    real = store.upsert

    def once(key, fn):
        store.upsert = real
        fn(stale)
        land()
        return real(key, fn)

    store.upsert = once


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_a_retried_change_answers_with_its_last_run_only(store):
    """The run a retry threw away saw a record that was never written: its
    note must not come back."""
    stale = Session(session_id="old")
    store.set(K, stale)
    _retried_once(store, stale, Session(session_id="new"))
    runs = []

    def fn(r):
        runs.append(r.session_id)
        return r.with_site_data({"a": 1}), ("saw old" if r.session_id == "old" else None)

    got, note = store.change(K, fn)
    assert runs == ["old", "new"], "the change was retried"
    assert note is None
    assert got.session_id == "new" and got == store.get(K)


@pytest.mark.parametrize("store", _stores(), ids=lambda s: s.kind)
def test_a_change_into_a_record_that_expired_before_its_retry_answers_nothing(store):
    stale = Session(session_id="old")
    store.set(K, stale)
    _retried_once(store, stale, None)
    assert store.change(K, lambda r: (r, "saw old")) == (None, None)


def test_two_first_opens_on_a_new_name_leave_exactly_one_browser():
    """Both opens of a never-seen name read no record. The one that writes
    second must still see the first's browser and quit the loser."""
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    actions = RecordingActions()
    workspaces = manager(actions, store)

    def first_open_lands():
        fake.interfere = None
        opened = actions.open_session()
        seated(store, NAMED, session_id=opened["session_id"])

    fake.interfere = first_open_lands
    actions.grid.alive.add("late-browser")
    kept = workspaces.remember(NAMED_KEY, "late-browser")
    assert kept == record_of(store, NAMED).session_id == "generated-1", "the first bind wins"
    assert actions.closed == ["late-browser"], "the late browser is the one quit"


def test_a_browser_handed_to_a_caller_is_never_the_one_quit():
    """Two refreshes after a reap: the first binds its browser and hands it
    to its caller; the second must adopt it, not quit it under that caller
    (Copilot, #50)."""
    actions = InterleavedActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "reaped", "https://x/")
    inner = {}
    actions.during_first = lambda: inner.setdefault("id", workspaces.resolve(NAMED_KEY))
    outer = workspaces.resolve(NAMED_KEY)
    assert outer == inner["id"] == record_of(workspaces.store, NAMED).session_id
    assert inner["id"] not in actions.closed
    assert actions.grid.alive == {inner["id"]}


def test_a_losing_open_describes_the_browser_the_workspace_kept():
    """The loser's browser was quit: reporting it would describe a browser
    the caller does not have (Copilot, #50)."""
    actions = InterleavedActions()
    workspaces = manager(actions)
    actions.during_first = lambda: workspaces.open_browser(
        Caller(NAMED), url="https://won.test/", browser="firefox"
    )
    told = workspaces.open_browser(Caller(NAMED), url="https://lost.test/", browser="chrome")
    kept = record_of(workspaces.store, NAMED)
    assert actions.grid.alive == {kept.session_id}
    assert told["browser"] == "firefox"
    assert told["url"] == "https://won.test/"
    assert "session_id" not in told


def test_a_losing_clean_open_erases_nothing_from_the_winner():
    """Declining a restore erases the saved data only for the browser that
    binds; the winner was given that data and is still signed in (Copilot, #50)."""
    actions = InterleavedActions()
    workspaces = manager(actions)
    data = {
        "cookies": [{"name": "sid", "value": "1", "domain": "app.test"}],
        "origins": {}, "session": {}, "saved_at": 1000.0,
    }
    seated(workspaces.store, NAMED, record=Session(site_data=data), history=visits("https://app.test/"))
    actions.during_first = lambda: workspaces.open_browser(Caller(NAMED))
    told = workspaces.open_browser(Caller(NAMED), restore_site_data=False)
    assert "site_data" not in told, "the loser forgot nothing"
    assert record_of(workspaces.store, NAMED).site_data["cookies"] == data["cookies"]


def test_redis_update_gives_up_after_bounded_retries_and_says_so():
    from kubed.selenium_flow.workspace.store import StoreConflict

    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    seated(store, "k", session_id="abc")
    n = [0]

    def always():
        n[0] += 1
        fake.set("p:k/default", Session(session_id=f"s{n[0]}").to_json())

    fake.interfere = always
    with pytest.raises(StoreConflict, match="kept changing"):
        store.update("k/default", lambda r: r.with_site_data({"a": 1}))
    assert 1 < n[0] <= 20, "bounded, and retried at least once"


def test_touch_slides_the_expiry_of_a_workspace_in_use():
    now = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: now[0])
    workspaces = manager(store=store)
    workspaces.remember(NAMED_KEY, "abc")
    now[0] += 50
    workspaces.touch(NAMED_KEY, "https://example.com")
    now[0] += 50
    assert record_of(workspaces.store, NAMED) is not None, "an in-use workspace must not lapse"


# ---- configuration ---------------------------------------------------------
#
# Whether the config derives "redis" from a bare REDIS_* setting, and whether
# an unknown store name stops the boot, is now the config load's job (see
# test_config_load.py) — `WorkspaceSettings.store` is a `Literal`, so a bad name
# never reaches this module at all.


def test_an_unknown_backend_stops_the_boot():
    with pytest.raises(ValidationError):
        WorkspaceSettings(store="postgres")


def test_session_ttl_is_honoured():
    assert from_settings(WorkspaceSettings(ttl=42), RedisSettings())._ttl == 42


def test_no_redis_env_means_memory():
    """Memory is the answer only when nothing asked for Redis at all, never a
    step down from a Redis that failed."""
    store = from_settings(WorkspaceSettings(), RedisSettings())
    assert isinstance(store, MemoryStore)
    assert store.kind == "memory"


def test_an_unreachable_redis_stops_the_boot_with_the_reason(monkeypatch):
    """A server that refuses to start is restarted by Kubernetes until
    Redis answers; one that started on the wrong store is never corrected."""
    import sys
    import types

    module = types.ModuleType("redis")
    module.Redis = type(
        "Redis",
        (),
        {
            "__init__": lambda self, **kw: None,
            "ping": lambda self: (_ for _ in ()).throw(ConnectionError("refused")),
            "from_url": classmethod(lambda cls, url, **kw: cls()),
        },
    )
    monkeypatch.setitem(sys.modules, "redis", module)
    with pytest.raises(StoreUnavailable, match="nope:6379"):
        from_settings(WorkspaceSettings(store="redis"), RedisSettings(url="redis://nope:6379"))


def test_a_missing_redis_package_stops_the_boot(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fail_on_redis(name, *args, **kwargs):
        if name == "redis":
            raise ImportError("no redis")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_on_redis)
    with pytest.raises(StoreUnavailable, match=r"kubed-selenium-flow\[redis\]"):
        from_settings(WorkspaceSettings(store="redis"), RedisSettings(host="redis.data"))


def test_an_unreachable_redis_never_chains_the_raw_password(monkeypatch):
    """Copilot review, PR #41: ``StoreUnavailable``'s own message is scrubbed
    through ``faults.message``, but chaining the raw driver exception with
    ``from exc`` put its unscrubbed ``str()`` back into any traceback printed
    for the boot failure — including the password `where` is built to hide.
    Both the unreachable and missing-package raises must be ``from None``."""
    import sys
    import traceback
    import types

    url = "redis://:s3cret@nowhere:6379/2"

    module = types.ModuleType("redis")
    module.Redis = type(
        "Redis",
        (),
        {
            "__init__": lambda self, **kw: None,
            "ping": lambda self: (_ for _ in ()).throw(
                ConnectionError(f"could not connect to {url}")
            ),
            "from_url": classmethod(lambda cls, url, **kw: cls()),
        },
    )
    monkeypatch.setitem(sys.modules, "redis", module)

    with pytest.raises(StoreUnavailable) as excinfo:
        from_settings(WorkspaceSettings(store="redis"), RedisSettings(url=url, db=2))

    err = excinfo.value
    assert err.__cause__ is None
    assert err.__suppress_context__ is True
    assert "s3cret" not in "".join(traceback.format_exception(err))


def test_the_reason_never_quotes_the_redis_password(monkeypatch):
    """The refusal message is read by whoever restarts the pod, and logged —
    it must never carry the credential."""
    import sys
    import types

    module = types.ModuleType("redis")
    module.Redis = type(
        "Redis",
        (),
        {
            "__init__": lambda self, **kw: None,
            "ping": lambda self: (_ for _ in ()).throw(ConnectionError("refused")),
            "from_url": classmethod(lambda cls, url, **kw: cls()),
        },
    )
    monkeypatch.setitem(sys.modules, "redis", module)
    with pytest.raises(StoreUnavailable) as excinfo:
        from_settings(
            WorkspaceSettings(store="redis"),
            RedisSettings(url="redis://:s3cret@nowhere:6379/2"),
        )
    assert "s3cret" not in str(excinfo.value)


def test_the_default_prefix_is_namespaced():
    """Redis is shared with other apps in this cluster; do not collide.

    Asserted against what production actually uses — `RedisSettings().prefix`,
    the config default — rather than `store.DEFAULT_PREFIX`, which nothing
    builds a store from any more (`from_settings` reads `conn.prefix`)."""
    assert RedisSettings().prefix.startswith("selenium-flow:")


# ---- the shared Redis instance and its database index ----------------------


class CapturingRedisModule:
    """Records how the client was constructed, so the db index can be asserted."""

    def __init__(self):
        self.kwargs = {}
        module = self

        class Redis:
            def __init__(self, **kw):
                module.kwargs = kw

            @classmethod
            def from_url(cls, url, **kw):
                module.kwargs = {"url": url, **kw}
                return cls(**kw)

            def ping(self):
                return True

        self.Redis = Redis


@pytest.fixture
def capturing_redis(monkeypatch):
    import sys

    module = CapturingRedisModule()
    monkeypatch.setitem(sys.modules, "redis", module)
    return module


@pytest.mark.parametrize(
    ("redis", "db"),
    [
        # The database index must win over a URL that names no index.
        pytest.param(2, 2, id="the-url-form-still-pins-the-database-index"),
        pytest.param(11, 11, id="an-explicit-index-is-honoured"),
    ],
)
def test_the_redis_database_index_is_honoured(capturing_redis, redis, db):
    from_settings(
        WorkspaceSettings(store="redis"), RedisSettings(url="redis://redis.data:6379", db=redis)
    )
    assert capturing_redis.kwargs["db"] == db


def test_the_host_form_pins_it_too(capturing_redis):
    from_settings(WorkspaceSettings(store="redis"), RedisSettings(host="redis.data"))
    assert capturing_redis.kwargs["db"] == DEFAULT_DB


def test_the_default_index_makes_no_assumption_about_the_deployment():
    """0 is Redis's own default; the prefix is what makes sharing safe."""
    assert DEFAULT_DB == 0


# ---- liveness must not confuse "blocked" with "gone" ------------------------


class FakeResponse:
    def __init__(self, status, error=None):
        self.status_code = status
        self._error = error

    def json(self):
        if self._error is None:
            raise ValueError("no body")
        return {"value": {"error": self._error}}


@pytest.mark.parametrize(
    "response,alive,why",
    [
        (FakeResponse(200), True, "a healthy session"),
        (
            FakeResponse(500, "unexpected alert open"),
            True,
            "blocked by a dialog, but very much alive",
        ),
        (FakeResponse(404, "invalid session id"), False, "genuinely reaped"),
        (FakeResponse(500, "unknown error"), True, "some other failure"),
    ],
)
@pytest.mark.parametrize("method", ["is_alive", "ping"])
def test_only_an_invalid_session_id_counts_as_gone(monkeypatch, response, alive, why, method):
    """A wrong "dead" strands a browser; a wrong "alive" just errors next call.

    This shipped broken: an open dialog made the URL probe fail, resolve()
    decided the session was reaped, reopened, and abandoned the real browser
    with its dialog still up — leaking a Grid slot on every confirm().
    """
    from kubed.selenium_flow.core import browser as browser_module

    monkeypatch.setattr(
        browser_module.requests.Session, "get", lambda *a, **k: response
    )
    grid = browser_module.Grid("http://grid.invalid:4444")
    assert getattr(grid, method)("abc") is alive, why


def test_a_ping_is_sent_once_and_briefly(monkeypatch):  # ruling 21
    from kubed.selenium_flow.core import browser as browser_module
    sent = []
    monkeypatch.setattr(browser_module.requests.Session, "get",
                        lambda self, url, **kw: sent.append((url, kw.get("timeout"))) or FakeResponse(200))
    assert browser_module.Grid("http://grid.invalid:4444").ping("abc") is True
    assert sent == [("http://grid.invalid:4444/session/abc/url", browser_module.SHOWN_TIMEOUT)]


def test_a_ping_the_grid_never_answered_is_raised_not_read_as_alive(monkeypatch):
    """`is_alive` reads every RequestException as alive; the monitor's log needs
    `ping` to let it through."""
    from kubed.selenium_flow.core import browser as browser_module

    def boom(*a, **k):
        raise browser_module.requests.RequestException("down")

    monkeypatch.setattr(browser_module.requests.Session, "get", boom)
    grid = browser_module.Grid("http://grid.invalid:4444")
    assert grid.is_alive("abc") is True
    with pytest.raises(browser_module.requests.RequestException):
        grid.ping("abc")


def test_a_ping_on_a_dropped_pooled_connection_is_sent_again_once(monkeypatch):
    from urllib3.exceptions import ProtocolError

    from kubed.selenium_flow.core import browser as browser_module

    requests_ = browser_module.requests
    calls = []

    def get(self, url, **kw):
        calls.append(kw.get("timeout"))
        if len(calls) == 1:
            raise requests_.ConnectionError(ProtocolError("Connection aborted."))
        return FakeResponse(200)

    monkeypatch.setattr(requests_.Session, "get", get)
    grid = browser_module.Grid("http://grid.invalid:4444")
    assert grid.ping("abc") is True
    assert calls == [browser_module.SHOWN_TIMEOUT] * 2


def test_a_ping_on_a_refused_connection_is_sent_once_and_raises(monkeypatch):
    from kubed.selenium_flow.core import browser as browser_module

    requests_ = browser_module.requests
    calls = []

    def get(self, url, **kw):
        calls.append(url)
        raise requests_.ConnectionError("refused")

    monkeypatch.setattr(requests_.Session, "get", get)
    with pytest.raises(requests_.ConnectionError):
        browser_module.Grid("http://grid.invalid:4444").ping("abc")
    assert len(calls) == 1


def test_an_unreachable_grid_does_not_strand_the_workspace(monkeypatch):
    from kubed.selenium_flow.core import browser as browser_module

    def boom(*a, **k):
        raise browser_module.requests.RequestException("down")

    monkeypatch.setattr(browser_module.requests.Session, "get", boom)
    grid = browser_module.Grid("http://grid.invalid:4444")
    assert grid.is_alive("abc") is True


# ---- a workspace outlives its session ---------------------------------------


def test_context_is_what_a_reopen_should_inherit(monkeypatch):
    workspaces = manager()
    seated(workspaces.store, NAMED,
        record=Session(
            session_id="", settings={"browser": "firefox"}, set_by={"browser": "caller"}
        ), history=visits("https://x/"),
    )
    monkeypatch.setattr(
        clients_module, "request_values", lambda: http({"workspace": "desktop"})
    )
    assert workspaces.context(NAMED_KEY) == {
        "settings": {"browser": "firefox"},
        "set_by": {"browser": "caller"},
        "url": "https://x/",
    }


def test_context_is_empty_when_there_is_nothing_to_inherit(monkeypatch):
    monkeypatch.setattr(
        clients_module, "request_values", lambda: http({"workspace": "desktop"})
    )
    assert manager().context(NAMED_KEY) == {}


# ---- one workspace holds one session ----------------------------------------


def test_opening_a_replacement_ends_the_browser_it_replaces():
    """Switching browser used to abandon the old one on the Grid.

    A workspace holds at most one session, so opening a second without
    ending the first leaves it running, referenced by nothing, holding one of a
    handful of Grid slots until the idle timeout. Found by switching Chrome to
    Firefox and watching sessionCount go to 2.
    """
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "old-browser", "https://x/", {"browser": "chrome"})
    ended = workspaces.end_browser(Caller(NAMED))
    assert ended == "old-browser"
    assert actions.closed == ["old-browser"]


def test_ending_a_workspace_with_no_browser_ends_nothing():
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, record=Session(session_id=""), history=visits("https://x/"))
    assert workspaces.end_browser(Caller(NAMED)) is None
    assert actions.closed == []


def test_ending_detaches_even_when_the_browser_will_not_quit():
    """It is already gone or the Grid is unreachable; either way the record
    must stop naming it, or the next call tries to use it."""

    class Refuses(RecordingActions):
        def end_browser(self, session_id):
            raise RuntimeError("gone")

    workspaces = manager(Refuses())
    workspaces.remember(NAMED_KEY, "old-browser", "https://x/")
    workspaces.end_browser(Caller(NAMED))
    assert not record_of(workspaces.store, NAMED).attached


# ---- opening from a known start ---------------------------------------------


async def test_open_session_comes_back_to_the_page_it_was_on(server, monkeypatch):
    """The default, and the reason a reaped browser is invisible."""
    from fastmcp import Client

    from .conftest import NAMED

    seen = {}

    def fake_open(**kwargs):
        seen.update(kwargs)
        return {"session_id": "abc", "url": kwargs.get("url") or "about:blank"}

    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(server.actions, "open_session", fake_open)
    seated(
        server.workspaces.store, NAMED, record=Session(session_id=""), history=visits("https://app.test/orders")
    )
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {})
    assert seen["url"] == "https://app.test/orders"


async def test_fresh_drops_the_remembered_page_and_keeps_the_browser(
    server, monkeypatch
):
    """For running something from a known start — a login flow you want to
    exercise signed out. Only the page is dropped: coming back as Chrome when
    the session was on Firefox is a silent change of shape, not a fresh start."""
    from fastmcp import Client

    from .conftest import NAMED

    seen = {}

    def fake_open(**kwargs):
        seen.update(kwargs)
        return {"session_id": "abc", "url": "about:blank"}

    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(server.actions, "open_session", fake_open)
    seated(server.workspaces.store, NAMED,
        record=Session(
            session_id="",
            settings={"browser": "firefox", "width": 1400, "height": 900},
            set_by={"browser": "caller", "width": "caller", "height": "caller"},
        ), history=visits("https://app.test/orders"),
    )
    async with Client(server.mcp.server) as client:
        await client.call_tool("open_session", {"fresh": True})

    assert seen["url"] is None, "the remembered page is dropped"
    assert seen["browser"] == "firefox", "and the browser it was using is not"
    assert seen["width"] == 1400


async def test_a_url_given_alongside_fresh_still_wins(server, monkeypatch):
    """`fresh` says "not where I was", not "nowhere". A caller that named a
    start has named one."""
    from fastmcp import Client

    from .conftest import NAMED

    seen = {}
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(
        server.actions,
        "open_session",
        lambda **kwargs: (
            seen.update(kwargs) or {"session_id": "abc", "url": "about:blank"}
        ),
    )
    seated(
        server.workspaces.store, NAMED, record=Session(session_id=""), history=visits("https://app.test/orders")
    )
    async with Client(server.mcp.server) as client:
        await client.call_tool(
            "open_session", {"fresh": True, "url": "https://app.test/login"}
        )
    assert seen["url"] == "https://app.test/login"


# ---- two opens at once ------------------------------------------------------


class InterleavedActions(RecordingActions):
    """The second open of one name starts and finishes inside the first."""

    def __init__(self):
        super().__init__()
        self.during_first = None

    def open_session(self, url=None, **kwargs):
        opened = super().open_session(url=url, **kwargs)
        during, self.during_first = self.during_first, None
        if during:
            during()
        return opened


def test_two_opens_at_once_leave_exactly_one_browser():
    """Both ended nothing and both opened: the one whose record lost used to
    sit on the Grid referenced by nothing until the idle reap."""
    actions = InterleavedActions()
    workspaces = manager(actions)
    actions.during_first = lambda: workspaces.open_browser(Caller(NAMED))
    workspaces.open_browser(Caller(NAMED))
    assert actions.opened == 2
    kept = record_of(workspaces.store, NAMED).session_id
    assert actions.grid.alive == {kept}
    assert actions.closed == [({"generated-1", "generated-2"} - {kept}).pop()]


def test_two_reopens_after_a_reap_leave_exactly_one_browser():
    actions = InterleavedActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "reaped", "https://x/")
    actions.during_first = lambda: workspaces.resolve(NAMED_KEY)
    workspaces.resolve(NAMED_KEY)
    kept = record_of(workspaces.store, NAMED).session_id
    assert actions.grid.alive == {kept}
    assert len(actions.closed) == 1 and actions.closed[0] != kept


def test_a_failed_quit_never_logs_the_grids_credentials(caplog):
    """requests' HTTPError quotes the whole request URL, userinfo included;
    the cleanup log names the failure by its type, so neither the credentials
    (Copilot, #50) nor the Grid id in that URL reach it."""
    import logging

    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.remember(NAMED_KEY, "abc")
    actions.grid.alive.add("abc")

    def refuse(session_id):
        raise RuntimeError(
            "500 Server Error for url: http://admin:hunter2@grid:4444/session/abc"
        )

    actions.end_browser = refuse
    with caplog.at_level(logging.INFO):
        workspaces.end_browser(Caller(NAMED))
    assert "could not end the browser" in caplog.text
    assert "hunter2" not in caplog.text and "abc" not in caplog.text   # nor its Grid id


# ---- how a request names itself, edge by edge (N8-N12) ----------------------


def named_in(request) -> str:
    """The workspace a Starlette request names, as a route reads it."""
    return Caller.from_request(*values_of(request)).name


def library_in(request) -> str:
    """The flow library a Starlette request is about, as a route reads it."""
    return Caller.from_request(*values_of(request)).library


def request_with(query: str = "", headers: dict | None = None):
    """A real Starlette request, because the HTTP routes resolve a name from one
    and the rule must read the same off it as off the ambient request."""
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/browser",
            "query_string": query.encode(),
            "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()],
        }
    )


@pytest.mark.parametrize(
    "query",
    ["workspace=%20desk%20", "workspace=desk", "workspace=%09desk%0A"],
    ids=["spaces", "plain", "tab and newline"],
)
def test_surrounding_whitespace_is_not_part_of_a_name(query):
    assert named_in(request_with(query)) == "desk"


def test_a_blank_name_is_no_name_at_all():
    """Blank after stripping counts as absent: there is nothing to refuse for
    being malformed, so the caller is told to name itself."""
    with pytest.raises(ValueError, match="name your workspace"):
        named_in(request_with("workspace=%20%20"))
    assert library_in(request_with("workspace=%20%20")) == "global"


def test_a_blank_header_does_not_make_two_names_of_a_query():
    request = request_with("workspace=desk", {"Sf-Workspace": "   "})
    assert named_in(request) == "desk"


def test_the_header_name_is_matched_whatever_its_case():
    for header in ("Sf-Workspace", "sf-workspace", "SF-WORKSPACE"):
        assert named_in(request_with(headers={header: "desk"})) == "desk"


def test_a_name_keeps_its_case_so_two_cases_are_two_workspaces():
    assert named_in(request_with("workspace=Desk")) == "Desk"
    assert named_in(request_with("workspace=desk")) == "desk"


def test_a_header_and_a_query_are_two_names_even_over_http_requests():
    request = request_with("workspace=a", {"sf-workspace": "b"})
    with pytest.raises(ValueError, match="name your workspace once"):
        named_in(request)
    with pytest.raises(ValueError, match="name your workspace once"):
        library_in(request)


def test_library_from_a_request_is_the_callers_or_the_shared_one():
    assert library_in(request_with("workspace=desk")) == "desk"
    assert library_in(request_with()) == "global"


def test_a_query_that_names_two_workspaces_is_refused():
    try:
        named = named_in(request_with("workspace=a&workspace=b"))
    except ValueError as exc:
        assert str(exc) == "the request names two workspaces: a, b"
        return
    raise AssertionError(f"resolved to {named!r} without a word")


def test_a_repeated_header_names_two_workspaces_too():
    request = request_with(headers={"sf-workspace": "a"})
    request.scope["headers"].append((b"sf-workspace", b"b"))
    with pytest.raises(ValueError) as raised:
        named_in(request)
    assert str(raised.value) == "the request names two workspaces: a, b"


def test_a_name_repeated_with_the_same_value_is_one_name():
    assert named_in(request_with("workspace=a&workspace=a")) == "a"


def test_a_repeated_name_is_refused_on_the_library_path_too():
    """A flow read that names two workspaces has two ideas about whose library
    it is, the same as a browser call."""
    with pytest.raises(ValueError, match="names two workspaces"):
        library_in(request_with("workspace=a&workspace=b"))


def test_a_header_beside_a_repeated_query_is_still_naming_it_twice():
    """No precedence: the header does not settle which of the two queries
    counts, it is one more name, and the refusal is the existing one."""
    request = request_with("workspace=a&workspace=b", {"sf-workspace": "c"})
    with pytest.raises(ValueError, match="name your workspace once"):
        named_in(request)


def test_a_repeated_name_is_a_400_over_http(server):
    from starlette.testclient import TestClient

    from .conftest import TOKEN

    client = TestClient(
        server.mcp.server.http_app(), headers={"Authorization": f"Bearer {TOKEN}"}
    )
    response = client.get("/browser?workspace=a&workspace=b")
    assert response.status_code == 400
    assert response.json() == {"error": "the request names two workspaces: a, b"}


@pytest.mark.parametrize(
    "path, headers, error",
    [
        ("/browser", {"X-Workspace": "desk", "X-Browser": "chrome"}, "`X-Browser` is now `Sf-Browser`: rename the header"),
        ("/browser", {"Sf-Workspace": "desk", "X-Browser": "chrome"}, "`X-Browser` is now `Sf-Browser`: rename the header"),
    ],
)
def test_an_old_name_is_a_400_over_http(server, path, headers, error):
    from starlette.testclient import TestClient

    from .conftest import TOKEN

    client = TestClient(
        server.mcp.server.http_app(),
        headers={"Authorization": f"Bearer {TOKEN}", **headers},
    )
    response = client.get(path)
    assert response.status_code == 400
    assert response.json() == {"error": error}


@pytest.mark.parametrize("header", ["SF-WORKSPACE", "X-Workspace", "X-WORKSPACE"])
def test_a_new_header_in_any_case_names_the_workspace_over_http(open_server, monkeypatch, header):
    from starlette.testclient import TestClient

    monkeypatch.setattr(open_server.workspaces, "resolved", lambda name: ("browser-1", "chrome"))
    response = TestClient(open_server.mcp.server.http_app()).get(
        "/browser", headers={header: "desk"}
    )
    assert response.status_code == 200
    assert response.json()["workspace"] == "desk"


def test_a_client_setting_repeated_is_the_later_one():
    """Only a workspace name became a refusal; a client default reads as it
    always has."""
    caller = Caller.from_request({"width": ["800", "1400"]}, {})
    assert caller.defaults == {"width": 1400}


def test_a_caller_carries_its_clients_defaults():
    caller = caller_of({"workspace": "a", "width": "1400"}, {"sf-browser": "firefox"})
    assert caller.defaults == {"width": 1400, "browser": "firefox"}
    assert Caller.stdio().defaults == {}


def test_off_http_resolve_applies_no_client_defaults():
    from kubed.selenium_flow.workspace import settings as settings_module

    assert settings_module.resolve({}, defaults={}, client=None) == {}
    assert settings_module.resolve(
        {}, defaults={"browser": "chrome"}, client={"browser": "firefox"}
    ) == {"browser": "firefox"}


def test_an_open_uses_the_defaults_its_caller_brought():
    actions = RecordingActions()
    manager(actions).open_browser(
        Caller.from_request({"workspace": ["a"]}, {"sf-window-width": ["1400"]})
    )
    assert actions.opened_settings == [{"width": 1400}]


def test_off_the_request_object_only_the_carried_name_names_a_caller(monkeypatch):
    """N12, as live control ruling 31 left it: off the request object, the
    headers are a background task's snapshot, and the name its submission
    carried (`clients.CARRIED`) is the only one read - never an Sf-Workspace
    or X-Workspace the snapshot kept, and never the stdio constant."""
    import kubed.mcp.request as dependencies

    def no_request():
        raise RuntimeError("no active HTTP request")

    def snapshot(headers):
        # As FastMCP filters: without include_all, `host` (among others) goes.
        def get(include_all=False):
            return {
                k: v for k, v in headers.items()
                if include_all or k.lower() != "host"
            }

        return get

    monkeypatch.setattr(dependencies, "get_http_request", no_request)
    monkeypatch.setattr(
        dependencies,
        "get_http_headers",
        snapshot({"host": "test", "Sf-Workspace": "other", clients_module.CARRIED: "desk"}),
    )
    assert clients_module.request_values() == (
        {}, {"host": ["test"], "sf-workspace": ["desk"]}
    )
    caller = clients_module.caller()
    assert (caller.name, caller.named_by) == ("desk", "header")

    monkeypatch.setattr(
        dependencies, "get_http_headers", snapshot({"host": "test", "Sf-Workspace": "desk"})
    )
    with pytest.raises(ValueError, match="name your workspace"):
        _ = clients_module.caller().name

    # An X-Workspace the snapshot kept names nothing either (ruling 9).
    monkeypatch.setattr(
        dependencies, "get_http_headers", snapshot({"host": "test", "X-Workspace": "desk"})
    )
    assert clients_module.request_values() == ({}, {"host": ["test"]})
    with pytest.raises(ValueError, match="name your workspace"):
        _ = clients_module.caller().name

    monkeypatch.setattr(
        dependencies,
        "get_http_headers",
        snapshot({"host": "test", "X-Workspace": "other", clients_module.CARRIED: "desk"}),
    )
    assert clients_module.request_values() == ({}, {"host": ["test"], "sf-workspace": ["desk"]})

    # A submission whose only headers are the ones FastMCP filters by default
    # still came over HTTP: unnamed, never stdio.
    monkeypatch.setattr(dependencies, "get_http_headers", snapshot({"host": "test"}))
    assert clients_module.request_values() == ({}, {"host": ["test"]})
    with pytest.raises(ValueError, match="name your workspace"):
        _ = clients_module.caller().name

    monkeypatch.setattr(dependencies, "get_http_headers", snapshot({}))
    assert clients_module.request_values() is None, "no headers is not HTTP at all"


# ---- how each surface says who named the workspace (M36) ----------------------


def test_describe_says_header_when_the_header_named_it():
    caller = caller_of(headers={"sf-workspace": "desk"})
    assert manager().describe(caller)["named_by"] == "header"


def test_describe_says_request_when_a_route_names_it(server):
    """The HTTP routes read the name off their own request and hand it in, so
    this surface reports `request` where MCP reports `query` or `header` — a
    divergence between the two that Task 7 settles."""
    from starlette.testclient import TestClient

    from .conftest import TOKEN

    client = TestClient(
        server.mcp.server.http_app(), headers={"Authorization": f"Bearer {TOKEN}"}
    )
    status = client.get("/browser", params={"workspace": "desk"}).json()
    assert status["workspace"] == "desk"
    assert status["named_by"] == "request"


# ---- the browser a workspace holds, without opening one (M31) -----------------


def test_browser_is_the_grid_id_only_while_it_is_attached_and_alive():
    actions = RecordingActions()
    workspaces = manager(actions)
    assert workspaces.browser(NAMED_KEY) == "", "no record"

    seated(workspaces.store, NAMED, session_id="")
    assert workspaces.browser(NAMED_KEY) == "", "a record with nothing attached"

    seated(workspaces.store, NAMED, session_id="abc")
    assert workspaces.browser(NAMED_KEY) == "", "attached, but the Grid has reaped it"

    actions.grid.alive.add("abc")
    assert workspaces.browser(NAMED_KEY) == "abc"
    assert actions.opened == 0, "asking never opens a browser"
    assert workspaces.browser(OTHER_KEY) == "", "another name is another workspace"


# ---- a record that cannot be read is a miss (S5) ----------------------------


@pytest.mark.parametrize("opened_at", ["yesterday", [1], {"a": 1}])
def test_a_record_with_a_non_numeric_opened_at_reads_as_absent(opened_at):
    import json

    raw = json.dumps({"session_id": "abc", "opened_at": opened_at})
    assert Workspace.from_json(raw) is None


def test_a_stored_record_with_a_non_numeric_opened_at_is_no_workspace():
    fake = FakeRedis()
    store = RedisStore(fake, prefix="p:")
    fake.set("p:desk", '{"session_id": "abc", "opened_at": "yesterday"}')
    assert record_of(store, "desk") is None
    assert store.records() == {}


# ---- two calls on one session at once (G2) ----------------------------------


def test_two_concurrent_calls_on_one_workspace_run_one_after_the_other():
    """One browser-driving call at a time per session (Ruling 2): two navigates
    released together do not interleave on the browser — the second's begins
    only once the first's has ended. What stayed true from before the lock:
    both complete, and the record is whole."""
    import threading
    import time
    from types import SimpleNamespace

    from kubed.selenium_flow.core.actions import Actions

    from .fakes import ScriptedDriver

    order = []

    class Slow(ScriptedDriver):
        def get(self, url):
            order.append(("in", url))
            time.sleep(0.2)  # long enough for the other to land inside, unlocked
            order.append(("out", url))
            super().get(url)

    driver = Slow()
    actions = Actions(
        SimpleNamespace(reconnect=lambda session_id: driver, is_alive=lambda _: True)
    )
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="abc")
    together = threading.Barrier(2, timeout=5)
    results, errors = [], []

    def call(url):
        try:
            together.wait()
            results.append(
                workspaces.act(Caller(NAMED), lambda s: actions.navigate(s, url))
            )
        except Exception as exc:  # noqa: BLE001 - reported below, in the main thread
            errors.append(exc)

    threads = [
        threading.Thread(target=call, args=(url,))
        for url in ("https://a.test/", "https://b.test/")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    assert sorted(r["url"] for r in results) == ["https://a.test/", "https://b.test/"]
    first, second = order[0][1], order[2][1]
    assert order == [("in", first), ("out", first), ("in", second), ("out", second)]
    record = record_of(workspaces.store, NAMED)
    assert record.session_id == "abc", "the browser the record holds is unchanged"
    assert shared_of(workspaces.store, NAMED).page("default") in {
        "https://a.test/", "https://b.test/",
    }


def test_describe_has_no_principal_on_an_open_server():
    caller = Caller.from_request({}, {"sf-workspace": ["desk"]})
    assert manager().describe(caller)["principal"] is None


# ---- the new names name the workspace ---------------------------------------

def test_the_new_names_name_the_workspace():
    assert caller_of({"workspace": "desk"}).name == "desk"
    assert caller_of(headers={"sf-workspace": "desk"}).name == "desk"


# ---- who opened the browser (spec 2026-10-09-admin-oidc, ruling 11) ---------


DRK = {"kind": "oidc", "username": "drk"}


def test_open_session_records_who_opened_the_browser():
    workspaces = manager()
    drk = Principal("oidc", subject="6b0f", username="drk")
    workspaces.open_browser(Caller(NAMED, "header", principal=drk))
    assert record_of(workspaces.store, NAMED, "drk").opened_by == DRK


def test_an_open_server_records_nobody():
    workspaces = manager()
    workspaces.open_browser(Caller(NAMED, "header"))
    assert record_of(workspaces.store, NAMED).opened_by is None


def test_a_reopen_after_a_reap_keeps_who_opened_it():
    workspaces = manager(RecordingActions())
    seated(workspaces.store, NAMED, session_id="dead", opened_by=DRK)
    workspaces.resolve(NAMED_KEY)
    assert record_of(workspaces.store, NAMED).opened_by == DRK


@pytest.mark.parametrize(
    ("stored", "read"),
    [
        (DRK, DRK),
        ({"kind": "admin"}, {"kind": "admin", "username": None}),
        ({"kind": "root", "username": "x"}, None),
        ("drk", None),
    ],
)
def test_opened_by_is_read_back_or_dropped(stored, read):
    raw = json.dumps({"session_id": "s", "opened_by": stored})
    assert Session.from_json(raw).opened_by == read


# ---- the logs name the workspace, never the browser (spotless 5) ----------------


def test_opening_ending_and_reaping_log_no_grid_id(named_caller, caplog):
    """The open, the end, a reap's reopen and a lost race are each logged, and
    every line names the workspace; none names the Grid's id for the browser,
    which is how anyone with the logs could reach it."""
    import logging

    from kubed.selenium_flow.workspace.workspaces import Caller

    caplog.set_level(logging.DEBUG)
    actions = RecordingActions()
    workspaces = manager(actions)
    caller = Caller.from_request({"workspace": [NAMED]}, {})
    workspaces.open_browser(caller)
    workspaces.resolve(NAMED_KEY)                                  # recalled
    actions.grid.alive.clear()                                 # the Grid reaped it
    workspaces.resolve(NAMED_KEY)                                  # reopened
    workspaces.end_browser(caller)
    workspaces.open_browser(caller)

    def refuses(session_id):
        raise ConnectionError(f"http://grid:4444/session/{session_id} is gone")

    actions.end_browser = refuses
    workspaces.end_browser(caller)                             # could not end it
    workspaces.remember(NAMED_KEY, "generated-9", "", {})          # another open binds first
    workspaces.remember(NAMED_KEY, "generated-10", "", {}, replacing="")   # and loses
    said = [record.getMessage() for record in caplog.records]
    for path in ("recalled", "gone from the grid", "ended the browser",
                 "could not end the browser", "raced", "could not end the losing"):
        assert any(path in line and NAMED in line for line in said), (path, said)
    assert not [line for line in said if "generated-" in line], said


# ---- version, capabilities, and what each session sent (spec 2026-10-26) ----


def opened_workspace():
    """A manager whose workspace NAMED holds a browser."""
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED))
    return workspaces, actions


@pytest.mark.parametrize(
    "capabilities,said",
    [
        ({"browserName": "x"}, "browserName cannot be sent in capabilities"),
        ({"goog:chromeOptions": {"args": "--x"}}, "goog:chromeOptions.args"),
    ],
)
def test_a_refused_capability_costs_the_held_browser_nothing(capabilities, said):
    """Review Focus 4: refused before `end_browser`, like a bad `browser=`."""
    workspaces, actions = opened_workspace()
    with pytest.raises(ValueError, match=said):
        workspaces.open_browser(Caller(NAMED), capabilities=capabilities)
    assert actions.closed == []
    assert record_of(workspaces.store, NAMED).session_id == "generated-1"


def test_version_and_capabilities_are_remembered_and_carried():
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), version="152", capabilities={"kubed:pool": "a"})
    workspaces.open_browser(Caller(NAMED), fresh=True)
    carried = actions.opened_settings[-1]
    assert carried["version"] == "152"
    assert carried["capabilities"] == {"kubed:pool": "a"}


def test_headless_is_remembered_and_carried():  # ruling 2
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), headless=True)
    workspaces.open_browser(Caller(NAMED), fresh=True)
    assert actions.opened_settings[-1]["headless"] is True
    assert record_of(workspaces.store, NAMED).set_by["headless"] == "caller"


def test_an_explicit_false_beats_a_remembered_true_and_is_remembered():
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), headless=True)
    workspaces.open_browser(Caller(NAMED), headless="false")
    workspaces.open_browser(Caller(NAMED), fresh=True)
    assert actions.opened_settings[-1]["headless"] is False


def test_a_reap_replays_headless():
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead",
        settings={"browser": "chrome", "headless": True},
        set_by={"browser": "caller", "headless": "caller"},
    )
    workspaces.resolve(NAMED_KEY)
    assert actions.opened_settings[-1]["headless"] is True


def test_headless_is_read_from_no_parameter_and_no_header():
    actions = RecordingActions()
    workspaces = manager(actions)
    caller = Caller.from_request(
        {"workspace": [NAMED], "headless": ["true"]}, {"x-headless": ["true"]}
    )
    workspaces.open_browser(caller)
    assert "headless" not in actions.opened_settings[-1]


RAW_HEADLESS = {"moz:firefoxOptions": {"args": ["-headless"]}}


def test_a_remembered_raw_headless_flag_is_refused_on_an_explicit_open():
    actions = RecordingActions()
    workspaces = manager(actions)
    actions.grid.alive.add("held")
    seated(workspaces.store, NAMED, session_id="held",
        settings={"browser": "chrome", "capabilities": RAW_HEADLESS},
        set_by={"browser": "caller", "capabilities": "caller"},
    )
    with pytest.raises(ValueError, match=re.escape("open_session(capabilities={})")):
        workspaces.open_browser(Caller(NAMED), browser="firefox")
    assert actions.closed == [] and actions.opened == 0
    assert "held" in actions.grid.alive


def test_a_reap_refuses_a_remembered_raw_headless_flag():
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead",
        settings={"browser": "firefox", "capabilities": RAW_HEADLESS},
        set_by={"browser": "caller", "capabilities": "caller"},
    )
    with pytest.raises(ValueError, match=re.escape("open_session(capabilities={})")):
        workspaces.resolve(NAMED_KEY)
    assert actions.opened == 0


def test_an_empty_object_and_latest_clear_what_was_remembered():
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), version="152", capabilities={"kubed:pool": "a"})
    workspaces.open_browser(Caller(NAMED), version="latest", capabilities={})
    settings = record_of(workspaces.store, NAMED).settings
    assert settings["version"] == "latest" and settings["capabilities"] == {}
    workspaces.open_browser(Caller(NAMED), fresh=True)
    assert actions.opened_settings[-1]["capabilities"] == {}


def test_switching_browser_drops_a_remembered_version():  # ruling 20
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), browser="chrome", version="152")
    workspaces.open_browser(Caller(NAMED), browser="firefox")
    assert "version" not in actions.opened_settings[-1]
    # Naming the same browser again is no switch.
    workspaces.open_browser(Caller(NAMED), browser="firefox", version="142")
    workspaces.open_browser(Caller(NAMED), browser="Firefox", fresh=True)
    assert actions.opened_settings[-1]["version"] == "142"


def test_a_switch_with_a_version_keeps_the_one_asked_for():
    actions = RecordingActions()
    workspaces = manager(actions)
    workspaces.open_browser(Caller(NAMED), browser="chrome", version="152")
    workspaces.open_browser(Caller(NAMED), browser="firefox", version="142")
    assert actions.opened_settings[-1]["version"] == "142"


def test_a_reap_replays_version_and_capabilities():
    actions = RecordingActions()
    workspaces = manager(actions)
    settings = {"browser": "chrome", "version": "152", "capabilities": {"kubed:pool": "a"}}
    seated(workspaces.store, NAMED, session_id="dead", settings=settings)
    workspaces.resolve(NAMED_KEY)
    assert actions.opened_settings == [settings]
    record = record_of(workspaces.store, NAMED)
    assert record.sent and record.ran == {"version": "100.0", "node": "node-1", "live_view": True}


def test_a_reopen_refuses_a_remembered_key_that_became_owned():  # ruling 26
    """Review Focus 3: a key an upgrade made owned is refused in words that
    say how to clear it, and no browser of another shape is opened."""
    actions = RecordingActions()
    workspaces = manager(actions)
    seated(workspaces.store, NAMED, session_id="dead", settings={"capabilities": {"browserName": "x"}},
    )
    with pytest.raises(ValueError, match=re.escape("open_session(capabilities={})")):
        workspaces.resolve(NAMED_KEY)
    assert actions.opened == 0


def test_the_record_keeps_sent_and_ran_and_who_ended_it():
    workspaces, _actions = opened_workspace()
    record = record_of(workspaces.store, NAMED)
    assert record.sent == [{"key": "browserName", "value": "chrome", "sources": ["option"]}]
    assert record.ran["node"] == "node-1" and record.ended is None
    workspaces.end_browser(Caller(NAMED, "admin"), admin=True)
    ended = record_of(workspaces.store, NAMED)
    assert ended.sent == record.sent and ended.ran == record.ran
    assert ended.ended["by"] == "admin" and isinstance(ended.ended["at"], float)
    workspaces.open_browser(Caller(NAMED))
    assert record_of(workspaces.store, NAMED).ended is None
    workspaces.end_browser(Caller(NAMED, "query"))
    assert record_of(workspaces.store, NAMED).ended["by"] == "caller"


def test_the_result_never_carries_sent_or_ran():
    told = manager().open_browser(Caller(NAMED))
    assert not {"sent", "ran", "session_id"} & told.keys()


def test_describe_reports_the_version_that_ran(named_caller):
    workspaces, _actions = opened_workspace()
    assert workspaces.describe(clients_module.caller())["version"] == "100.0"
    assert manager().describe(clients_module.caller())["version"] is None


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"sent": "x", "ran": [], "ended": {"by": "nobody"}},
        {"sent": [{"key": 1}], "ran": {"version": 5}, "ended": {"at": "x", "by": "admin"}},
        {"sent": [{"key": "a", "sources": ["somewhere"]}], "ended": {"at": True, "by": "caller"}},
    ],
)
def test_old_and_malformed_records_read_as_none(raw):  # Review Focus 5
    record = Session.from_json(json.dumps({"session_id": "a", **raw}))
    assert record.sent == [] and record.ended is None
    assert record.ran in (None, {"version": None, "node": None, "live_view": None})


def test_a_good_record_reads_back_whole():
    record = Session(
        session_id="a",
        sent=[{"key": "k:v", "value": {"x": [1]}, "sources": ["config", "raw"]}],
        ran={"version": "1", "node": "n", "live_view": False},
        ended={"at": 5.0, "by": "caller"},
    )
    assert Session.from_json(record.to_json()) == record


OLD = {
    "session_id": "grid-a",
    "settings": {"browser": "firefox", "width": 1400},
    "history": [{"origin": "https://a.test", "url": "https://a.test/x", "at": time.time()}],
    "site_data": {"cookies": [], "origins": {}},
    "sent": [{"key": "browserName", "value": "firefox", "sources": ["option"]}],
    "ran": {"version": "142.0", "node": "n", "live_view": True},
}


def test_a_record_without_sources_loses_its_settings_and_its_browser():  # ruling 14
    record = Session.from_json(json.dumps(OLD))
    assert record.settings == {} and record.set_by == {} and record.session_id == ""
    # An entry from before sessions were named is the default's (WS-54).
    shared = Workspace.from_json(json.dumps({**OLD, "sessions": []}))
    assert shared.history == [{**v, "session": "default"} for v in OLD["history"]]
    assert record.site_data == OLD["site_data"]
    assert record.sent == OLD["sent"] and record.ran == OLD["ran"]


@pytest.mark.parametrize(
    "set_by",
    [
        [],
        {"browser": "caller"},
        {"browser": "caller", "width": "nobody"},
        {"browser": "caller", "width": "caller", "height": "caller"},
    ],
)
def test_malformed_sources_read_as_an_old_record(set_by):
    record = Session.from_json(json.dumps({**OLD, "set_by": set_by}))
    assert record.settings == {} and record.session_id == ""


def test_a_new_record_reads_back_whole():
    raw = {**OLD, "set_by": {"browser": "caller", "width": "config"}}
    record = Session.from_json(json.dumps(raw))
    assert record.settings == OLD["settings"] and record.set_by == raw["set_by"]
    assert record.session_id == "grid-a"
    assert Session.from_json(record.to_json()) == record


def test_a_resize_marks_the_window_as_the_callers():  # ruling 13
    record = Session(
        settings={"width": 800, "height": 600}, set_by={"width": "config", "height": "config"}
    )
    assert record.reshaped({"width": 1024, "height": 768}).set_by == {
        "width": "caller",
        "height": "caller",
    }


def test_a_redis_store_built_without_a_client_reads_it_once_bound():
    store = RedisStore(prefix="p:")
    pointers = pointer.matching(store)
    assert not store.bound
    with pytest.raises(RuntimeError, match="bound when serving starts"):
        store.get("shop")
    assert pointers.get("b-1") is None  # a pointer never fails a call
    fake = FakeRedis()
    store.bind(fake)
    assert store.bound and store.client is fake
    assert store.get("shop") is None
    pointers.set("b-1", 1.0, 2.0)
    assert fake.get("p:pointer:b-1") is not None
    assert pointers.get("b-1") == (1.0, 2.0)


def test_a_bind_with_no_sources_reads_back_whole_through_redis():
    store = RedisStore(FakeRedis(), prefix="p:")
    m = manager(store=store)
    m.remember("w/default", "grid-a", settings={"browser": "firefox", "width": 1400})
    record = record_of(store, "w")
    assert record.session_id == "grid-a"
    assert record.settings == {"browser": "firefox", "width": 1400}
    assert record.set_by == {"browser": "caller", "width": "caller"}


def test_a_bind_keeps_the_sources_it_is_given_and_defaults_the_rest_to_the_caller():
    store = RedisStore(FakeRedis(), prefix="p:")
    m = manager(store=store)
    m.remember(
        "w/default",
        "grid-a",
        settings={"browser": "firefox", "width": 1400},
        set_by={"browser": "config", "height": "client"},
    )
    record = record_of(store, "w")
    assert record.session_id == "grid-a"
    assert record.set_by == {"browser": "config", "width": "caller"}


# ---- what a workspace carries over (spec 2026-10-27) -----------------------


def test_a_changed_config_reaches_the_next_explicit_open():  # ruling 1
    """An operator who changes `session.*` sees it at every workspace's next
    open: the config is read fresh, never frozen into the record."""
    ws = Workspaces(
        RecordingActions(),
        MemoryStore(),
        defaults={"browser": "chrome", "width": 800, "version": "150"},
    )
    ws.open_browser(Caller(NAMED))
    ws.defaults = {"browser": "firefox", "width": 1200, "version": "152"}
    ws.open_browser(Caller(NAMED), fresh=True)
    last = ws.actions.opened_settings[-1]
    assert (last["browser"], last["width"], last["version"]) == ("firefox", 1200, "152")


def test_a_dropped_client_header_no_longer_applies():
    """A header taken out of a client's config stops applying at its next
    open, instead of living on in the workspace it once opened."""
    ws = manager()
    ws.open_browser(caller_of({"workspace": NAMED}, {"sf-browser": "firefox"}))
    assert ws.actions.opened_settings[-1]["browser"] == "firefox"
    ws.open_browser(caller_of({"workspace": NAMED}), fresh=True)
    assert ws.actions.opened_settings[-1].get("browser") in (None, "chrome")


def test_only_what_the_caller_passed_is_carried():
    ws = Workspaces(RecordingActions(), MemoryStore(), defaults={"width": 800})
    ws.open_browser(Caller(NAMED), height=600)
    assert record_of(ws.store, NAMED).set_by == {"width": "config", "height": "caller"}
    ws.defaults = {}
    ws.open_browser(Caller(NAMED), fresh=True)
    assert ws.actions.opened_settings[-1] == {"height": 600}


def test_a_reap_replays_the_whole_stored_set():
    """A reap is not a new open: the browser comes back the shape it was,
    config values included, whatever the config says now."""
    ws = Workspaces(RecordingActions(), MemoryStore(), defaults={"width": 800})
    ws.open_browser(Caller(NAMED), height=600)
    ws.defaults = {"width": 1200}
    ws.actions.grid.alive.discard("generated-1")
    ws.resolve(NAMED_KEY)
    assert ws.actions.opened_settings[-1] == {"width": 800, "height": 600}
    # Still the config's: the next explicit open reads the config afresh.
    assert record_of(ws.store, NAMED).set_by == {"width": "config", "height": "caller"}
    ws.open_browser(Caller(NAMED), fresh=True)
    assert ws.actions.opened_settings[-1] == {"width": 1200, "height": 600}


def test_sf_browser_beats_a_config_version():  # Review Focus 2
    """Another browser is another version: the config's Chrome 152 is not
    sent to the Firefox a client's header asked for."""
    ws = Workspaces(RecordingActions(), MemoryStore(), defaults={"version": "152"})
    ws.open_browser(caller_of({"workspace": NAMED}, {"sf-browser": "firefox"}))
    last = ws.actions.opened_settings[-1]
    assert last["browser"] == "firefox" and "version" not in last


def test_a_resize_survives_a_config_change():  # Review Focus 3
    """A window the caller resized to is the caller's (ruling 13), so a
    changed config width does not undo it at the next open."""
    ws = Workspaces(RecordingActions(), MemoryStore(), defaults={"width": 800})
    ws.open_browser(Caller(NAMED))
    ws.reshape(NAMED_KEY, {"width": 1024, "height": 768})
    ws.defaults = {"width": 1200}
    ws.open_browser(Caller(NAMED), fresh=True)
    last = ws.actions.opened_settings[-1]
    assert (last["width"], last["height"]) == (1024, 768)


def test_a_passed_version_keeps_its_browser_after_session_browser_changes():
    """Review Focus 5: a version passed alone pinned the browser it was for
    (ruling 12), so a later `session.browser` does not move it."""
    ws = manager()
    ws.open_browser(Caller(NAMED), version="152")
    ws.defaults = {"browser": "firefox"}
    ws.open_browser(Caller(NAMED), fresh=True)
    last = ws.actions.opened_settings[-1]
    assert (last["browser"], last["version"]) == ("chrome", "152")


def test_a_remembered_owned_key_on_an_explicit_open_says_how_to_clear_it():
    """Ruling 3: the remembered object is the caller's to clear, so the
    refusal says how, and the held browser is not ended for it."""
    ws = manager()
    seated(ws.store, NAMED, session_id="held",
        settings={"capabilities": {"browserName": "x"}},
        set_by={"capabilities": "caller"},
    )
    ws.actions.grid.alive.add("held")
    with pytest.raises(ValueError, match=re.escape("open_session(capabilities={})")):
        ws.open_browser(Caller(NAMED))
    assert ws.actions.closed == []
    assert record_of(ws.store, NAMED).session_id == "held"


def test_an_owned_key_passed_now_is_not_called_remembered():
    ws = manager()
    with pytest.raises(ValueError) as refused:
        ws.open_browser(Caller(NAMED), capabilities={"browserName": "x"})
    assert "open_session(capabilities={})" not in str(refused.value)


def test_the_version_origin_reaches_the_open():
    ws = manager()
    ws.open_browser(Caller(NAMED), version="152")
    assert ws.actions.opened_version_from[-1] == "call"
    ws.open_browser(Caller(NAMED), fresh=True)
    assert ws.actions.opened_version_from[-1] == "remembered"
    ws.actions.grid.alive.discard("generated-2")
    ws.resolve(NAMED_KEY)
    assert ws.actions.opened_version_from[-1] == "remembered"
    assert "version_from" not in ws.actions.opened_settings[-1]

    configured = Workspaces(RecordingActions(), MemoryStore(), defaults={"version": "150"})
    configured.open_browser(Caller(NAMED))
    assert configured.actions.opened_version_from[-1] == "config"
    configured.actions.grid.alive.discard("generated-1")
    configured.resolve(NAMED_KEY)
    assert configured.actions.opened_version_from[-1] == "config"


def test_a_client_version_reaches_the_open_as_the_clients():
    ws = manager()
    ws.open_browser(caller_of({"workspace": NAMED}, {"sf-version": "152"}))
    assert ws.actions.opened_version_from[-1] == "client"


def test_an_upgraded_record_asks_for_open_session_and_keeps_its_site_data():
    """Review Focus 1: a record written before sources were kept lets go of
    its browser, which the Grid reaps, and keeps where it has been and what it
    saved, so the caller's next `open_session` signs back in."""
    saved = {"cookies": [{"name": "sid", "value": "1", "domain": "a.test"}], "origins": {}}
    old = {**OLD, "site_data": saved}
    fake = FakeRedis()
    # The session's fields, from before sources were kept, in its own record;
    # its history on the workspace's.
    fake.data[f"p:{NAMED_KEY}"] = json.dumps(old).encode()
    fake.data[f"p:{NAMED}"] = json.dumps(
        {"sessions": ["default"], "history": old["history"]}
    ).encode()
    ws = manager(store=RedisStore(fake, prefix="p:"))
    ws.actions.grid.alive.add(old["session_id"])
    with pytest.raises(faults.NoSession):
        ws.resolve(NAMED_KEY)
    assert ws.actions.closed == []  # left for the Grid to reap
    ws.open_browser(Caller(NAMED))
    assert ws.actions.closed == []
    assert ws.actions.opened_settings[-1]["site_data"] == saved
    assert shared_of(ws.store, NAMED).history[-1]["origin"] == "https://a.test"


# ---- the flows for a page (spec 2026-11-12-flow-sites-paths) ----------------

LOGIN_HINT = {
    "name": "login", "uri": "flow://flows/login", "description": "d",
    "parameters": ["email"], "required": ["email"],
}


def hinting(asked=None):
    m = manager(RecordingActions())

    def hints(name, url):
        if asked is not None:
            asked.append(url)
        return [LOGIN_HINT] if "/login" in url else []

    m.hints = hints
    seated(m.store, NAMED)
    m.remember(NAMED_KEY, "abc", "http://localhost:8080/")
    return m


def test_a_new_page_hints_the_flows_there():  # rulings 6, 12
    m = hinting()
    result = {"url": "http://localhost:8080/login?next=/admin"}
    m.settle(NAMED_KEY, result, browser="abc")
    assert result["flows_here"] == [LOGIN_HINT]


def test_a_route_change_is_a_new_page():  # ruling 2
    m = hinting()
    m.settle(NAMED_KEY, {"url": "http://localhost:8080/#/dashboard"}, browser="abc")
    result = {"url": "http://localhost:8080/#/auth/login"}
    m.settle(NAMED_KEY, result, browser="abc")
    assert result["flows_here"] == [LOGIN_HINT]


@pytest.mark.parametrize("first, then", [
    ("http://localhost:8080/login?next=/admin", "http://localhost:8080/login?next=/billing#x"),
    ("http://localhost:8080/login#a", "http://localhost:8080/login#b"),
    ("http://localhost:8080/#/auth/login?x=1", "http://localhost:8080/#/auth/login?x=2"),
    ("http://localhost:8080/login", "http://localhost:8080/login#access_token=T"),
])
def test_a_query_an_anchor_or_a_route_query_is_not_a_new_page(first, then):
    asked = []
    m = hinting(asked)
    m.settle(NAMED_KEY, {"url": first}, browser="abc")
    result = {"url": then}
    m.settle(NAMED_KEY, result, browser="abc")
    assert "flows_here" not in result and len(asked) == 1


@pytest.mark.parametrize(
    ("result", "browser"),
    [
        pytest.param(
            {"url": "http://localhost:8080/about"},
            "abc",
            id="a-new-page-with-nothing-for-it-carries-no-field",
        ),
        pytest.param(
            {"url": "http://localhost:8080/login"}, "old", id="another-browsers-page-never-hints"
        ),
    ],
)
def test_a_page_with_nothing_to_hint_carries_no_field(result, browser):
    m = hinting()
    m.settle(NAMED_KEY, result, browser=browser)
    assert "flows_here" not in result


def test_a_withheld_page_never_hints():  # ruling 6
    m = hinting()
    result = {"url": "http://localhost:8080/login?q=secret"}
    m.settle(NAMED_KEY, result, browser="abc", url=None)
    assert "flows_here" not in result


def test_a_page_that_does_not_parse_answers_as_ever():  # Review Focus 1
    m = hinting()
    result = {"url": "http://localhost:99999/login", "title": "t"}
    m.settle(NAMED_KEY, result, browser="abc")
    assert result == {"url": "http://localhost:99999/login", "title": "t"}


def test_a_hint_that_fails_leaves_the_result_alone(caplog):  # ruling 24
    m = hinting()
    m.hints = lambda name, url: 1 / 0
    result = {"url": "http://localhost:8080/login"}
    m.settle(NAMED_KEY, result, browser="abc")
    assert "flows_here" not in result and "ZeroDivisionError" in caplog.text


def test_with_no_flow_store_nothing_is_hinted():
    m = manager(RecordingActions())
    m.remember(NAMED_KEY, "abc", "http://localhost:8080/")
    result = {"url": "http://localhost:8080/login"}
    m.settle(NAMED_KEY, result, browser="abc")
    assert "flows_here" not in result


def test_open_session_hints_for_the_page_it_opened_on():  # ruling 19
    m = manager(RecordingActions())
    m.hints = lambda name, url: [LOGIN_HINT] if "/login" in url else []
    opened = m.open_browser(Caller(NAMED), url="http://localhost:8080/login")
    assert opened["flows_here"] == [LOGIN_HINT]
    # A changed setting replaces the browser, which reopens on the page (WS-85).
    again = m.open_browser(Caller(NAMED), width=1024)
    assert "joined" not in again and m.actions.opened == 2
    assert again["url"] == "http://localhost:8080/login"
    assert again["flows_here"] == [LOGIN_HINT]


def test_an_open_that_lost_the_race_hints_for_the_held_page():
    m = hinting()
    m.remember(NAMED_KEY, "abc", "http://localhost:8080/login")
    assert m._held(NAMED_KEY)["flows_here"] == [LOGIN_HINT]


def test_the_status_names_the_flows_for_its_page():  # ruling 25
    m = hinting()
    m.remember(NAMED_KEY, "abc", "http://localhost:8080/login")
    assert m.describe(Caller(NAMED))["flows_here"] == [LOGIN_HINT]
    m.remember(NAMED_KEY, "abc", "http://localhost:8080/about")
    assert "flows_here" not in m.describe(Caller(NAMED))
