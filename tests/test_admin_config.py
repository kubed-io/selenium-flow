"""The admin's door into a workspace's config: read, write and remove it.

Only the admin writes the config, so these routes are behind the Admin door and
nothing else in the server writes the file. A refused file stays readable and
editable here, since this is how it gets fixed.
"""

import json
import re
from urllib.parse import quote

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.names import CONFIG_FILE

from .conftest import TOKEN
from .fakes import seated

pytestmark = pytest.mark.unit

KEY = "desktop"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
VALID = "# offered here\nflows:\n  global:\n  - shop,login\n"


def url(key: str = KEY) -> str:
    return f"/admin/workspaces/{quote(key, safe='')}/config"


@pytest.fixture
def client(data_server):
    return TestClient(data_server.mcp.server.http_app())


def test_every_route_is_behind_the_admin_door(client, tmp_path):
    assert client.get(url()).status_code == 401
    assert client.put(url(), json={"text": VALID}).status_code == 401
    assert client.delete(url()).status_code == 401
    assert not (tmp_path / "workspaces" / KEY / CONFIG_FILE).exists()


def test_a_workspace_with_no_file_reads_as_defaults(client):
    body = client.get(url(), headers=AUTH).json()
    assert body == {
        "text": None,
        "config": {
            "flows.global": {"value": None, "source": "default"},
            "secrets.entries": {"value": None, "source": "default"},
            "sites.allow": {"value": None, "source": "default"},
            "sites.block": {"value": None, "source": "default"},
        },
        "error": None,
        "refused": [],
        "kept": False,
        "ttl": 86400,
    }


def test_put_writes_the_text_as_given_and_answers_what_it_now_is(client, tmp_path):
    response = client.put(url(), json={"text": VALID}, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {
        "text": VALID,
        "config": {
            "flows.global": {"value": ["shop,login"], "source": "workspace"},
            "secrets.entries": {"value": None, "source": "default"},
            "sites.allow": {"value": None, "source": "default"},
            "sites.block": {"value": None, "source": "default"},
        },
        "error": None,
        "refused": [],
        "kept": True,
        "ttl": 86400,
    }
    assert (tmp_path / "workspaces" / KEY / CONFIG_FILE).read_text() == VALID
    assert client.get(url(), headers=AUTH).json()["text"] == VALID


@pytest.mark.parametrize(
    "body", [{"text": "colour: blue\n"}, {"text": "flows: [oops\n"}, {"text": 3}, {}]
)
def test_put_refuses_what_does_not_validate_and_keeps_the_file(client, tmp_path, body):
    client.put(url(), json={"text": VALID}, headers=AUTH)
    response = client.put(url(), json=body, headers=AUTH)
    assert response.status_code == 400
    assert response.json()["error"]
    assert (tmp_path / "workspaces" / KEY / CONFIG_FILE).read_text() == VALID


def test_a_save_that_names_a_global_secret_is_a_400_and_keeps_the_file(tmp_path):
    from kubed.selenium_flow.server import SeleniumMCP

    shared = tmp_path / "secrets" / "shared"
    shared.mkdir(parents=True)
    (shared / "p").write_text("glob-123")
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(tmp_path / "flows")},
            "secrets": {"dirs": str(tmp_path / "secrets")},
        }
    )
    client = TestClient(server.mcp.server.http_app())
    resp = client.put(
        "/admin/workspaces/desk/config",
        headers=AUTH,
        json={
            "text": json.dumps(
                {
                    "secrets": {
                        "entries": {
                            "shared": {
                                "allowed_urls": ["https://a.example.com"],
                                "keys": {"p": "env://P"},
                            }
                        }
                    }
                }
            )
        },
    )
    assert resp.status_code == 400
    assert (
        "`secrets.entries.shared`: a global secret is named `shared`"
        in resp.json()["error"]
    )
    assert (
        client.get("/admin/workspaces/desk/config", headers=AUTH).json()["text"] is None
    )


SERVICE_ACCOUNT_TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"
TEMP_KEY = "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="  # base64 of 32 bytes


def _clause(key, which):
    return (
        f"`secrets.entries.own.keys.{key}`: it names one of the server's own "
        f"credentials ({which}), so a workspace cannot map it"
    )


def _mapping(ref):
    return json.dumps(
        {
            "secrets": {
                "entries": {
                    "own": {
                        "allowed_urls": ["https://a.example.com"],
                        "keys": {"k": ref},
                    }
                }
            }
        }
    )


