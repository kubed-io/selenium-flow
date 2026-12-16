"""A workspace's state, last use and keepers on the admin list, and the admin's
open (WS-95, WS-96, WS-97)."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.workspace.store import Workspace

from .conftest import TOKEN
from .fakes import seated

T0 = 1_790_800_000.0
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
    assert client.post("/admin/workspaces/global/open").status_code == 400
    missing = client.post("/admin/workspaces/nobody/open")
    assert missing.status_code == 404
    assert "nothing keeps it" in missing.json()["error"]
    assert data_server.store.get("nobody") is None
    assert TestClient(data_server.mcp.server.http_app()).post(
        "/admin/workspaces/kept/open").status_code == 401
