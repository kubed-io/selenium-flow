"""A workspace's state, last use and keepers on the admin list, the admin's
open, and a workspace nothing keeps leaving no trace (WS-95 to WS-98)."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.http.admin import workspaces as admin
from kubed.selenium_flow.workspace.store import Session, Workspace
from kubed.selenium_flow.workspace.workspaces import Caller

from .conftest import TOKEN
from .fakes import Clock, seated
from .test_admin_events import _close, _listen, _request, _until

T0 = 1_790_800_000.0
TTL = 86400  # the store's default `workspace.ttl`
FLOW = {
    "description": "log in",
    "steps": [{"tool": "navigate", "args": {"url": "https://example.com/"}}],
}


@pytest.fixture
def client(data_server):
    return TestClient(
        data_server.mcp.server.http_app(),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def by_key(payload: dict) -> dict:
    return {row["key"]: row for row in payload["workspaces"]}


def keys(payload: dict) -> list[str]:
    return [row["key"] for row in payload["workspaces"]]


def visits(url: str, now: float) -> list[dict]:
    return Workspace().visited(url, now=now).history


def aged(path: Path, at: float) -> None:
    """Set the time every file and folder under ``path`` was last modified to
    ``at``, deepest first, so setting one never moves its parent's."""
    for folder, dirs, files in os.walk(path, topdown=False):
        for entry in (*dirs, *files):
            os.utime(Path(folder) / entry, (at, at), follow_symlinks=False)
    os.utime(path, (at, at))


def used(store, name: str, at: float) -> None:
    """Stamp ``name``'s last use at ``at``, as a call would have."""
    store.set(name, replace(store.get(name), used_at=at))


def stale(root: Path, name: str = "stale") -> Path:
    """A workspace folder holding one screenshot, untouched since ``T0``."""
    shots = root / "workspaces" / name / "screenshots"
    shots.mkdir(parents=True)
    (shots / "a.png").write_bytes(b"1")
    aged(root / "workspaces" / name, T0)
    return root / "workspaces" / name


def test_a_kept_workspace_past_the_ttl_is_dormant_and_an_unkept_one_stays_active(
    data_server, client
):
    ttl = data_server.store.ttl
    data_server.flows.save("kept", "login", FLOW)
    seated(data_server.store, "kept", history=visits("https://a.example.com/", now=T0))
    seated(data_server.store, "plain", history=visits("https://a.example.com/", now=T0))
    data_server.workspaces.clock = lambda: T0 + ttl + 1
    rows = by_key(client.get("/admin/workspaces").json())
    assert rows["kept"]["state"] == "dormant" and rows["kept"]["last_used"] == int(T0)
    assert rows["kept"]["kept_by"] == [{"kind": "flows", "count": 1, "until": None}]
    assert rows["plain"]["state"] == "active" and rows["plain"]["kept_by"] == []


def test_a_kept_workspace_with_no_record_is_listed_dormant(data_server, client):
    data_server.configs.save("cfg", "flows: {}\n")
    data_server.flows.write_file("filed", "a.pdf", b"1")
    rows = by_key(client.get("/admin/workspaces").json())
    assert rows["cfg"]["state"] == "dormant" and rows["cfg"]["last_used"] is None
    assert rows["cfg"]["kept"] is True and rows["filed"]["kept"] is False
    assert rows["filed"]["kept_by"] == [{"kind": "files", "count": 1, "until": None}]


def test_the_list_is_one_order_by_last_use_and_never_global(data_server, client):
    seated(data_server.store, "old", history=visits("https://a.example.com/", now=T0))
    seated(
        data_server.store, "new", history=visits("https://a.example.com/", now=T0 + 60)
    )
    data_server.configs.save("b-kept", "flows: {}\n")
    data_server.configs.save("a-kept", "flows: {}\n")
    data_server.flows.save("global", "shared", FLOW)
    data_server.workspaces.clock = lambda: T0 + 120
    assert keys(client.get("/admin/workspaces").json()) == [
        "new",
        "old",
        "a-kept",
        "b-kept",
    ]


def test_opening_a_dormant_workspace_makes_it_active(data_server, client):
    data_server.flows.save("kept", "login", FLOW)
    data_server.workspaces.clock = lambda: T0
    answer = client.post("/admin/workspaces/kept/open")
    assert answer.status_code == 200
    assert answer.json()["key"] == "kept" and answer.json()["state"] == "active"
    assert answer.json()["last_used"] == int(T0)
    assert data_server.store._data["kept"][0] == float("inf")