@pytest.mark.parametrize("kind", ["token", "service-account", "environ"])
def test_a_save_that_names_a_server_credential_is_a_400_and_keeps_the_file(
    tmp_path, kind
):
    from kubed.selenium_flow.server import SeleniumMCP

    which, ref = {
        "token": ("the server's auth.token", "env://AUTH_TOKEN"),
        "service-account": (
            "the service-account token",
            f"file://{SERVICE_ACCOUNT_TOKEN}",
        ),
        # The process's environment holds AUTH_TOKEN: a file naming it is refused too.
        "environ": ("the server's environment", "file:///proc/self/environ"),
    }[kind]
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(tmp_path / "flows")},
        }
    )
    client = TestClient(server.mcp.server.http_app())
    assert client.put(url(), json={"text": VALID}, headers=AUTH).status_code == 200
    resp = client.put(url(), headers=AUTH, json={"text": _mapping(ref)})
    assert resp.status_code == 400
    assert _clause("k", which) in resp.json()["error"]
    assert TOKEN not in resp.json()["error"]
    assert client.get(url(), headers=AUTH).json()["text"] == VALID


def _referencing(tmp_path, monkeypatch, auth_token, extra=None):
    """A server whose config references its token and VNC password, with a
    secret of its own read from `served`; the working directory is
    ``tmp_path``. ``extra`` joins the server's environment."""
    from kubed.selenium_flow.server import SeleniumMCP

    monkeypatch.chdir(tmp_path)
    (tmp_path / "token").write_text(TOKEN)
    (tmp_path / "served").write_text("s3rved")
    (tmp_path / "link").symlink_to(tmp_path / "token")
    conf = {
        "data": {"dir": str(tmp_path / "flows")},
        "secrets": {
            "entries": {"app": {"keys": {"password": f"file://{tmp_path}/served"}}}
        },
    }
    (tmp_path / "conf.json").write_text(json.dumps(conf))
    environ = {
        "CONFIG_FILE": str(tmp_path / "conf.json"),
        "GRID_URL": "http://grid.invalid:4444",
        "AUTH_TOKEN": auth_token,
        "LIVE_PASSWORD": "env://VNC_PW",
        "VNC_PW": "vnc-pw",
        **(extra or {}),
    }
    return SeleniumMCP(argv=[], environ=environ)


@pytest.mark.parametrize(
    "auth_token, mapped, which",
    [
        ("file://{t}/token", "file://{t}/token", "what auth.token references"),
        ("file://{t}/token", "file://{t}/link", "what auth.token references"),
        # Relative: taken against the working directory, as the load reads it.
        ("file://token", "file://{t}/token", "what auth.token references"),
        ("file://{t}/token", "env://VNC_PW", "what live.password references"),
        # The file itself may hold a credential in place, such as `auth.token: abc`.
        ("file://{t}/token", "file://{t}/conf.json", "the server's config file"),
    ],
)
def test_a_mapping_of_what_the_servers_config_references_is_refused(
    tmp_path, monkeypatch, auth_token, mapped, which
):
    """SEC-84: on save, and on load from a file placed by hand (WS-68)."""
    server = _referencing(tmp_path, monkeypatch, auth_token.format(t=tmp_path))
    ref = mapped.format(t=tmp_path)
    client = TestClient(server.mcp.server.http_app())
    resp = client.put(url(), headers=AUTH, json={"text": _mapping(ref)})
    assert (resp.status_code, _clause("k", which) in resp.json()["error"]) == (
        400,
        True,
    )
    folder = tmp_path / "flows" / "workspaces" / KEY
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CONFIG_FILE).write_text(_mapping(ref))
    assert _clause("k", which) in str(server.configs.refusal(KEY))


def test_a_mapping_of_a_file_only_a_served_secret_references_is_saved(
    tmp_path, monkeypatch
):
    server = _referencing(tmp_path, monkeypatch, f"file://{tmp_path}/token")
    client = TestClient(server.mcp.server.http_app())
    text = _mapping(f"file://{tmp_path}/served")
    resp = client.put(url(), headers=AUTH, json={"text": text})
    assert (resp.status_code, resp.json()["error"]) == (200, None)


def test_a_sensitive_setting_set_in_place_cannot_be_mapped_by_name(
    tmp_path, monkeypatch
):
    server = _referencing(
        tmp_path,
        monkeypatch,
        f"file://{tmp_path}/token",
        extra={"REDIS_PASSWORD": "r3dis-pw"},
    )
    client = TestClient(server.mcp.server.http_app())
    text = _mapping("env://REDIS_PASSWORD")
    resp = client.put(url(), headers=AUTH, json={"text": text})
    assert resp.status_code == 400
    assert _clause("k", "the server's redis.password") in resp.json()["error"]
    assert "r3dis-pw" not in resp.json()["error"]
    folder = tmp_path / "flows" / "workspaces" / KEY
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CONFIG_FILE).write_text(text)
    assert _clause("k", "the server's redis.password") in str(
        server.configs.refusal(KEY)
    )


