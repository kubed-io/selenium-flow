"""Session keys, and the store: a workspace's record holding its list and its
history, each session's record beside it, and each key's lifetime by its place
in the list (WS-7, WS-81, WS-87, WS-88)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import pytest
from kubed.mcp.auth import Principal

from kubed.selenium_flow.principal import TOKEN
from kubed.selenium_flow.workspace import sessions
from kubed.selenium_flow.workspace.keepers import Keep, Keepers
from kubed.selenium_flow.workspace.store import (
    MemoryStore,
    RedisStore,
    Session,
    Workspace,
    refused_with,
)

from .fakes import Clock, FakeRedis, record_of, seated, shared_of

PREFIX = "selenium-flow:workspace:"


def test_every_session_key_holds_both_names():
    assert sessions.key_of("shop", "default") == "shop/default"
    assert sessions.key_of("shop", "tester") == "shop/tester"
    assert sessions.split("shop/default") == ("shop", "default")
    assert sessions.split("shop/tester") == ("shop", "tester")
    assert sessions.split("shop") == ("shop", "")


def test_a_log_line_never_names_a_session():
    assert sessions.logged("shop/x") == "shop (a session)"
    assert sessions.logged("shop/default") == "shop (a session)"
    assert sessions.logged("shop") == "shop"


@pytest.mark.parametrize(
    "name",
    [
        "current",
        "downloads",
        "console",
        "network",
        "files",
        "site-data",
        "a/b",
        "",
        ".x",
    ],
)
def test_reserved_names_are_refused(name):
    with pytest.raises(ValueError):
        sessions.valid_session_name(name)


def test_a_usable_name_is_returned():
    assert sessions.valid_session_name("tester") == "tester"
    assert sessions.valid_session_name("default") == "default"
    assert sessions.valid_session_name("admin") == "admin"


@dataclass
class Backend:
    """One store under test, at ``ttl=100`` and ``sub_ttl=10``: memory on a
    clock a test moves, or Redis, whose expiries a test reads."""

    store: MemoryStore | RedisStore
    clock: Clock
    fake: FakeRedis | None

    def at(self, seconds: float) -> Backend:
        self.clock.now = seconds
        return self

    def ttl(self, key: str):
        return self.fake.expiries[PREFIX + key]


@pytest.fixture(params=["memory", "redis"])
def backend(request) -> Backend:
    clock = Clock(0.0)
    if request.param == "memory":
        return Backend(MemoryStore(ttl=100, sub_ttl=10, clock=clock), clock, None)
    fake = FakeRedis()
    return Backend(RedisStore(fake, ttl=100, sub_ttl=10), clock, fake)


def fixed(keep: Keep):
    """A keeper that always answers ``keep``."""

    def keeper(name: str) -> Keep:
        return keep

    keeper.kind = keep.kind
    return keeper


def _listed(b: Backend, *names: str) -> None:
    """``shop`` listing ``names``, each with a record, written at 0 s."""
    b.at(0)
    b.store.set("shop", Workspace(sessions=list(names)))
    for name in names:
        b.store.upsert(f"shop/{name}", lambda r: Session())


def test_the_head_lives_as_the_workspace_does(backend):
    b = backend
    _listed(b, "a", "b")
    if b.fake is not None:
        assert (b.ttl("shop"), b.ttl("shop/a"), b.ttl("shop/b")) == (100, 100, 10)
        return
    assert b.at(9).store.get("shop/b") is not None
    assert b.at(11).store.get("shop/b") is None
    assert b.store.get("shop/a") is not None
    assert b.at(50).store.get("shop/a") is not None
    assert b.at(100).store.get("shop/a") is None


def test_a_kept_workspaces_head_never_expires_and_the_others_do(backend):
    b = backend
    asked = []
    b.store.keepers = Keepers(
        [lambda workspace: asked.append(workspace) or Keep("config", 1)]
    )
    _listed(b, "a", "b")
    assert set(asked) == {"shop"}, "keepers are asked with the workspace's name"
    if b.fake is not None:
        assert (b.ttl("shop"), b.ttl("shop/a"), b.ttl("shop/b")) == (None, None, 10)
        return
    assert b.at(11).store.get("shop/b") is None
    assert b.at(10**9).store.get("shop/a") is not None
    assert b.store.get("shop") is not None


def test_retain_applies_to_the_workspace_and_its_head(backend):
    b = backend
    _listed(b, "a", "b")
    b.store.keepers = Keepers([lambda workspace: Keep("config", 1)])
    b.store.retain("shop")
    if b.fake is not None:
        assert (b.ttl("shop"), b.ttl("shop/a"), b.ttl("shop/b")) == (None, None, 10)
    else:
        assert b.at(1000).store.get("shop") is not None
        assert b.store.get("shop/a") is not None
        assert b.store.get("shop/b") is None
    b.store.keepers = Keepers()
    b.store.retain("shop")
    if b.fake is not None:
        assert (b.ttl("shop"), b.ttl("shop/a")) == (100, 100)
        return
    assert b.at(1099).store.get("shop/a") is not None
    assert b.store.get("shop") is not None
    assert b.at(1100).store.get("shop/a") is None
    assert b.store.get("shop") is None


def test_a_workspace_kept_until_a_time_lasts_until_then(backend):
    b = backend
    now = 0.0 if b.fake is None else time.time()
    b.store.keepers = Keepers([fixed(Keep("temp_secrets", 1, now + 500))])
    _listed(b, "a", "b")
    if b.fake is not None:
        assert 499 <= b.ttl("shop") <= 500 and b.ttl("shop/a") == b.ttl("shop")
        assert b.ttl("shop/b") == 10
        return
    assert b.at(499).store.get("shop/a") is not None
    assert b.at(500).store.get("shop") is None


def test_a_session_that_becomes_head_takes_its_lifetime_at_its_next_write(backend):
    b = backend
    _listed(b, "a", "b")
    if b.fake is not None:
        assert b.ttl("shop/b") == 10
    b.at(5).store.update("shop", lambda r: r.without(["a"]))
    b.store.update("shop/b", lambda r: Session(session_id="g-b"))
    if b.fake is not None:
        assert b.ttl("shop/b") == 100
        return
    assert b.at(50).store.get("shop/b").session_id == "g-b"


def test_a_workspace_write_slides_its_heads_key(backend):
    b = backend
    b.at(0).store.set("shop", Workspace(sessions=["a", "b"]))
    b.store.set("shop/a", Session(session_id="g-a"))
    if b.fake is not None:
        # Redis counts down on its own: what is left of `shop/a`'s, nearly gone.
        b.fake.expiries[PREFIX + "shop/a"] = 1
    for now in range(5, 155, 5):
        if now % 2:
            b.at(now).store.update("shop", lambda r: r.visited())
        else:
            b.at(now).store.set("shop", Workspace(sessions=["a", "b"]))
    assert b.at(150).store.get("shop/a").session_id == "g-a"
    assert b.store.get("shop/b") is None
    if b.fake is not None:
        assert b.ttl("shop/a") == 100
    # A head with no record is not made.
    b.store.set("other", Workspace(sessions=["x"]))
    b.store.update("other", lambda r: r.visited())
    assert b.store.get("other/x") is None
    if b.fake is not None:
        assert PREFIX + "other/x" not in b.fake.data


def test_a_pinged_head_keeps_its_workspace_record(backend, monkeypatch):
    """A ping the Grid answered slides the expiry (WS-88): with no call at all,
    the head pinged past `ttl` keeps its workspace's record, and so its place.
    It is not a use, so the last use stays the open's (WS-95)."""
    from types import SimpleNamespace

    from kubed.selenium_flow.workspace import store as store_module
    from kubed.selenium_flow.workspace import workspaces as workspaces_module
    from kubed.selenium_flow.workspace.workspaces import Caller

    from .conftest import manager

    b = backend
    monkeypatch.setattr(workspaces_module, "time", SimpleNamespace(time=b.clock))
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=b.clock))
    workspaces = manager(store=b.store)
    b.at(10)
    workspaces.open_browser(Caller("shop"))
    browser = record_of(b.store, "shop").session_id
    for now in range(40, 400, 40):
        if b.fake is not None:
            # Redis counts down on its own: what is left of each, nearly gone.
            b.fake.expiries[PREFIX + "shop"] = b.fake.expiries[
                PREFIX + "shop/default"
            ] = 1
        b.at(now)
        workspaces.pinged("shop/default", browser)
    if b.fake is not None:
        assert (b.ttl("shop"), b.ttl("shop/default")) == (100, 100)
    assert shared_of(b.store, "shop").sessions == ["default"]
    assert shared_of(b.store, "shop").used_at == 10
    assert record_of(b.store, "shop").pinged_at == 360
    assert workspaces.head_of("shop") == "default"