def test_opening_an_active_workspace_writes_nothing_and_a_dormant_one_is_stamped(
    data_server, client, tmp_path
):
    """WS-97: `/open` stamps only a dormant workspace, and buries only its own
    name, never another's stale folder."""
    store, now = data_server.store, T0 + TTL + 120
    folder = stale(tmp_path)
    for name in ("kept", "asleep"):
        data_server.flows.save(name, "login", FLOW)
    for name, at in (("plain", T0 + TTL), ("kept", T0 + TTL + 60), ("asleep", T0)):
        seated(store, name)
        used(store, name, at)
    data_server.workspaces.clock = lambda: now
    for name, at in (("plain", T0 + TTL), ("kept", T0 + TTL + 60)):
        answer = client.post(f"/admin/workspaces/{name}/open")
        assert answer.status_code == 200
        row = answer.json()
        assert (row["key"], row["state"], row["last_used"]) == (name, "active", int(at))
        assert store.get(name).used_at == at
    woke = client.post("/admin/workspaces/asleep/open").json()
    assert (woke["state"], woke["last_used"]) == ("active", int(now))
    assert store.get("asleep").used_at == now
    assert folder.exists()


def test_opening_refuses_global_an_unknown_name_and_no_credentials(data_server, client):
    refused = client.post("/admin/workspaces/global/open")
    assert refused.status_code == 400
    assert refused.json()["error"] == (
        "the shared library is not a workspace: there is nothing to open"
    )
    data_server.flows.save("kept", "login", FLOW)
    assert client.post("/admin/workspaces/%20kept/open").status_code == 400
    assert data_server.store.get(" kept") is None
    missing = client.post("/admin/workspaces/nobody/open")
    assert missing.status_code == 404
    assert "nothing keeps it" in missing.json()["error"]
    assert data_server.store.get("nobody") is None
    assert (
        TestClient(data_server.mcp.server.http_app())
        .post("/admin/workspaces/kept/open")
        .status_code
        == 401
    )


async def test_the_list_buries_a_stale_folder_nothing_keeps(
    data_server, tmp_path, caplog, monkeypatch
):
    """WS-57, WS-98: the broadcast's rebuild and the files tab's header leave
    the folder; the list GET buries it, even while the broadcast is fresh."""
    monkeypatch.setattr(admin, "POLL_SECONDS", 60.0)
    monkeypatch.setattr(admin, "FRESH_SECONDS", 60.0)
    monkeypatch.setattr(
        data_server.actions.grid, "status", lambda: {"value": {"nodes": []}}
    )
    folder = stale(tmp_path)
    seated(data_server.store, "plain")
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    caplog.set_level(logging.INFO)
    app = data_server.mcp.server.http_app()
    stop, sink = asyncio.Event(), []
    task = asyncio.create_task(_listen(app, sink, stop))
    try:
        await _until(lambda: len(sink) == 1, "the first broadcast")
        assert folder.exists()
        await _request(app, "GET", "/admin/workspaces/plain/files")
        assert folder.exists()
        assert "stale" not in keys(await _request(app, "GET", "/admin/workspaces"))
    finally:
        await _close(stop, [task])
    assert not folder.exists()
    assert not list((tmp_path / "workspaces").glob(".gone-*"))
    assert "workspace stale: gone, its folder was deleted" in caplog.text


def test_a_store_outage_buries_nothing_and_the_list_still_answers(
    data_server, client, tmp_path, monkeypatch
):
    """The list GET buries nothing while the store cannot say what it holds,
    and answers the empty, partial list it did before the sweep moved there."""
    folder = stale(tmp_path)

    def down(*_args):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(data_server.store, "records", down)
    monkeypatch.setattr(data_server.store, "get_many", down)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    answer = client.get("/admin/workspaces")
    assert answer.status_code == 200 and answer.json()["workspaces"] == []
    assert folder.exists()


