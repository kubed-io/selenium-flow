"""The admin surface over a workspace's three file sections.

Downloads, Screenshots and Files never merge into one list: each has
its own address, its own listing, and — for Screenshots and Downloads — its
own clear. This module is the HTTP-level proof of the routes `admin.py`
builds on top of `files.sections`, `files.keep`, `files.delete_one` and
`files.clear_screenshots`: what a GET returns, which name clears which
section, that keeping moves a screenshot and reports itself in `files_rev`,
and that every route still needs the token.

The real Grid is never dialled; `browser.Grid`'s HTTP methods are patched per
test, the same way `test_kept_files.py` and `test_files_and_admin.py` do it.
"""

from unittest.mock import patch

import pytest
import requests
from starlette.testclient import TestClient

from kubed.selenium_flow.core import browser
from kubed.selenium_flow.flows import store as flows
from kubed.selenium_flow.http import links
from kubed.selenium_flow.names import RECORDINGS_DIR, SCREENSHOTS_DIR
from kubed.selenium_flow.workspace.store import Session

from .conftest import TOKEN
from .fakes import patch_os, seated, visits

pytestmark = pytest.mark.unit

KEY = "desktop"
WORKSPACE = "desktop"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(data_server):
    """Every request names its workspace, the way this surface says to."""
    return TestClient(
        data_server.mcp.server.http_app(), headers={"Sf-Workspace": WORKSPACE}
    )


@pytest.fixture
def live(data_server):
    """A workspace holding a browser, which is what the admin API addresses."""
    seated(
        data_server.workspaces.store,
        KEY,
        record=Session(session_id="abc"),
        history=visits("https://x/"),
    )
    return data_server


# ---- the listing --------------------------------------------------------


def test_the_listing_is_three_sections(client, live, tmp_path):
    live.flows.write_file(WORKSPACE, "shot.png", b"\x89PNG", SCREENSHOTS_DIR)
    live.flows.write_file(WORKSPACE, "report.pdf", b"PDF")
    with (
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch.object(
            browser.Grid,
            "files",
            return_value=[{"name": "movie.mp4", "size": 10, "creationTime": 1}],
        ),
    ):
        body = client.get(f"/admin/workspaces/{KEY}/files", headers=AUTH).json()
        held = client.get(
            f"/admin/workspaces/{KEY}/files/downloads?session=default", headers=AUTH
        ).json()
    # Downloads are each session's: the workspace listing no longer carries them.
    assert "downloads" not in body and "browser" not in body
    assert [f["name"] for f in held["downloads"]] == ["movie.mp4"]
    assert held["browser"] is True
    assert [f["name"] for f in body["screenshots"]] == ["shot.png"]
    assert [f["name"] for f in body["files"]] == ["report.pdf"]