def test_records_lists_workspaces_only(backend):
    store = backend.store
    store.set("shop", Workspace(sessions=["a"]))
    store.set("shop/a", Session(session_id="g-a"))
    store.set("shopper/b", Session())
    assert list(store.records()) == ["shop"]
    assert isinstance(store.records()["shop"], Workspace)
    assert list(store.sessions_of("shop")) == ["a"]
    assert isinstance(store.sessions_of("shop")["a"], Session)
    assert store.sessions_of("other") == {}


def test_owners_maps_every_sessions_browser_to_its_key(backend):
    store = backend.store
    store.set("shop", Workspace(sessions=["default", "a", "b"]))
    store.set("shop/default", Session(session_id="g-1"))
    store.set("shop/a", Session(session_id="g-2"))
    store.set("shop/b", Session())
    assert store.owners() == {"g-1": "shop/default", "g-2": "shop/a"}


def test_forget_workspace_forgets_every_session(backend):
    store = backend.store
    store.set("shop", Workspace(sessions=["default", "a"]))
    store.set("shop/default", Session())
    store.set("shop/a", Session())
    store.set("shopper", Workspace(sessions=["a"]))
    store.set("shopper/a", Session())
    store.forget_workspace("shop")
    assert store.get("shop") is None
    assert store.get("shop/default") is None
    assert store.get("shop/a") is None
    assert store.get("shopper") is not None
    assert store.get("shopper/a") is not None


