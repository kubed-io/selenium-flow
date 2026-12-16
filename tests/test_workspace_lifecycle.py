"""A workspace's state, last use and keepers on the admin list, the admin's
open, and a workspace nothing keeps leaving no trace (WS-95 to WS-98)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.workspace.store import Session, Workspace
from kubed.selenium_flow.workspace.workspaces import Caller

from .conftest import TOKEN
from .fakes import seated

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
    seated(data_server.store, "new", history=visits("https://a.example.com/", now=T0 + 60))
    data_server.configs.save("b-kept", "flows: {}\n")
    data_server.configs.save("a-kept", "flows: {}\n")
    data_server.flows.save("global", "shared", FLOW)
    data_server.workspaces.clock = lambda: T0 + 120
    assert keys(client.get("/admin/workspaces").json()) == [
        "new", "old", "a-kept", "b-kept",
    ]


def test_opening_a_dormant_workspace_makes_it_active(data_server, client):
    data_server.flows.save("kept", "login", FLOW)
    data_server.workspaces.clock = lambda: T0
    answer = client.post("/admin/workspaces/kept/open")
    assert answer.status_code == 200
    assert answer.json()["key"] == "kept" and answer.json()["state"] == "active"
    assert answer.json()["last_used"] == int(T0)
    assert data_server.store._data["kept"][0] == float("inf")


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
    assert TestClient(data_server.mcp.server.http_app()).post(
        "/admin/workspaces/kept/open").status_code == 401


def test_the_list_buries_a_stale_folder_nothing_keeps(
    data_server, client, tmp_path, caplog
):
    stale(tmp_path)
    data_server.workspaces.clock = lambda: T0 + TTL + 1
    caplog.set_level(logging.INFO)
    assert "stale" not in keys(client.get("/admin/workspaces").json())
    assert not (tmp_path / "workspaces" / "stale").exists()
    assert not list((tmp_path / "workspaces").glob(".gone-*"))
    assert "workspace stale: gone, its folder was deleted" in caplog.text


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
