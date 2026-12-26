"""Every caller acts in its own session, and a session is held by the subject
that opened it (WS-82, WS-83, WS-84)."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from kubed.mcp.auth import Principal
from starlette.testclient import TestClient

from kubed.selenium_flow import errors, faults
from kubed.selenium_flow.principal import TOKEN as TOKEN_PRINCIPAL
from kubed.selenium_flow.principal import ours
from kubed.selenium_flow.workspace import locks, sessions
from kubed.selenium_flow.workspace import workspaces as workspaces_module
from kubed.selenium_flow.workspace.store import MemoryStore, RedisStore
from kubed.selenium_flow.workspace.workspaces import Caller

from .conftest import TOKEN, manager
from .fakes import Clock, FakeRedis, RecordingActions, record_of, seated, shared_of
from .test_locks import in_thread

pytestmark = pytest.mark.unit

FIRST = Principal("oidc", subject="sub-a", username="first")
SECOND = Principal("oidc", subject="sub-b", username="second")
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def as_(principal=None, workspace="shop"):
    return Caller(workspace, "query", principal=principal)


def pinned(session, principal=None, workspace="shop"):
    caller = Caller.from_request({"workspace": [workspace], "session": [session]}, {})
    return replace(caller, principal=principal)


def built(store=None, actions=None):
    store = store if store is not None else MemoryStore()
    actions = actions or RecordingActions()
    return manager(actions, store), store, actions


def test_an_unnamed_call_acts_in_the_callers_own_session():
    workspaces, _, _ = built()
    for principal, own in (
        (FIRST, "first"),
        (TOKEN_PRINCIPAL, "admin"),
        (None, "default"),
    ):
        key = sessions.key_of("shop", own)
        assert workspaces.session_of(as_(principal)) == key
        assert workspaces.reading(as_(principal)) == key


def test_two_subjects_get_two_sessions():
    workspaces, store, actions = built()
    first = workspaces.open_browser(as_(FIRST))
    second = workspaces.open_browser(as_(SECOND))
    assert (first["session"], second["session"]) == ("first", "second")
    assert record_of(store, "shop", "first").holder == "sub-a"
    assert record_of(store, "shop", "second").holder == "sub-b"
    assert shared_of(store, "shop").sessions == ["first", "second"]
    assert actions.opened == 2 and actions.closed == []


def test_an_unnamed_call_with_no_session_opens_nothing():
    workspaces, store, actions = built()
    ran = []
    with pytest.raises(faults.NoSession, match="open_session"):
        workspaces.act(as_(FIRST), ran.append, tool="navigate")
    assert ran == [] and actions.opened == 0
    assert record_of(store, "shop", "first") is None
    assert shared_of(store, "shop") is None


def test_an_unnamed_read_with_no_session_answers_empty_and_makes_nothing():
    workspaces, store, _ = built()
    seated(store, "shop", session_id="g-default")
    seated(store, "shop", "tester", holder="sub-b")
    before = {**store.records(), **store.sessions_of("shop")}
    context = workspaces.describe(as_(FIRST))
    assert (context["session"], context["main"], context["live"]) == (
        "first",
        False,
        False,
    )
    assert context["url"] is None
    assert {**store.records(), **store.sessions_of("shop")} == before
    assert shared_of(store, "shop").sessions == ["default", "tester"]
    assert record_of(store, "shop", "first") is None


@pytest.mark.parametrize(
    "call",
    [
        lambda w: w.session_of(as_(SECOND), "first"),
        lambda w: w.session_of(pinned("first", SECOND)),
        lambda w: w.reading(as_(SECOND), "first"),
    ],
    ids=["argument", "pin", "reading"],
)
def test_another_subjects_session_is_refused(call):
    workspaces, _, _ = built()
    workspaces.open_browser(as_(FIRST))
    with pytest.raises(faults.Held) as refused:
        call(workspaces)
    assert str(refused.value) == "that session is held by another caller"
    assert errors.status_for(refused.value) == 403


def test_a_refused_open_makes_nothing():
    workspaces, store, actions = built()
    workspaces.open_browser(as_(FIRST))
    before = record_of(store, "shop", "first")
    with pytest.raises(faults.Held):
        workspaces.open_browser(as_(SECOND), session="first")
    assert record_of(store, "shop", "first") == before
    assert record_of(store, "shop", "first").holder == "sub-a"
    assert actions.opened == 1 and actions.closed == []


def test_the_same_subject_shares_its_session():
    workspaces, store, _ = built()
    one = as_(FIRST)
    other = replace(
        Caller.from_request({}, {"sf-workspace": ["shop"]}),
        principal=Principal("oidc", subject="sub-a", username="first"),
    )
    key = sessions.key_of("shop", "first")
    assert workspaces.open_browser(one)["session"] == "first"
    assert workspaces.session_of(other) == key
    assert workspaces.act(other, lambda sid: {"acted_on": sid})["acted_on"] == (
        record_of(store, "shop", "first").session_id
    )
    assert workspaces.open_browser(other, session="first")["session"] == "first"
    assert record_of(store, "shop", "first").holder == "sub-a"


def test_two_callers_of_one_subject_take_turns_in_its_session():  # WS-84, WS-39
    """Two connections of one subject, naming nothing, reach the one session
    it holds: the second call waits its turn behind the first, and another
    subject is refused rather than queued."""
    workspaces, store, _ = built()
    one = as_(FIRST)
    other = replace(
        Caller.from_request({}, {"sf-workspace": ["shop"]}),
        principal=Principal("oidc", subject="sub-a", username="first"),
    )
    workspaces.open_browser(one)
    sid = record_of(store, "shop", "first").session_id
    order, entered, release = [], threading.Event(), threading.Event()

    def first(acted_on):
        order.append(("first", acted_on))
        entered.set()
        release.wait(5)
        order.append(("first done", acted_on))
        return {}

    def second(acted_on):
        order.append(("second", acted_on))
        return {}

    ran = in_thread(lambda: workspaces.act(one, first))
    assert entered.wait(5)
    waited = in_thread(lambda: workspaces.act(other, second))
    # Until the second holds a ticket behind the first's (internals: the one
    # deterministic sign that it waits on the session's turn).
    turns = locks._holds[sid].lock
    deadline = time.monotonic() + 5
    while turns._next - turns._serving < 2:
        assert time.monotonic() < deadline, "the second call never queued"
        time.sleep(0.001)
    with pytest.raises(faults.Held):
        workspaces.act(as_(SECOND), second, session="first")
    assert order == [("first", sid)]
    release.set()
    for thread, outcome in (ran, waited):
        thread.join(5)
        assert outcome == [{}]
    assert order == [("first", sid), ("first done", sid), ("second", sid)]


def test_an_admin_route_is_not_held():
    from .test_admin_live import build

    server = build()
    store = server.workspaces.store
    seated(
        store,
        "w1",
        "first",
        holder="sub-a",
        session_id="g-first",
        ran={"live_view": True},
        settings={"capture": True},
        set_by={"capture": "caller"},
    )
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    base = "/admin/workspaces/w1"
    picked = {"session": "first"}
    # The admin's reads of it: its row, its capture and its live view.
    row = client.get(f"{base}/session", params=picked)
    assert row.status_code == 200, row.text
    assert row.json()["session_id"] == "g-first"
    assert client.get(f"{base}/console", params=picked).status_code == 200
    live = client.get(f"{base}/live", params=picked)
    assert live.status_code == 200, live.text
    # Its End.
    ended = client.delete(f"{base}/session", params=picked)
    assert ended.status_code == 200, ended.text
    assert ended.json()["session_id"] == "g-first"
    assert not record_of(store, "w1", "first").attached
    assert record_of(store, "w1", "first").holder == "sub-a"
    # And End all.
    store.update("w1/first", lambda r: replace(r, session_id="g-again"))
    every = client.post(f"{base}/end-all")
    assert every.status_code == 200, every.text
    assert every.json()["ended"] == 2
    assert not record_of(store, "w1", "first").attached


def test_an_invalid_own_name_is_refused_with_a_400():
    workspaces, store, _ = built()
    caller = as_(Principal("oidc", subject="auth0|1"))
    with pytest.raises(ValueError) as refused:
        workspaces.session_of(caller)
    assert str(refused.value) == sessions.OWN_UNNAMED
    assert errors.status_for(refused.value) == 400
    assert shared_of(store, "shop") is None
    assert workspaces.session_of(caller, "x", opening=True) == "shop/x"
    assert record_of(store, "shop", "x").holder == "auth0|1"


def test_a_name_another_holds_is_refused():
    workspaces, store, actions = built()
    assert workspaces.open_browser(as_(TOKEN_PRINCIPAL))["session"] == "admin"
    impostor = as_(Principal("oidc", subject="sub-c", username="admin"))
    with pytest.raises(faults.Held):
        workspaces.session_of(impostor, "admin")
    with pytest.raises(faults.Held):
        workspaces.open_browser(impostor, session="admin")
    assert record_of(store, "shop", "admin").holder == "admin"
    assert actions.opened == 1


@pytest.mark.parametrize("token_first", [True, False], ids=["token-first", "jwt-first"])
@pytest.mark.parametrize("username", ["admin", "default"])
def test_a_jwt_is_never_named_admin_or_default(username, token_first):
    """A JWT whose username is the token's or no principal's own name has its
    subject as its own name, so it never takes either's session (WS-82)."""
    workspaces, store, _ = built()
    jwt = as_(Principal("oidc", subject="sub-c", username=username))
    reserved = as_(TOKEN_PRINCIPAL if username == "admin" else None)
    if token_first:
        assert workspaces.open_browser(reserved)["session"] == username
    assert workspaces.session_of(jwt) == "shop/sub-c"
    assert workspaces.open_browser(jwt)["session"] == "sub-c"
    assert record_of(store, "shop", "sub-c").holder == "sub-c"
    if not token_first:
        assert record_of(store, "shop", username) is None
        assert workspaces.open_browser(reserved)["session"] == username
    assert record_of(store, "shop", username).holder == (
        "admin" if username == "admin" else "default"
    )
    nameless = as_(Principal("oidc", subject="auth0|1", username=username))
    with pytest.raises(ValueError) as refused:
        workspaces.session_of(nameless)
    assert str(refused.value) == sessions.OWN_UNNAMED
    if username == "default":  # kubed-mcp refuses an oidc subject of `admin`
        with pytest.raises(ValueError, match="your token gives no name"):
            sessions.own_name(Principal("oidc", subject=username, username=username))