def test_get_many_reads_each_key_in_order(backend):
    store = backend.store
    store.set("shop/a", Session(holder="a"))
    store.set("shop/c", Session(holder="c"))
    found = store.get_many(["shop/c", "shop/b", "shop/a"])
    assert [r.holder if r else None for r in found] == ["c", None, "a"]
    assert store.get_many([]) == []


def test_each_key_reads_as_its_own_type(backend):
    store = backend.store
    store.set("shop", Workspace(sessions=["a"]))
    store.set("shop/a", Session(holder="sub-a", session_id="g-a"))
    assert store.get("shop") == Workspace(sessions=["a"])
    assert store.get("shop/a") == Session(holder="sub-a", session_id="g-a")


OLD_JSON = json.dumps(
    {
        "session_id": "b-1",
        "opened_at": 5.0,
        "settings": {"browser": "firefox"},
        "set_by": {"browser": "caller"},
        "owner": "sub-a",
        "subs": ["tester"],
        "history": [
            {
                "origin": "https://example.com",
                "url": "https://example.com/a",
                "at": 4.0,
                "session": "default",
            },
        ],
    }
)


def test_a_workspace_record_without_sessions_is_the_old_shape():
    for record in (
        Workspace.from_json(OLD_JSON),
        _redis_read("shop", OLD_JSON),
    ):
        assert record.sessions == []
        assert record.head == "default"
        assert record.old.session.session_id == "b-1"
        assert record.old.session.settings == {"browser": "firefox"}
        assert record.old.owner == "sub-a"
        assert record.old.subs == ["tester"]
        assert [v["url"] for v in record.history] == ["https://example.com/a"]
        assert set(json.loads(record.to_json())) == {"sessions", "history"}