def test_no_admin_view_clear_save_or_end_is_a_use(data_server, client):
    """Only a call is a use (WS-95): an admin's look, clear, save, End or End
    all moves no row on the list, and an End slides no workspace's expiry."""
    store = data_server.store
    store._clock = clock = Clock(T0 + 120)
    data_server.workspaces.clock = clock
    ended = []
    data_server.actions.end_browser = ended.append
    data_server.flows.save("kept", "login", FLOW)
    seated(store, "kept", session_id="g1", history=visits("https://a.example.com/", T0))
    seated(
        store,
        "plain",
        session_id="g2",
        history=visits("https://a.example.com/", T0 + 60),
    )
    seated(store, "plain", "tester", session_id="g3")
    used(store, "kept", T0)
    used(store, "plain", T0 + 60)
    steps = [
        ("GET", "/admin/workspaces", None),
        ("GET", "/admin/workspaces/kept/files", None),
        ("DELETE", "/admin/workspaces/plain/history", None),
        ("DELETE", "/admin/workspaces/plain/site-data?session=default", None),
        ("PUT", "/admin/workspaces/kept/config", {"text": "flows: {}\n"}),
        ("DELETE", "/admin/workspaces/plain/session?session=default", None),
        ("POST", "/admin/workspaces/plain/end-all", None),
    ]
    for method, path, body in steps:
        clock.now += 60
        expiry = store._data["plain"][0]
        assert client.request(method, path, json=body).status_code == 200, path
        rows = client.get("/admin/workspaces").json()["workspaces"]
        assert [(r["key"], r["last_used"]) for r in rows] == [
            ("plain", int(T0 + 60)),
            ("kept", int(T0)),
        ], path
        assert (store.get("kept").used_at, store.get("plain").used_at) == (
            T0,
            T0 + 60,
        ), path
        if path.endswith(("session=default", "end-all")):
            assert store._data["plain"][0] == expiry, path
    assert ended == ["g2", "g3"]


def test_a_folder_touched_within_the_ttl_is_never_buried(data_server, tmp_path):
    folder = stale(tmp_path, "owed")
    pending = folder / "recordings" / ".pending"
    pending.mkdir(parents=True)
    note = pending / "0123abcd-4567.json"
    note.write_text("{}")
    ttl = data_server.store.ttl
    aged(folder, T0)
    os.utime(note, (T0 + ttl, T0 + ttl))
    data_server.workspaces.clock = lambda: T0 + ttl + 1
    assert data_server.workspaces.bury("owed") is False
    assert (tmp_path / "workspaces" / "owed" / "recordings" / ".pending").is_dir()


def test_bury_stops_for_a_keeper_a_live_record_global_and_an_invalid_name(
    data_server, tmp_path
):
    data_server.flows.save("kept", "login", FLOW)
    aged(tmp_path / "workspaces" / "kept", T0)
    seated(data_server.store, "live")
    stale(tmp_path, "live")
    data_server.flows.save("global", "shared", FLOW)
    aged(tmp_path / "workspaces" / "global", T0)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    for name in ("kept", "live", "global", ".x", "a/b"):
        assert data_server.workspaces.bury(name) is False
    assert all(
        (tmp_path / "workspaces" / n).exists() for n in ("kept", "live", "global")
    )


def test_bury_forgets_the_leftover_records(data_server, tmp_path):
    data_server.store.upsert("stale/x", lambda r: Session())
    stale(tmp_path)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    assert data_server.workspaces.bury("stale") is True
    assert data_server.store.get("stale/x") is None


def test_bury_forgets_before_it_renames_the_folder(data_server, tmp_path):
    folder = stale(tmp_path)
    forget, seen = data_server.workspaces.forget, []

    def recorded(name):
        seen.append(folder.exists())
        forget(name)

    data_server.workspaces.forget = recorded
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    assert data_server.workspaces.bury("stale") is True
    assert seen == [True]
    assert not folder.exists()


def test_a_bury_that_buries_nothing_forgets_nothing(data_server):
    data_server.store.upsert("new/x", lambda r: Session())
    assert data_server.workspaces.bury("new") is False
    assert data_server.store.get("new/x") is not None


def test_an_open_buries_the_old_folder_before_its_new_record(data_server, tmp_path):
    stale(tmp_path)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    data_server.workspaces.session_of(Caller("stale", "admin"), opening=True)
    assert data_server.store.get("stale") is not None
    assert not (tmp_path / "workspaces" / "stale" / "screenshots").exists()


def test_a_trash_folder_is_never_listed_and_the_next_bury_removes_it(
    data_server, client, tmp_path
):
    (tmp_path / "workspaces" / ".gone-0123abcd" / "screenshots").mkdir(parents=True)
    assert data_server.flows.workspaces() == []
    stale(tmp_path)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    assert ".gone-0123abcd" not in keys(client.get("/admin/workspaces").json())
    assert not (tmp_path / "workspaces" / ".gone-0123abcd").exists()


def test_bury_never_follows_a_linked_folder(data_server, tmp_path):
    outside = tmp_path / "outside"
    (outside / "screenshots").mkdir(parents=True)
    (outside / "screenshots" / "a.png").write_bytes(b"1")
    aged(outside, T0)
    (tmp_path / "workspaces").mkdir(exist_ok=True)
    (tmp_path / "workspaces" / "linked").symlink_to(outside, target_is_directory=True)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    assert data_server.workspaces.bury("linked") is False
    assert (outside / "screenshots" / "a.png").exists()
