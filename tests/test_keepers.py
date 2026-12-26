"""Keepers: what keeps a workspace, and how long its record lasts because of it
(WS-93, WS-94)."""

from __future__ import annotations

import logging
import os

import pytest

from kubed.selenium_flow.flows.store import LocalFlowStore
from kubed.selenium_flow.names import (
    FILES_DIR,
    RECORDINGS_DIR,
    SCREENSHOTS_DIR,
    InvalidName,
)
from kubed.selenium_flow.workspace.config import Configs
from kubed.selenium_flow.workspace.keepers import (
    ConfigKeeper,
    FilesKeeper,
    FlowsKeeper,
    Keep,
    Keepers,
)
from tests.fakes import seated


class Fixed:
    def __init__(self, keep: Keep):
        self.kind, self.keep = keep.kind, keep

    def __call__(self, name: str) -> Keep:
        return self.keep


class Raising:
    def __init__(self, exc: Exception, kind: str):
        self.kind, self.exc = kind, exc

    def __call__(self, name: str) -> Keep:
        raise self.exc


class Recording:
    kind = "recording"

    def __init__(self, asked: list):
        self.asked = asked

    def __call__(self, name: str) -> None:
        self.asked.append(name)


def keepers(*keeps: Keep) -> Keepers:
    return Keepers([Fixed(keep) for keep in keeps])


def raising(exc: Exception, kind: str) -> Raising:
    return Raising(exc, kind)


def recording(asked: list) -> Keepers:
    return Keepers([Recording(asked)])


def test_nothing_keeping_lasts_the_ttl():
    assert Keepers().lifetime("shop", 100, now=0) == 100


def test_a_keep_for_ever_beats_an_until():
    assert (
        keepers(Keep("temp_secrets", 1, 500.0), Keep("flows", 2)).lifetime(
            "shop", 100, 0
        )
        is None
    )


def test_the_lifetime_stops_at_the_first_keep_for_ever():
    asked = []
    assert (
        Keepers([Fixed(Keep("config", 1)), Recording(asked)]).lifetime("shop", 100, 0)
        is None
    )
    assert asked == []


def test_the_latest_until_wins_and_a_past_one_falls_back_to_the_ttl():
    k = keepers(Keep("temp_secrets", 1, 250.0), Keep("temp_secrets", 1, 400.5))
    assert k.lifetime("shop", 100, now=0) == 401
    assert k.lifetime("shop", 100, now=390) == 100
    assert keepers(Keep("temp_secrets", 1, 10.0)).lifetime("shop", 100, now=50) == 100


def test_global_is_never_asked():
    asked = []
    assert recording(asked).keeps("global") == [] and asked == []


def test_a_keeper_that_fails_keeps_for_ever(caplog):
    k = Keepers([raising(PermissionError(13, "denied"), kind="files")])
    assert k.keeps("shop") == [Keep("files", 0, None)]
    assert k.lifetime("shop", 100, 0) is None
    assert "PermissionError" in caplog.text and "denied" not in caplog.text


def test_a_name_that_cannot_be_a_folder_is_not_kept():
    assert Keepers([raising(InvalidName("no"), kind="flows")]).keeps("shop") == []


def test_the_built_in_keepers_count_what_their_listings_show(tmp_path):
    store = LocalFlowStore(tmp_path)
    store.save("shop", "login", {"steps": []})
    shop = tmp_path / "shop"
    (shop / "flows" / ".hidden.yaml").write_text("steps: []\n")
    store.write_file("shop", "a.pdf", b"a")
    store.write_file("shop", "b.pdf", b"b")
    (shop / "files" / "c").symlink_to(shop / "files" / "a.pdf")
    store.write_file("shop", "s.png", b"s", folder="screenshots")
    (tmp_path / "empty" / "flows").mkdir(parents=True)

    assert FlowsKeeper(store)("shop") == Keep("flows", 1)
    assert FilesKeeper(store)("shop") == Keep("files", 2)
    assert FlowsKeeper(store)("empty") is None
    assert ConfigKeeper(Configs(store))("shop") is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads an unreadable folder")
def test_a_flows_folder_that_cannot_be_read_keeps_for_ever(tmp_path):
    store = LocalFlowStore(tmp_path)
    store.save("shop", "login", {"steps": []})
    flows = tmp_path / "shop" / "flows"
    flows.chmod(0)
    try:
        assert Keepers([FlowsKeeper(store)]).lifetime("shop", 100, now=0) is None
    finally:
        flows.chmod(0o755)


# ---- writes that can add or remove a keeper retain the record (WS-94) -------

FLOW = {
    "description": "log in",
    "steps": [{"tool": "navigate", "args": {"url": "https://example.com/"}}],
}
TEXT = "description: log in\nsteps: []\n"


def raising_hook(exc: Exception):
    def hook(_workspace):
        raise exc

    return hook


def test_every_write_that_can_add_or_remove_a_keeper_retains(tmp_path):
    source = tmp_path / "elsewhere" / "z.png"
    source.parent.mkdir()
    source.write_bytes(b"1")
    store = LocalFlowStore(tmp_path / "data")
    told: list[str] = []
    store.retained = told.append
    store.save("a", "login", FLOW)
    store.write_text("b", "login", TEXT)
    store.delete("a", "login")
    store.write_file("c", "x.pdf", b"1")
    store.create_file("d", "y.pdf", b"1")
    store.delete_file("c", "x.pdf")
    store.move_in("e", source, "z.png", FILES_DIR, strict=True)
    store.write_config("f", "flows: {}\n")
    store.remove_config("f")
    assert told == ["a", "b", "a", "c", "d", "c", "e", "f", "f"]


def test_screenshots_and_recordings_retain_nothing(tmp_path):
    store = LocalFlowStore(tmp_path / "data")
    told: list[str] = []
    store.retained = told.append
    for folder in (SCREENSHOTS_DIR, RECORDINGS_DIR):
        source = tmp_path / f"{folder}.png"
        source.write_bytes(b"1")
        store.write_file("a", "w.png", b"1", folder)
        store.move_in("a", source, "m.png", folder)
        store.delete_file("a", "w.png", folder)
        store.clear_folder("a", folder)
    assert told == []


def test_a_retain_that_fails_leaves_the_write_done(tmp_path, caplog):
    store = LocalFlowStore(tmp_path)
    store.retained = raising_hook(ConnectionError("redis://user:pw@host"))
    with caplog.at_level(logging.WARNING):
        store.save("a", "login", FLOW)
    assert store.names("a") == ["login"]
    assert "ConnectionError" in caplog.text and "pw" not in caplog.text


def test_a_saved_flow_keeps_the_record_at_once(data_server):
    seated(data_server.store, "shop")
    data_server.flows.save("shop", "login", FLOW)
    assert data_server.store._data["shop"][0] == float("inf")
    data_server.flows.delete("shop", "login")
    assert data_server.store._data["shop"][0] < float("inf")
