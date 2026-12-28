"""A flow the workspace's sites lists keep out is marked in every listing that
names it (FLOW-60).

A real server over a `workspace.yaml` and flows on disk, read from each address a
flow is listed at: one that forgets the rule, or keeps a mark too long, shows.
"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.names import CONFIG_FILE, GLOBAL_WORKSPACE

from .conftest import NAMED, OTHER, TOKEN, over_http
from .fakes import request

pytestmark = pytest.mark.unit

META = "io.kubed.selenium-flow/unreachable"
PHRASE = "Can't be reached here."
ALLOW = "sites:\n  allow: [example.com]\n"


def configure(tmp_path, text: str, workspace: str = NAMED) -> None:
    folder = tmp_path / "workspaces" / workspace
    folder.mkdir(parents=True, exist_ok=True)
    (folder / CONFIG_FILE).write_text(text)


def save(server, library: str, name: str, sites=None, description="") -> None:
    document = {
        "description": description,
        "steps": [{"tool": "navigate", "args": {"url": "https://example.com/"}}],
    }
    if sites is not None:
        document["sites"] = sites
    server.flows.save(library, name, document)


@pytest.fixture
def library(data_server):
    """One flow off the lists and two on them, and a shared one off them."""
    save(data_server, NAMED, "away", ["other.example"], "Go away.")
    save(data_server, NAMED, "here", ["other.example", "example.com"])
    save(data_server, NAMED, "anywhere")
    save(data_server, GLOBAL_WORKSPACE, "shared-away", ["other.example"], "For all.")
    return data_server


def get(server, path: str, workspace: str | None = NAMED) -> dict:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if workspace is not None:
        headers["Sf-Workspace"] = workspace
    http = TestClient(server.mcp.server.http_app(), headers=headers)
    answered = http.get(path)
    assert answered.status_code == 200, answered.text
    return answered.json()


def admin(server, workspace: str = NAMED) -> dict:
    return get(server, f"/admin/workspaces/{workspace}/flows", None)


def marks(listing: dict) -> dict:
    """Each listed flow's mark, or "absent": the key is never `false`."""
    return {f["name"]: f.get("unreachable", "absent") for f in listing["flows"]}


MARKED = {
    "away": True,
    "shared-away": True,
    "here": "absent",
    "anywhere": "absent",
}


async def test_every_listing_marks_a_flow_the_lists_keep_out(library, tmp_path):
    configure(tmp_path, ALLOW)
    assert marks(get(library, "/flows")) == MARKED
    assert marks(admin(library)) == MARKED

    async with over_http(library, None, {"workspace": NAMED}) as client:
        shown = await client.call_tool("show", {"uri": "flow://flows"})
        assert marks(shown.structured_content["data"]) == MARKED

        for uri in ("flow://flows/_index.md", "flow://flows"):
            text = (await client.read_resource(uri))[0].text
            said = [line for line in text.splitlines() if PHRASE in line]
            assert len(said) == 2, text
            assert any(
                line.endswith(f"flow://flows/away: Go away. {PHRASE}") for line in said
            ), text
            assert any(
                line.endswith(f"flow://flows/shared-away: For all. Shared. {PHRASE}")
                for line in said
            ), text

        index = await client.read_resource("flow://flows/_index.json")
        directory = await request(
            client, "resources/directory/read", uri="flow://flows"
        )
    for rows in (json.loads(index[0].text), directory["resources"]):
        found = {
            row["uri"].rsplit("/", 1)[1]: row["_meta"].get(META, "absent")
            for row in rows
        }
        assert found == MARKED


def test_a_block_marks_a_flow_an_allow_would_let_through(data_server, tmp_path):
    configure(
        tmp_path,
        "sites:\n  allow: ['*.example.com']\n  block: [bad.example.com]\n",
    )
    save(data_server, NAMED, "bad", ["bad.example.com"])
    save(data_server, NAMED, "good", ["app.example.com"])
    assert marks(get(data_server, "/flows")) == {"bad": True, "good": "absent"}


def test_a_flow_whose_places_cannot_be_read_is_not_marked(data_server, tmp_path):
    configure(tmp_path, ALLOW)
    save(data_server, NAMED, "edited", ["https://other.example/x"])
    (listed,) = get(data_server, "/flows")["flows"]
    assert "sites" not in listed and "unreachable" not in listed


def test_the_mark_follows_the_config(library, tmp_path):
    configure(tmp_path, ALLOW)
    assert marks(get(library, "/flows")) == MARKED
    assert marks(admin(library)) == MARKED

    unmarked = dict.fromkeys(MARKED, "absent")
    configure(tmp_path, "sites:\n  allow: [example.com, other.example]\n")
    assert marks(get(library, "/flows")) == unmarked
    assert marks(admin(library)) == unmarked

    (tmp_path / "workspaces" / NAMED / CONFIG_FILE).unlink()
    assert marks(get(library, "/flows")) == unmarked
    assert marks(admin(library)) == unmarked


def test_a_shared_flow_is_marked_by_each_workspaces_own_lists(library, tmp_path):
    configure(tmp_path, ALLOW)
    for listing in (
        lambda: get(library, "/flows", OTHER),
        lambda: admin(library, OTHER),
    ):
        assert marks(listing()) == {"shared-away": "absent"}
    assert marks(get(library, "/flows"))["shared-away"] is True
    for listing in (
        lambda: get(library, "/flows", OTHER),
        lambda: admin(library, OTHER),
    ):
        assert marks(listing()) == {"shared-away": "absent"}


def test_the_shared_library_alone_is_never_marked(library, tmp_path):
    configure(tmp_path, ALLOW, GLOBAL_WORKSPACE)
    for listing in (
        get(library, "/flows", None),
        admin(library, GLOBAL_WORKSPACE),
    ):
        assert marks(listing) == {"shared-away": "absent"}


def test_a_refused_config_lets_no_flow_with_sites_be_reached(library, tmp_path):
    configure(tmp_path, "sites:\n  allow: []\n")
    assert marks(admin(library)) == MARKED | {"here": True}