def test_an_old_sub_sessions_label_is_read_and_never_written():
    old = Session.from_json(
        json.dumps({"session_id": "", "label": "tester", "holder": "sub-b"})
    )
    assert (old.label_was, old.holder) == ("tester", "sub-b")
    assert "label_was" not in json.loads(old.to_json())
    assert "label" not in json.loads(old.to_json())


def _redis_read(key, raw):
    fake = FakeRedis()
    fake.data[PREFIX + key] = raw.encode()
    return RedisStore(fake).get(key)


def test_a_record_round_trips():
    session = Session(holder="sub-a", session_id="g-1", called_at=3.0)
    assert Session.from_json(session.to_json()) == session
    shared = Workspace(sessions=["a", "b"]).visited(
        "https://example.com/x", session="a"
    )
    assert Workspace.from_json(shared.to_json()) == shared
    assert Workspace.from_json('{"sessions": []}').head is None
    assert Workspace.from_json('{"sessions": ["a", 3, "b", "a"]}').sessions == [
        "a",
        "b",
    ]


def test_last_used_is_the_latest_of_open_call_and_ping():
    assert Session().last_used == 0.0
    assert Session(opened_at=5.0, called_at=3.0, pinged_at=4.0).last_used == 5.0
    assert Session(opened_at=1.0, called_at=7.0, pinged_at=4.0).last_used == 7.0
    assert Session(opened_at=1.0, called_at=2.0, pinged_at=9.0).last_used == 9.0
    assert "last_used" not in json.loads(Session(opened_at=5.0).to_json())


def test_a_list_appends_a_name_once_and_drops_names():
    shared = Workspace().listing("a").listing("b").listing("a")
    assert shared.sessions == ["a", "b"]
    assert shared.head == "a"
    assert shared.without(["a"]).sessions == ["b"]
    assert shared.without(["a", "b"]).head is None


def test_headed_puts_the_opener_first_and_the_idle_head_behind_it():  # WS-86
    shared = Workspace(["a", "b", "c", "d"])
    moved = shared.headed("c", "a", 5.0)
    assert moved.sessions == ["c", "a", "b", "d"]
    assert moved.main_moved == {"a": {"to": "c", "at": 5.0}}
    assert shared.headed("c", "b", 5.0) is shared, "b is not the head"
    assert shared.headed("c", None, 5.0) is shared
    assert shared.headed("a", "a", 5.0) is shared
    assert shared.headed("e", "a", 5.0) is shared, "e is not listed"


def test_headed_stamps_the_old_heads_top_entry_with_the_move():  # WS-86
    shared = (
        Workspace(["a", "b"])
        .visited("https://old.example.com/a?q=1", now=1.0, session="a")
        .visited("https://b.example.com/", now=2.0, session="b")
        .visited("https://example.com/new?q=2", now=3.0, session="a")
    )
    moved = shared.headed("b", "a", 500.0)
    assert [(v["url"], v["at"]) for v in moved.history] == [
        ("https://example.com/new?q=2", 500.0),
        ("https://b.example.com/", 2.0),
        ("https://old.example.com/a", 1.0),
    ]
    later = moved.pruned(now=550.0, ttl=1000, sub_ttl=100)
    assert later.page("a") == "https://example.com/new?q=2"
    assert shared.headed("b", "b", 500.0).history == shared.history


def test_a_moved_session_back_at_the_head_has_no_notice():  # WS-86
    back = Workspace(["a", "b"]).headed("b", "a", 5.0).headed("a", "b", 6.0)
    assert back.sessions == ["a", "b"]
    assert back.main_moved == {"b": {"to": "a", "at": 6.0}}
    assert back.told("a") == (back, None)


def test_a_notice_is_told_once_with_the_head_it_is_told_at():  # WS-86
    moved = Workspace(["a", "b", "c"]).headed("b", "a", 5.5)
    rest, notice = moved.told("a")
    assert notice == {"from": "a", "to": "b", "at": 5}
    assert rest.main_moved == {}
    assert rest.told("a") == (rest, None)