@pytest.mark.parametrize("backend", ["memory", "redis"])
def test_two_subjects_racing_one_name_leave_one_holder(backend, monkeypatch):
    store = MemoryStore() if backend == "memory" else RedisStore(FakeRedis())
    workspaces, _, _ = built(store)
    # FIRST's record lands after SECOND's check and before SECOND's write.
    workspaces.session_of(as_(FIRST), opening=True)
    real, missed = store.get, []

    def get(key):
        # The session's key only: the workspace's is read first, for the move
        # (WS-90).
        if not missed and key == "shop/first":
            missed.append(key)
            return None
        return real(key)

    monkeypatch.setattr(store, "get", get)
    with pytest.raises(faults.Held):
        workspaces.session_of(as_(SECOND), "first", opening=True)
    assert missed == ["shop/first"], "SECOND's check saw no record"
    monkeypatch.undo()
    assert record_of(store, "shop", "first").holder == "sub-a"
    assert shared_of(store, "shop").sessions == ["first"]


def test_the_token_reaches_admin_over_http(server):
    server.workspaces.actions = RecordingActions()
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    opened = client.post("/browser?workspace=shop", json={})
    assert opened.status_code == 200, opened.text
    assert opened.json()["session"] == "admin"
    assert record_of(server.workspaces.store, "shop", "admin").holder == "admin"


