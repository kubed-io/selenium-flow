"""The admin's temp secret routes: add, delete and move, and the two listings."""

import json
import logging

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.temp_secrets import parse

from .conftest import TOKEN

pytestmark = pytest.mark.unit
AUTH = {"Authorization": f"Bearer {TOKEN}"}
A = "https://app.example.com"
BODY = {"name": "app", "keys": {"password": "hunter2-value"}, "allowed_urls": [A]}


def scoped(listed):
    return [(s["name"], s["scope"]) for s in listed["secrets"]]


@pytest.fixture
def client(tmp_path):
    """`demo` in `secrets.dirs`, and workspace `m` mapping `mapped`."""
    demo = tmp_path / "secrets" / "demo"
    demo.mkdir(parents=True)
    (demo / "password").write_text("p")
    (demo / "_allowed_urls").write_text(A)
    data = tmp_path / "flows"
    (data / "workspaces" / "m").mkdir(parents=True)
    (data / "workspaces" / "m" / "workspace.yaml").write_text(
        json.dumps(
            {
                "secrets": {
                    "entries": {
                        "mapped": {"allowed_urls": [A], "keys": {"k": {"env": "K"}}},
                    }
                }
            }
        )
    )
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(data)},
            "secrets": {"dirs": str(tmp_path / "secrets")},
        }
    )
    return TestClient(server.mcp.server.http_app()), server


def test_an_added_workspace_secret_is_its_agents_at_once_and_no_one_elses(client):
    http, _ = client
    resp = http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    assert resp.status_code == 201 and "hunter2-value" not in resp.text
    body = resp.json()
    assert (body["added"], body["scope"], body["workspace"]) == (True, "workspace", "a")
    assert body["entry"]["temp"] is True and body["entry"]["ttl"] == 86400
    mine = http.get("/secrets", headers={**AUTH, "Sf-Workspace": "a"}).json()
    theirs = http.get("/secrets", headers={**AUTH, "Sf-Workspace": "b"}).json()
    assert ("app", "workspace") in scoped(mine)
    assert all(s["name"] != "app" for s in theirs["secrets"])


def test_a_global_add_is_in_every_workspaces_listing(client):
    http, _ = client
    assert http.post("/admin/secrets", headers=AUTH, json=BODY).status_code == 201
    listed = http.get("/secrets", headers={**AUTH, "Sf-Workspace": "b"}).json()
    assert ("app", "global") in scoped(listed)


@pytest.mark.parametrize(
    ("path", "name", "holder"),
    [
        ("/admin/secrets", "demo", "a secret in secrets.dirs"),
        ("/admin/workspaces/a/secrets", "demo", "a secret in secrets.dirs"),
        (
            "/admin/workspaces/m/secrets",
            "mapped",
            "a secret this workspace maps in its workspace.yaml",
        ),
    ],
)
def test_a_name_another_secret_holds_is_a_409_naming_it(client, path, name, holder):
    http, _ = client
    resp = http.post(path, headers=AUTH, json={**BODY, "name": name})
    assert resp.status_code == 409
    assert (
        resp.json()["error"]
        == f"{holder} is named `{name}`: add this one under another name"
    )


def test_a_second_add_or_a_workspace_add_under_a_global_temp_name_is_a_409(client):
    http, _ = client
    http.post("/admin/secrets", headers=AUTH, json=BODY)
    assert http.post("/admin/secrets", headers=AUTH, json=BODY).status_code == 409
    resp = http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    assert resp.status_code == 409 and "a global temp secret" in resp.json()["error"]


def test_a_bad_body_is_a_400_that_quotes_no_value(client):
    http, _ = client
    resp = http.post(
        "/admin/secrets",
        headers=AUTH,
        json={**BODY, "allowed_urls": ["https://u:hunter2-value@app.example.com/x"]},
    )
    assert resp.status_code == 400 and "hunter2-value" not in resp.text


@pytest.mark.parametrize(
    "path, body",
    [
        ("/admin/workspaces/global/secrets", BODY),
        ("/admin/workspaces/global/secrets/app/move", {"to": "global"}),
    ],
)
def test_global_is_not_a_workspace_here(client, path, body):
    http, _ = client
    resp = http.post(path, headers=AUTH, json=body)
    assert resp.status_code == 400
    assert resp.json()["error"] == (
        "`global` is not a workspace: add a global temp secret with POST /admin/secrets"
    )