def test_a_notice_of_a_session_now_at_the_head_is_dropped_untold():  # WS-86
    # The new head expired and was pruned, so the old head heads the list
    # again without an open: its notice is dropped, never told as main.
    pruned = Workspace(["a", "b", "c"]).headed("b", "a", 5.0).without(["b"])
    assert pruned.head == "a" and "a" in pruned.main_moved
    rest, notice = pruned.told("a")
    assert notice is None and rest.main_moved == {}
    unlisted = Workspace(["a"], main_moved={"z": {"to": "a", "at": 1.0}})
    rest, notice = unlisted.told("z")
    assert notice is None and rest.main_moved == {}


def test_without_drops_the_notice_of_a_name_that_leaves():  # WS-86
    moved = Workspace(["a", "b", "c"]).headed("b", "a", 5.0)
    assert moved.without(["c"]).main_moved == moved.main_moved
    gone = moved.without(["a"])
    assert gone.sessions == ["b", "c"] and gone.main_moved == {}


def test_main_moved_round_trips_and_reads_tolerantly():  # WS-86
    moved = Workspace(["a", "b"]).headed("b", "a", 5.0)
    assert Workspace.from_json(moved.to_json()) == moved
    assert "main_moved" not in json.loads(Workspace(["a"]).to_json())
    for raw in (
        [],
        "x",
        {"a": "b"},
        {"a": {"to": 3, "at": 1.0}},
        {"a": {"to": "b", "at": "soon"}},
        {"a": {"to": "b", "at": float("nan")}},
        {"a": {"to": "b"}},
        {"z": {"to": "b", "at": 1.0}},
    ):
        data = {"sessions": ["b", "a"], "history": [], "main_moved": raw}
        assert Workspace.from_json(json.dumps(data)).main_moved == {}, raw
    kept = {"sessions": ["b", "a"], "main_moved": {"a": {"to": "b", "at": 2}}}
    assert Workspace.from_json(json.dumps(kept)).main_moved == {
        "a": {"to": "b", "at": 2.0}
    }


def test_the_heads_top_entry_is_the_one_kept():
    shared = (
        Workspace(sessions=["a", "b"])
        .visited("https://a.test/1", now=0.0, session="a")
        .visited("https://b.test/1", now=0.0, session="b")
    )
    later = shared.pruned(now=10**6, ttl=100, sub_ttl=10)
    assert [v["session"] for v in later.history] == ["a"]
    assert later.history_cleared().history == later.history
    assert [v["session"] for v in shared.history_cleared(["b"]).history] == ["b", "a"]


@pytest.mark.parametrize("name", ["console", "network", "files", "site-data"])
def test_a_name_a_session_uri_once_started_with_cannot_name_a_session(name):
    from kubed.selenium_flow.workspace.workspaces import Caller

    from .conftest import manager

    with pytest.raises(ValueError):
        manager().session_of(Caller("shop"), name)
    pinned = Caller.from_request({"workspace": ["shop"], "session": [name]}, {})
    with pytest.raises(ValueError):
        _ = pinned.pinned


def test_seated_is_read_back_by_record_of():
    store = MemoryStore(clock=Clock())
    visit = {
        "origin": "https://example.com",
        "url": "https://example.com/a",
        "at": 1.0,
        "session": "default",
    }
    seated(store, "shop", "default", session_id="b-1", history=[visit])
    seated(store, "shop", "tester", session_id="b-2")
    assert record_of(store, "shop").session_id == "b-1"
    assert record_of(store, "shop", "tester").session_id == "b-2"
    assert store.get("shop/default").session_id == "b-1"
    assert shared_of(store, "shop").page("default") == "https://example.com/a"
    assert shared_of(store, "shop").sessions == ["default", "tester"]


def test_own_name_is_the_username_when_valid():
    who = Principal("oidc", subject="3f2a-77", username="sam")
    assert sessions.own_name(who) == "sam"