def test_clearing_screenshots_leaves_files(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    live.flows.write_file(WORKSPACE, "report.pdf", b"x")
    response = client.delete(f"/admin/workspaces/{KEY}/files/screenshots", headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.json()["cleared"] == 1
    assert live.flows.files(WORKSPACE, SCREENSHOTS_DIR) == []
    assert [f["name"] for f in live.flows.files(WORKSPACE)] == ["report.pdf"]


def test_clearing_downloads_empties_the_grid_store(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    with (
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch.object(browser.Grid, "clear_files") as clear,
    ):
        response = client.delete(
            f"/admin/workspaces/{KEY}/files/downloads?session=default", headers=AUTH
        )
    assert response.status_code == 200, response.text
    clear.assert_called_once_with("abc")
    # Screenshots are ours and elsewhere, so clearing the Grid's store leaves
    # them exactly where they were.
    assert [f["name"] for f in live.flows.files(WORKSPACE, SCREENSHOTS_DIR)] == [
        "shot.png"
    ]


def test_a_reaped_browser_has_no_downloads_to_clear(client, data_server):
    """The record still names a browser; the Grid no longer has it. Dialling
    `clear_files` for an id the Grid has reaped would be a call for nothing,
    so this is success without ever making it."""
    seated(data_server.workspaces.store, KEY, session_id="abc")
    with (
        patch.object(browser.Grid, "is_alive", return_value=False),
        patch.object(browser.Grid, "clear_files") as clear,
    ):
        response = client.delete(
            f"/admin/workspaces/{KEY}/files/downloads?session=default", headers=AUTH
        )
    assert response.status_code == 200, response.text
    clear.assert_not_called()


class _FakeGridResponse:
    """A `requests` response standing in for the Grid's own answer, exercising
    `Grid.clear_files` itself rather than a mock of the whole method — the
    other two tests above patch `clear_files` out entirely and so would never
    have caught it skipping the status check (Copilot, PR #41)."""

    def __init__(self, status_code):
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Server Error", response=self)


def test_a_grid_500_on_clear_is_not_reported_as_success(client, live):
    with (
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch(
            "kubed.selenium_flow.core.browser.requests.Session.delete",
            return_value=_FakeGridResponse(500),
        ),
    ):
        response = client.delete(
            f"/admin/workspaces/{KEY}/files/downloads?session=default", headers=AUTH
        )
    assert response.status_code >= 500, response.text
    # The Grid's own error text never reaches the caller verbatim; only the
    # errors.py-decided message does.
    assert "grid.invalid" not in response.text


def test_a_grid_404_on_clear_is_success(client, live):
    """A raced reap: the Grid's file store is already gone by the time this
    call lands. Idempotent, same as `quit`'s own 404."""
    with (
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch(
            "kubed.selenium_flow.core.browser.requests.Session.delete",
            return_value=_FakeGridResponse(404),
        ),
    ):
        response = client.delete(
            f"/admin/workspaces/{KEY}/files/downloads?session=default", headers=AUTH
        )
    assert response.status_code == 200, response.text


def test_deleting_one_file_in_files(client, live):
    live.flows.write_file(WORKSPACE, "report.pdf", b"x")
    response = client.delete(f"/admin/workspaces/{KEY}/files/report.pdf", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert live.flows.files(WORKSPACE) == []


def test_there_is_no_delete_for_one_screenshot(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    response = client.delete(
        f"/admin/workspaces/{KEY}/files/screenshots/shot.png", headers=AUTH
    )
    assert response.status_code in (404, 405)
    assert [f["name"] for f in live.flows.files(WORKSPACE, SCREENSHOTS_DIR)] == [
        "shot.png"
    ]


def test_keeping_from_the_admin_moves_a_screenshot(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    response = client.post(
        f"/admin/workspaces/{KEY}/files/screenshots/shot.png/keep", headers=AUTH
    )
    assert response.status_code == 200, response.text
    assert live.flows.files(WORKSPACE, SCREENSHOTS_DIR) == []
    assert [f["name"] for f in live.flows.files(WORKSPACE)] == ["shot.png"]


@pytest.mark.parametrize("folder", ["files", "flows"])
def test_the_admin_keeps_only_out_of_a_folder_a_file_leaves(client, live, folder):
    response = client.post(
        f"/admin/workspaces/{KEY}/files/{folder}/whatever.pdf/keep", headers=AUTH
    )
    assert response.status_code == 400


def test_the_admin_keep_refuses_a_key_that_owns_no_library(
    client, data_server, tmp_path
):
    """The keep route resolves the key through `library(key)`, as the delete and
    clear handlers do, so a stored key that cannot be a directory is refused
    with that reason rather than reaching the store as a raw name."""
    stale = "named:desktop"
    seated(
        data_server.workspaces.store,
        stale,
        record=Session(session_id=""),
        history=visits("https://x/"),
    )
    response = client.post(
        f"/admin/workspaces/{stale}/files/screenshots/shot.png/keep", headers=AUTH
    )
    assert response.status_code == 400
    assert "cannot keep files" in response.json()["error"]
    assert not any(tmp_path.rglob("shot.png"))


def test_the_screenshot_route_serves_a_signed_file(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"\x89PNG\r\n\x1a\n", SCREENSHOTS_DIR)
    with (
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch.object(browser.Grid, "files", return_value=[]),
    ):
        listing = client.get(f"/admin/workspaces/{KEY}/files", headers=AUTH).json()
    url = listing["screenshots"][0]["url"]
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == b"\x89PNG\r\n\x1a\n"
    unsigned = url.split("?", 1)[0]
    assert client.get(unsigned).status_code == 403


def test_a_screenshot_that_is_not_there_is_a_404(client, live):
    response = client.get(links.screenshot_url(WORKSPACE, "missing.png", TOKEN))
    assert response.status_code == 404


def test_a_broken_screenshot_store_is_a_5xx_not_a_404(client, live):
    """A read that fails is not the same fact as a read that found nothing:
    an NFS permission fault or a mount gone read-only must not tell a client
    to stop retrying something that could work on the next attempt, and its
    message must not quote DATA_DIR's own layout back at whoever asked
    (Copilot, PR #41)."""
    with patch.object(
        flows.LocalFlowStore,
        "file_path",
        side_effect=PermissionError(
            13, "Permission denied", "/data/flows/desktop/screenshots/shot.png"
        ),
    ):
        response = client.get(links.screenshot_url(WORKSPACE, "shot.png", TOKEN))
    assert response.status_code >= 500
    assert response.status_code < 600
    assert "/data/flows" not in response.text
    # Signature-only route: no exception text at all, not even a scrubbed one.
    assert response.json() == {"error": "the file could not be read right now"}


# ---- the counts -----------------------------------------------------------


def test_the_workspace_row_counts_each_section(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    live.flows.write_file(WORKSPACE, "report.pdf", b"x")
    with (
        patch.object(browser.Grid, "sessions", return_value=[{"session_id": "abc"}]),
        patch.object(
            browser.Grid,
            "files",
            return_value=[{"name": "movie.mp4", "size": 1, "creationTime": 1}],
        ),
    ):
        row = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"][0]
    assert row["counts"] == {
        "downloads": 1,
        "screenshots": 1,
        "recordings": 0,
        "files": 1,
    }
    assert row["files_count"] == 3


def test_the_file_stamp_changes_when_a_screenshot_is_kept(client, live):
    live.flows.write_file(WORKSPACE, "shot.png", b"x", SCREENSHOTS_DIR)
    with patch.object(browser.Grid, "sessions", return_value=[]):
        before = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"][0]
    client.post(
        f"/admin/workspaces/{KEY}/files/screenshots/shot.png/keep", headers=AUTH
    )
    with patch.object(browser.Grid, "sessions", return_value=[]):
        after = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"][0]
    # The name moved from Screenshots to Files, so the stamp changes even
    # though the total count of files this workspace holds did not.
    assert before["files_count"] == after["files_count"] == 1
    assert before["files_rev"] != after["files_rev"]


# ---- every endpoint needs the token ----------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/admin/workspaces/{key}/files"),
        ("delete", "/admin/workspaces/{key}/files/downloads"),
        ("delete", "/admin/workspaces/{key}/files/screenshots"),
        ("delete", "/admin/workspaces/{key}/files/report.pdf"),
        ("post", "/admin/workspaces/{key}/files/screenshots/shot.png/keep"),
        ("delete", "/admin/workspaces/{key}/files/recordings"),
        ("post", "/admin/workspaces/{key}/files/recordings/a.mp4/keep"),
    ],
)
def test_every_files_endpoint_needs_the_token(client, method, path):
    route = path.format(key=KEY)
    assert getattr(client, method)(route).status_code == 401


# ---- recordings ---------------------------------------------------------------


def test_recordings_are_listed_counted_cleared_and_kept(client, live):
    seated(
        live.workspaces.store,
        KEY,
        record=Session(session_id="abc", settings={"record": True}),
        history=visits("https://x/"),
    )
    live.flows.write_file(WORKSPACE, "rec-1.mp4", b"v", RECORDINGS_DIR)
    live.flows.write_file(WORKSPACE, "rec-2.mp4", b"w", RECORDINGS_DIR)
    live.flows.write_file(WORKSPACE, "report.pdf", b"p")
    live.flows.write_note(WORKSPACE, "8f3d6dc2a1b04e6f9c1d2e3f4a5b6c7d", {"opened": 1})
    with (
        patch.object(browser.Grid, "sessions", return_value=[{"session_id": "abc"}]),
        patch.object(browser.Grid, "is_alive", return_value=True),
        patch.object(browser.Grid, "files", return_value=[]),
    ):
        row = client.get("/admin/workspaces", headers=AUTH).json()["workspaces"][0]
        body = client.get(f"/admin/workspaces/{KEY}/files", headers=AUTH).json()
    assert row["counts"]["recordings"] == 2 and row["recording"] is True
    assert sorted(f["name"] for f in body["recordings"]) == ["rec-1.mp4", "rec-2.mp4"]

    kept = client.post(
        f"/admin/workspaces/{KEY}/files/recordings/rec-1.mp4/keep", headers=AUTH
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["uri"] == "workspace://files/rec-1.mp4"
    assert [f["name"] for f in live.flows.files(WORKSPACE, RECORDINGS_DIR)] == [
        "rec-2.mp4"
    ]

    cleared = client.delete(f"/admin/workspaces/{KEY}/files/recordings", headers=AUTH)
    assert cleared.status_code == 200 and cleared.json()["cleared"] == 1
    assert live.flows.files(WORKSPACE, RECORDINGS_DIR) == []
    assert sorted(f["name"] for f in live.flows.files(WORKSPACE)) == [
        "rec-1.mp4",
        "report.pdf",
    ]
    assert len(live.flows.notes()) == 1


def test_a_storage_fault_keeping_a_recording_is_a_5xx(client, live, monkeypatch):
    import errno
    import os

    live.flows.write_file(WORKSPACE, "rec-1.mp4", b"v", RECORDINGS_DIR)
    real = os.stat

    def faulty(path, *a, **k):
        if str(path).endswith("rec-1.mp4"):
            raise OSError(errno.EIO, "EIO")
        return real(path, *a, **k)

    patch_os(monkeypatch, "stat", faulty)
    response = client.post(
        f"/admin/workspaces/{KEY}/files/recordings/rec-1.mp4/keep", headers=AUTH
    )
    assert 500 <= response.status_code < 600


# ---- the store is read off the event loop ---------------------------------


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", f"/admin/workspaces/{KEY}/files"),
        ("post", f"/admin/workspaces/{KEY}/files/screenshots/a.png/keep"),
        ("delete", f"/admin/workspaces/{KEY}/files/downloads?session=default"),
        ("delete", f"/admin/workspaces/{KEY}/session?session=default"),
    ],
)
def test_an_admin_file_or_session_route_reads_the_store_off_the_event_loop(
    client, live, monkeypatch, method, path
):
    import asyncio

    store = live.workspaces.store
    real = store.get
    on_loop = []

    def get(key):
        try:
            asyncio.get_running_loop()
            on_loop.append(key)
        except RuntimeError:
            pass  # a worker thread: no loop of its own
        return real(key)

    monkeypatch.setattr(store, "get", get)
    monkeypatch.setattr(live.workspaces, "end_browser", lambda *a, **k: {})
    getattr(client, method)(path, headers=AUTH)
    assert on_loop == []


def test_ending_a_session_whose_store_read_fails_answers_json(
    client, live, monkeypatch
):
    def down(key):
        raise RuntimeError("redis is down")

    monkeypatch.setattr(live.workspaces.store, "get", down)
    answered = client.delete(
        f"/admin/workspaces/{KEY}/session?session=default", headers=AUTH
    )
    assert answered.status_code >= 500
    assert answered.json() == {"error": "redis is down"}