def test_a_delete_answers_404_unknown_and_409_mapped(client):
    http, _ = client
    assert http.delete("/admin/secrets/nope", headers=AUTH).status_code == 404
    resp = http.delete("/admin/secrets/demo", headers=AUTH)
    assert resp.status_code == 409 and resp.json()["error"] == (
        "a secret in secrets.dirs is named `demo`: change it where it is defined"
    )
    http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    assert http.delete("/admin/workspaces/a/secrets/app", headers=AUTH).json() == {
        "deleted": True,
        "scope": "workspace",
        "workspace": "a",
        "name": "app",
    }


def test_a_shadowed_temp_secret_can_be_deleted(client):
    http, server = client
    server.temp_secrets.add("global", parse({**BODY, "name": "demo"}))
    assert http.delete("/admin/secrets/demo", headers=AUTH).json() == {
        "deleted": True,
        "scope": "global",
        "name": "demo",
    }
    listed = http.get("/admin/secrets", headers=AUTH).json()["secrets"]
    assert not any(s.get("temp") for s in listed)


def test_a_move_to_global_keeps_it_and_answers_moved(client):
    http, _ = client
    http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    resp = http.post(
        "/admin/workspaces/a/secrets/app/move", headers=AUTH, json={"to": "global"}
    )
    assert resp.json() == {
        "moved": True,
        "from": "a",
        "workspace": "global",
        "name": "app",
    }
    listed = http.get("/secrets", headers={**AUTH, "Sf-Workspace": "b"}).json()
    assert ("app", "global") in scoped(listed)


def test_a_move_elsewhere_onto_a_held_name_or_of_nothing_is_refused(client):
    http, _ = client
    http.post("/admin/workspaces/a/secrets", headers=AUTH, json={**BODY, "name": "x"})
    move = "/admin/workspaces/a/secrets/{}/move"
    assert (
        http.post(move.format("x"), headers=AUTH, json={"to": "b"}).status_code == 400
    )
    assert (
        http.post(move.format("nope"), headers=AUTH, json={"to": "global"}).status_code
        == 404
    )
    http.post("/admin/secrets", headers=AUTH, json={**BODY, "name": "x"})
    resp = http.post(move.format("x"), headers=AUTH, json={"to": "global"})
    assert resp.status_code == 409 and resp.json()["error"] == (
        "a global temp secret is named `x`: it cannot move to global under that name"
    )


def test_the_listings_carry_the_flag_and_each_workspaces_own_enabled(tmp_path):
    server = SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
    )
    http = TestClient(server.mcp.server.http_app())
    flag = {"engine": "memory", "encrypted": False, "warn_plaintext": False}
    before = http.get("/admin/workspaces/a/secrets", headers=AUTH).json()
    assert (before["enabled"], before["temp"]) == (False, flag)
    http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    assert (
        http.get("/admin/workspaces/a/secrets", headers=AUTH).json()["enabled"] is True
    )
    assert (
        http.get("/admin/workspaces/b/secrets", headers=AUTH).json()["enabled"] is False
    )
    whole = http.get("/admin/secrets", headers=AUTH).json()
    assert whole["enabled"] is True and whole["temp"] == flag
    assert [(s["name"], s.get("workspace")) for s in whole["secrets"]] == [("app", "a")]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/admin/secrets"),
        ("DELETE", "/admin/secrets/app"),
        ("POST", "/admin/workspaces/a/secrets"),
        ("DELETE", "/admin/workspaces/a/secrets/app"),
        ("POST", "/admin/workspaces/a/secrets/app/move"),
    ],
)
def test_each_write_needs_the_admin_door(client, method, path):
    http, _ = client
    assert http.request(method, path, json=BODY).status_code == 401


def test_no_request_body_is_logged(client, caplog):
    caplog.set_level(logging.DEBUG)
    http, _ = client
    http.post("/admin/workspaces/a/secrets", headers=AUTH, json=BODY)
    http.post("/admin/secrets", headers=AUTH, json={**BODY, "keys": {"p": 42}})
    assert "hunter2-value" not in caplog.text and "app" in caplog.text