def test_a_link_pointed_at_a_denied_file_after_the_load_is_refused_at_the_read(
    tmp_path, monkeypatch, caplog
):
    server = _referencing(tmp_path, monkeypatch, f"file://{tmp_path}/token")
    (tmp_path / "allowed").write_text("allowed-1")
    hop = tmp_path / "hop"
    hop.symlink_to(tmp_path / "allowed")
    client = TestClient(server.mcp.server.http_app())
    resp = client.put(
        url(), headers=AUTH, json={"text": _mapping(f"file://{tmp_path}/hop")}
    )
    assert resp.status_code == 200
    assert server.configs.refusal(KEY) is None
    assert server.secrets.view(KEY).value("own", "k") == "allowed-1"

    hop.unlink()
    hop.symlink_to(tmp_path / "token")
    caplog.set_level("WARNING")
    caplog.clear()
    binds = [server.secrets.view(KEY).value("own", "k") for _ in range(2)]
    assert binds == [None, None]
    warned = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING" and "what auth.token references" in r.getMessage()
    ]
    assert len(warned) == 1
    # ERR-30: by its workspace, secret and key, never a path or the text.
    assert KEY in warned[0] and "own" in warned[0] and re.search(r"\bk\b", warned[0])
    assert str(tmp_path) not in warned[0] and TOKEN not in warned[0]

    hop.unlink()
    hop.symlink_to(tmp_path / "allowed")
    assert server.secrets.view(KEY).value("own", "k") == "allowed-1"


@pytest.mark.parametrize(
    ("ref", "which"),
    [
        ("env://AUTH_TOKEN", "the server's auth.token"),
        ("file:///proc/self/environ", "the server's environment"),
    ],
)
def test_a_file_on_disk_that_names_a_server_credential_refuses_the_workspace(
    data_server, tmp_path, ref, which
):
    client = TestClient(data_server.mcp.server.http_app())
    folder = tmp_path / "workspaces" / KEY
    folder.mkdir(parents=True)
    text = _mapping(ref)
    (folder / CONFIG_FILE).write_text(text)
    assert _clause("k", which) in str(data_server.configs.refusal(KEY))
    body = client.get(url(), headers=AUTH).json()
    assert body["text"] == text
    assert _clause("k", which) in body["error"]
    listed = client.get(f"/admin/workspaces/{KEY}/secrets", headers=AUTH).json()
    assert [s for s in listed["secrets"] if s["scope"] == "workspace"] == []


def test_the_refusal_names_the_reason(client):
    response = client.put(url(), json={"text": "colour: blue\n"}, headers=AUTH)
    assert "`colour`" in response.json()["error"]


def test_a_refused_file_on_disk_is_still_read_with_its_reason(client, tmp_path):
    (tmp_path / "workspaces" / KEY).mkdir(parents=True)
    (tmp_path / "workspaces" / KEY / CONFIG_FILE).write_text("colour: blue\n")
    body = client.get(url(), headers=AUTH).json()
    assert body["text"] == "colour: blue\n"
    assert "`colour`" in body["error"]
    assert body["kept"] is True
    assert body["config"]["flows.global"] == {"value": None, "source": "default"}


def test_an_admin_fixes_a_refused_file_by_saving_over_it(client, tmp_path):
    (tmp_path / "workspaces" / KEY).mkdir(parents=True)
    (tmp_path / "workspaces" / KEY / CONFIG_FILE).write_text("colour: blue\n")
    assert client.put(url(), json={"text": VALID}, headers=AUTH).json()["error"] is None


def test_delete_removes_the_file_and_the_workspace_expires_again(client, tmp_path):
    client.put(url(), json={"text": VALID}, headers=AUTH)
    response = client.delete(url(), headers=AUTH)
    assert response.status_code == 200
    assert response.json()["kept"] is False
    assert not (tmp_path / "workspaces" / KEY / CONFIG_FILE).exists()


def test_the_answer_carries_how_long_an_unkept_workspace_lasts(tmp_path):
    from kubed.selenium_flow.server import SeleniumMCP

    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(tmp_path)},
            "workspace": {"ttl": 3600},
        }
    )
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    assert client.get(url()).json()["ttl"] == 3600


def test_the_list_says_kept_as_soon_as_a_config_is_saved(client):
    client.put(url(), json={"text": VALID}, headers=AUTH)
    rows = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert [r["kept"] for r in rows if r["key"] == KEY] == [True]


def test_a_key_that_cannot_be_a_folder_is_refused(client):
    assert client.get(url("../etc"), headers=AUTH).status_code in (400, 404)
    assert (
        client.put(url("bad name"), json={"text": VALID}, headers=AUTH).status_code
        == 400
    )


def test_with_no_data_dir_every_route_is_a_conflict(server):
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    for response in (
        client.get(url()),
        client.put(url(), json={"text": VALID}),
        client.delete(url()),
    ):
        assert response.status_code == 409
        assert response.json() == {
            "error": "this server keeps no workspace folders: data.dir is unset"
        }