def _clocked(monkeypatch, ttl=100, sub_ttl=10):
    """A manager on a memory store at ``ttl`` and ``sub_ttl``, its clock and
    the wall time the manager stamps moved together by hand."""
    clock = Clock(0.0)
    monkeypatch.setattr(workspaces_module, "time", SimpleNamespace(time=clock))
    workspaces, store, _ = built(MemoryStore(ttl=ttl, sub_ttl=sub_ttl, clock=clock))
    return workspaces, store, clock


def _names(context):
    return [(s["name"], s["main"]) for s in context["sessions"]]


def test_a_new_workspaces_list_is_empty_until_its_first_open():
    workspaces, store, _ = built()
    context = workspaces.describe(as_())
    assert context["sessions"] == []
    assert context["main"] is False
    assert shared_of(store, "shop") is None
    opened = workspaces.open_browser(as_())
    assert (opened["session"], opened["main"]) == ("default", True)
    assert shared_of(store, "shop").sessions == ["default"]
    assert _names(workspaces.describe(as_())) == [("default", True)]


def test_the_first_to_open_heads_the_list():
    workspaces, store, _ = built()
    first = workspaces.open_browser(as_(FIRST))
    second = workspaces.open_browser(as_(SECOND))
    assert shared_of(store, "shop").sessions == ["first", "second"]
    assert (first["main"], second["main"]) == (True, False)
    assert _names(workspaces.describe(as_(SECOND))) == [
        ("first", True),
        ("second", False),
    ]
    assert workspaces.describe(as_(FIRST))["main"] is True
    assert workspaces.describe(as_(SECOND))["main"] is False