@pytest.mark.parametrize("username", ["current", "a b", None])
def test_own_name_falls_back_to_the_subject(username):
    who = Principal("oidc", subject="3f2a-77", username=username)
    assert sessions.own_name(who) == "3f2a-77"


@pytest.mark.parametrize("name", ["admin ", " default"])
def test_a_padded_reserved_username_falls_to_the_subject(name):
    who = Principal("oidc", subject="sub-x", username=name)
    assert sessions.own_name(who) == "sub-x"


def test_an_own_name_nothing_valid_names_is_refused():
    with pytest.raises(ValueError) as refused:
        sessions.own_name(Principal("oidc", subject="auth0|1"))
    assert str(refused.value) == sessions.OWN_UNNAMED


def test_the_token_and_no_principal_are_admin_and_default():
    assert sessions.own_name(TOKEN) == "admin"
    assert sessions.own_name(None) == "default"


def test_last_use_is_stamped_by_a_visit_and_an_old_record_reads_one():
    used = Workspace().visited("https://a.example.com/", now=50.0)
    assert used.used_at == 50.0
    assert Workspace.from_json(used.to_json()).used_at == 50.0
    assert "used_at" not in json.loads(Workspace().to_json())
    old = Workspace.from_json(
        json.dumps(
            {
                "sessions": ["default"],
                "used_at": "x",
                "history": [
                    {
                        "origin": "https://a.example.com",
                        "url": "https://a.example.com/",
                        "at": 40.0,
                        "session": "default",
                    }
                ],
            }
        )
    )
    assert old.used(Session(opened_at=45.0)) == 45.0
    assert old.used(None) == 40.0
    assert Workspace().used(None) == 0.0
    # A ping is no use (WS-95): the head's open or its last call, never its ping.
    head = Session(opened_at=10.0, called_at=20.0, pinged_at=99.0)
    assert Workspace(sessions=["default"]).used(head) == 20.0


def _refusal(site, kept_by="allow", count=1, at=1.0):
    return {"site": site, "list": kept_by, "count": count, "at": at}


def test_refused_with():  # WS-106
    kept = refused_with([], [_refusal("a.example"), _refusal("b.example")])
    assert [e["site"] for e in kept] == ["b.example", "a.example"]
    again = refused_with(kept, [_refusal("a.example", "block", count=2, at=9.0)])
    assert again == [
        _refusal("a.example", "block", count=3, at=9.0),
        _refusal("b.example"),
    ]
    assert kept[1] == _refusal("a.example")  # pure
    ten = refused_with([], [_refusal(f"{n}.example") for n in range(10)])
    eleven = refused_with(ten, [_refusal("10.example")])
    assert [e["site"] for e in eleven] == [f"{n}.example" for n in range(10, 0, -1)]


def test_refused_round_trips_and_reads_tolerantly():  # WS-106
    record = Workspace(["a"], refused=[_refusal("a.example", count=2, at=5.0)])
    assert Workspace.from_json(record.to_json()) == record
    assert "refused" not in json.loads(Workspace(["a"]).to_json())
    good = _refusal("a.example")
    for bad in (
        "a.example",
        {**good, "site": ""},
        {**good, "site": 3},
        {**good, "list": "deny"},
        {**good, "count": 0},
        {**good, "count": True},
        {**good, "at": "now"},
        {k: v for k, v in good.items() if k != "at"},
    ):
        data = {"sessions": ["a"], "refused": [bad, good]}
        assert Workspace.from_json(json.dumps(data)).refused == [good], bad
    for raw in (None, {}, 3):
        assert (
            Workspace.from_json(json.dumps({"sessions": [], "refused": raw})).refused
            == []
        )
    # An entry holds what WS-106 names and nothing else of a page.
    extra = {**good, "url": "https://a.example/secret"}
    data = {"sessions": [], "refused": [extra]}
    assert Workspace.from_json(json.dumps(data)).refused == [good]
    many = [_refusal(f"{n}.example") for n in range(12)]
    data = {"sessions": [], "refused": many}
    assert Workspace.from_json(json.dumps(data)).refused == many[:10]