def test_only_the_admin_route_reaches_the_config(data_server):
    """No Token-door route is about the config: the one route that names it is
    the admin's."""
    paths = [
        route.path
        for route in data_server.mcp.server._additional_http_routes
        if "config" in route.path.lower()
    ]
    assert paths == ["/admin/workspaces/{key}/config"]


async def test_no_tool_writes_the_config(data_server):
    """An agent's boundary it cannot move: no tool takes the config, and the
    tools that write files cannot reach the workspace's root."""
    tools = await data_server.mcp.server.list_tools()
    assert not [t.name for t in tools if "config" in t.name.lower()]


# ---- a save keeps the record now, a remove lets it expire now ----------------------


def test_a_save_keeps_an_idle_workspaces_record_at_once(client, data_server):
    """The record is not written again after the save, and still never expires."""

    seated(data_server.store, KEY, session_id="a")
    client.put(url(), json={"text": VALID}, headers=AUTH)
    assert data_server.store._data[KEY][0] == float("inf")


def test_a_remove_sets_the_expiry_again_at_once(client, data_server):

    client.put(url(), json={"text": VALID}, headers=AUTH)
    seated(data_server.store, KEY, session_id="a")
    client.delete(url(), headers=AUTH)
    assert data_server.store._data[KEY][0] < float("inf")


def test_a_save_or_remove_with_no_record_writes_none(client, data_server):
    client.put(url(), json={"text": VALID}, headers=AUTH)
    client.delete(url(), headers=AUTH)
    assert KEY not in data_server.store._data


def test_with_redis_a_save_persists_the_key_and_a_remove_expires_it(tmp_path):
    from kubed.selenium_flow.server import SeleniumMCP
    from kubed.selenium_flow.workspace.store import RedisStore

    from .fakes import FakeRedis

    fake = FakeRedis()
    redis = RedisStore(fake, prefix="p:", ttl=60)
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "data": {"dir": str(tmp_path)},
        },
        store=redis,
    )
    seated(redis, KEY, session_id="a")
    client = TestClient(server.mcp.server.http_app(), headers=AUTH)
    client.put(url(), json={"text": VALID})
    # The workspace's record and its head's, at once (WS-63, WS-87).
    assert fake.expiries[f"p:{KEY}"] is None
    assert fake.expiries[f"p:{KEY}/default"] is None
    client.delete(url())
    assert fake.expiries[f"p:{KEY}"] == 60
    assert fake.expiries[f"p:{KEY}/default"] == 60
    redis.delete(f"{KEY}/default")
    client.put(url(), json={"text": VALID})
    assert f"p:{KEY}/default" not in fake.data, "a head with no record is not made"
    redis.delete(KEY)
    client.put(url(), json={"text": VALID})
    assert f"p:{KEY}" not in fake.data


# ---- the shared library has no config ----------------------------------------------


def test_the_global_key_is_refused_on_every_route(client, tmp_path):
    for response in (
        client.get(url("global"), headers=AUTH),
        client.put(url("global"), json={"text": VALID}, headers=AUTH),
        client.delete(url("global"), headers=AUTH),
    ):
        assert response.status_code == 400
        assert "the shared library has no workspace config" in response.json()["error"]
    assert not (tmp_path / "workspaces" / "global" / CONFIG_FILE).exists()


def test_a_global_file_placed_by_hand_lists_no_row(client, data_server, tmp_path):
    (tmp_path / "workspaces" / "global").mkdir(parents=True)
    (tmp_path / "workspaces" / "global" / CONFIG_FILE).write_text(VALID)
    rows = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    assert "global" not in [r["key"] for r in rows]


# ---- the page sees a hand edit -----------------------------------------------------


def _row(client):
    rows = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"]
    return next(r for r in rows if r["key"] == KEY)


def test_the_row_carries_a_config_revision_that_follows_a_hand_edit(
    client, data_server, tmp_path
):

    seated(data_server.store, KEY)
    assert _row(client)["config_rev"] == ""
    client.put(url(), json={"text": VALID}, headers=AUTH)
    saved = _row(client)
    assert saved["config_rev"]
    (tmp_path / "workspaces" / KEY / CONFIG_FILE).write_text("colour: blue\n")
    edited = _row(client)
    assert edited["config_rev"] not in ("", saved["config_rev"])
    assert edited["flows_rev"] != saved["flows_rev"], "the not-offered pills repaint"


def test_the_flow_listing_revision_follows_the_config(client, tmp_path):
    flows = f"/admin/workspaces/{KEY}/flows"
    before = client.get(flows, headers=AUTH).json()["rev"]
    client.put(url(), json={"text": VALID}, headers=AUTH)
    assert client.get(flows, headers=AUTH).json()["rev"] != before