def test_an_expired_session_leaves_the_list(monkeypatch):
    workspaces, store, clock = _clocked(monkeypatch)
    workspaces.open_browser(as_(FIRST))
    workspaces.open_browser(as_(SECOND))
    clock.now = 11
    assert record_of(store, "shop", "second") is None
    assert _names(workspaces.describe(as_(FIRST))) == [("first", True)]
    assert shared_of(store, "shop").sessions == ["first"]
    with pytest.raises(faults.NoSession):
        workspaces.session_of(as_(FIRST), "second")


def test_every_call_slides_the_workspace_record(monkeypatch):
    workspaces, store, clock = _clocked(monkeypatch)
    workspaces.open_browser(as_(FIRST))
    clock.now = 50
    # A result with no page: nothing goes on the history.
    assert "url" not in workspaces.act(as_(FIRST), lambda sid: {"acted_on": sid})
    clock.now = 120
    assert shared_of(store, "shop") is not None
    assert record_of(store, "shop", "first") is not None
    clock.now = 150
    assert shared_of(store, "shop") is None


def test_the_heads_record_outlives_ttl_while_only_a_sub_session_is_used(monkeypatch):
    workspaces, store, clock = _clocked(monkeypatch)
    workspaces.open_browser(as_(FIRST))
    workspaces.open_browser(as_(SECOND))
    for now in range(5, 155, 5):
        clock.now = now
        workspaces.act(as_(SECOND), lambda sid: {"acted_on": sid})
    assert record_of(store, "shop", "first") is not None
    assert record_of(store, "shop", "second") is not None
    assert shared_of(store, "shop").sessions[0] == "first"
    assert workspaces.head_of("shop") == "first"


