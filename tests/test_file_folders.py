"""A workspace keeps files in two folders: Files, and its screenshots.

Downloads are not here — they are the Grid's. What is asserted is that the two
folders are separate, that the folder is part of every address, and that the
one bulk operation the store offers refuses the folder a person curated. Then
`FileSources`, the one way every surface lists and reads them: a library row
carries a file's type, size and link.
"""

import pytest
from kubed.mcp import ResourceContent
from kubed.mcp.resources import Entry, NotFound

from kubed.selenium_flow.flows import store as flows
from kubed.selenium_flow.http import files
from kubed.selenium_flow.mcp import clients
from kubed.selenium_flow.names import (
    FILES_DIR,
    FOLDERS,
    RECORDINGS_DIR,
    SCREENSHOTS_DIR,
    InvalidName,
)

from .conftest import NAMED, calling_as

pytestmark = pytest.mark.unit

S = "desktop"


@pytest.fixture
def store(tmp_path):
    return flows.LocalFlowStore(tmp_path)


def test_the_folders_are_named_once():
    assert FOLDERS == ("files", "screenshots", "recordings")


def test_a_screenshot_lands_in_its_own_folder(store, tmp_path):
    store.create_file(S, "shot.png", b"png", SCREENSHOTS_DIR)
    assert (tmp_path / S / "screenshots" / "shot.png").read_bytes() == b"png"
    assert not (tmp_path / S / "files").exists()


def test_the_default_folder_is_files(store, tmp_path):
    store.write_file(S, "report.pdf", b"pdf")
    assert (tmp_path / S / "files" / "report.pdf").exists()


def test_each_folder_lists_only_itself(store):
    store.create_file(S, "a.png", b"1", SCREENSHOTS_DIR)
    store.write_file(S, "b.pdf", b"2")
    assert [f["name"] for f in store.files(S, SCREENSHOTS_DIR)] == ["a.png"]
    assert [f["name"] for f in store.files(S)] == ["b.pdf"]


def test_one_name_can_live_in_both_folders(store):
    store.create_file(S, "shot.png", b"screenshot", SCREENSHOTS_DIR)
    store.write_file(S, "shot.png", b"kept")
    assert store.read_file(S, "shot.png", SCREENSHOTS_DIR) == b"screenshot"
    assert store.read_file(S, "shot.png") == b"kept"


def test_a_delete_names_its_folder(store):
    store.create_file(S, "shot.png", b"1", SCREENSHOTS_DIR)
    store.write_file(S, "shot.png", b"2")
    assert store.delete_file(S, "shot.png", SCREENSHOTS_DIR) is True
    assert store.read_file(S, "shot.png") == b"2"


def test_clearing_screenshots_counts_what_went_and_leaves_files(store):
    for n in ("a.png", "b.png"):
        store.create_file(S, n, b"x", SCREENSHOTS_DIR)
    store.write_file(S, "keep.pdf", b"y")
    assert store.clear_folder(S, SCREENSHOTS_DIR) == 2
    assert store.files(S, SCREENSHOTS_DIR) == []
    assert [f["name"] for f in store.files(S)] == ["keep.pdf"]


def test_clearing_a_folder_that_does_not_exist_is_zero(store):
    assert store.clear_folder(S, SCREENSHOTS_DIR) == 0


def test_files_cannot_be_cleared_wholesale(store):
    """Everything in Files was put there on purpose."""
    store.write_file(S, "keep.pdf", b"y")
    with pytest.raises(InvalidName):
        store.clear_folder(S, FILES_DIR)
    assert store.read_file(S, "keep.pdf") == b"y"


@pytest.mark.parametrize("folder", ["downloads", "flows", "../files", ""])
def test_an_unknown_folder_is_refused(store, folder):
    with pytest.raises(InvalidName):
        store.files(S, folder)


# ---- FileSources: one way to list and read files -----------------------------


@pytest.fixture
def sources(data_server, monkeypatch):
    calling_as(monkeypatch, NAMED)
    return data_server.file_sources


def test_a_file_row_says_type_size_and_link(data_server, sources):
    data_server.flows.write_file(NAMED, "a b.png", b"\x89PNG")
    caller = clients.caller()
    link = sources.listing(caller, files.FILES)["files"][0]["url"]
    assert sources.entries(caller, files.FILES) == [
        Entry(
            "files/a%20b.png",
            name="a b.png",
            description=f"image/png, 4 bytes. Link: {link}",
            mime_type="image/png",
            meta={
                "io.kubed.selenium-flow/content_type": "image/png",
                "io.kubed.selenium-flow/size": 4,
                "io.kubed.selenium-flow/link": link,
            },
        )
    ]


def test_a_folder_row_is_addressed_in_its_folder(data_server, sources):
    data_server.flows.create_file(NAMED, "s.png", b"png", SCREENSHOTS_DIR)
    (row,) = sources.entries(clients.caller(), files.SCREENSHOTS)
    assert row.path == "files/screenshots/s.png"


def test_a_file_named_like_an_index_is_left_out(data_server, sources):
    data_server.flows.write_file(NAMED, "_index.md", b"# not ours")
    data_server.flows.write_file(NAMED, "a.txt", b"abc")
    rows = sources.entries(clients.caller(), files.FILES)
    assert [row.name for row in rows] == ["a.txt"]
    # The listing a person reads still holds it, with its link.
    listed = sources.listing(clients.caller(), files.FILES)["files"]
    assert sorted(f["name"] for f in listed) == ["_index.md", "a.txt"]


@pytest.mark.parametrize("which", [files.FILES, files.SCREENSHOTS, files.RECORDINGS])
def test_files_off_is_a_miss_that_says_why(server, monkeypatch, which):
    calling_as(monkeypatch, NAMED)
    with pytest.raises(NotFound) as missed:
        server.file_sources.entries(clients.caller(), which)
    assert missed.value.reason == files.OFF


def test_downloads_without_a_session_are_a_miss_that_says_why(sources):
    with pytest.raises(NotFound) as missed:
        sources.entries(clients.caller(), files.DOWNLOADS)
    assert missed.value.reason == files.NO_DOWNLOADS
    with pytest.raises(NotFound) as named:
        sources.entries(clients.caller(), files.DOWNLOADS, named="ghost")
    assert named.value.reason.startswith("no such session in workspace")


def test_a_file_reads_with_its_own_type(data_server, sources):
    data_server.flows.create_file(NAMED, "s.png", b"png", SCREENSHOTS_DIR)
    read = sources.read(clients.caller(), files.SCREENSHOTS, "s.png")
    assert isinstance(read, ResourceContent)
    assert (read.content, read.mime_type) == (b"png", "image/png")


def test_a_recording_reads_as_its_entry(data_server, sources):
    data_server.flows.create_file(NAMED, "r.webm", b"webm", RECORDINGS_DIR)
    read = sources.read(clients.caller(), files.RECORDINGS, "r.webm")
    assert read["name"] == "r.webm"
    assert read["uri"] == "workspace://files/recordings/r.webm"