def test_an_admin_route_must_name_its_session_and_acts_only_on_the_one_named():
    from .test_admin_live import build

    server = build()
    store = server.workspaces.store
    seated(store, "shop", "first", holder="sub-a", session_id="g-first")
    seated(store, "shop", "second", holder="sub-b", session_id="g-second")
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    # No `?session=`: a 400 naming the parameter, and nothing is acted on.
    for call in (client.get, client.delete):
        refused = call("/admin/workspaces/shop/session")
        assert refused.status_code == 400, refused.text
        assert "?session=" in refused.json()["error"]
    assert record_of(store, "shop", "first").attached
    assert record_of(store, "shop", "second").attached
    # Naming the head acts on the head; naming another acts on that one.
    row = client.get("/admin/workspaces/shop/session", params={"session": "first"})
    assert row.status_code == 200, row.text
    assert (row.json()["session"], row.json()["main"]) == ("first", True)
    assert row.json()["session_id"] == "g-first"
    picked = client.get("/admin/workspaces/shop/session", params={"session": "second"})
    assert (picked.json()["session"], picked.json()["main"]) == ("second", False)


def test_a_calls_span_says_whether_its_session_heads_the_list():
    workspaces, _, _ = built()
    workspaces.open_browser(as_(FIRST))
    workspaces.open_browser(as_(SECOND))
    assert workspaces.calls.is_head("shop/first") is True
    assert workspaces.calls.is_head("shop/second") is False
    assert workspaces.calls.is_head("shop") is True


def test_a_named_session_with_no_record_is_refused_unless_it_is_the_callers_own():
    workspaces, store, actions = built()
    # `default` is a name like any other: a JWT naming it with no record is refused.
    for call in (
        lambda: workspaces.session_of(as_(FIRST), "default"),
        lambda: workspaces.session_of(pinned("default", FIRST)),
        lambda: workspaces.reading(as_(FIRST), "default"),
    ):
        with pytest.raises(faults.NoSession):
            call()
    # The caller's own, named: its key, and nothing is made, as with no name.
    for caller in (as_(), pinned("default")):
        assert workspaces.session_of(caller, "default") == "shop/default"
        assert workspaces.reading(caller, "default") == "shop/default"
    assert workspaces.session_of(as_(FIRST), "first") == "shop/first"
    assert shared_of(store, "shop") is None and record_of(store, "shop") is None
    assert actions.opened == 0
    # An own name that cannot be read gives no exemption.
    nameless = as_(Principal("oidc", subject="auth0|1"))
    with pytest.raises(faults.NoSession):
        workspaces.session_of(nameless, "default")


@pytest.mark.parametrize(
    ("holder", "caller"),
    [
        ("admin", TOKEN_PRINCIPAL),
        ("default", None),
        ("auth0|1", ours(Principal("oidc", "auth0|1"))),
        (
            "preferred_username:sam",
            ours(Principal("oidc", "preferred_username:sam", "sam")),
        ),
    ],
    ids=["token", "no-principal", "sub", "username-only"],
)
def test_a_holder_from_before_is_reached_by_the_same_caller(holder, caller):  # WS-84
    workspaces, store, _ = built()
    seated(store, "shop", "x", holder=holder, session_id="g-x")
    assert workspaces.session_of(as_(caller), "x") == "shop/x"
    assert workspaces.reading(as_(caller), "x") == "shop/x"


def test_a_session_held_by_default_refuses_a_sub_of_default():  # WS-84, AUTH-57
    workspaces, store, _ = built()
    seated(store, "shop", "x", holder="default", session_id="g-x")
    with pytest.raises(faults.Held) as refused:
        workspaces.session_of(as_(ours(Principal("oidc", "default"))), "x")
    assert str(refused.value) == "that session is held by another caller"
    assert errors.status_for(refused.value) == 403


def test_no_jwt_can_hold_anonymous():  # WS-84
    with pytest.raises(ValueError):
        Principal("oidc", "anonymous")
    workspaces, store, _ = built()
    seated(store, "shop", "x", holder="anonymous", session_id="g-x")
    for caller in (TOKEN_PRINCIPAL, None):
        with pytest.raises(faults.Held):
            workspaces.session_of(as_(caller), "x")
