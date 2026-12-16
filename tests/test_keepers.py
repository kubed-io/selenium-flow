"""Keepers: what keeps a workspace, and how long its record lasts because of it
(WS-93, WS-94)."""

from __future__ import annotations

from kubed.selenium_flow.flows.store import LocalFlowStore
from kubed.selenium_flow.names import InvalidName
from kubed.selenium_flow.workspace.config import Configs
from kubed.selenium_flow.workspace.keepers import (
    ConfigKeeper,
    FilesKeeper,
    FlowsKeeper,
    Keep,
    Keepers,
)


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
    assert keepers(Keep("temp_secrets", 1, 500.0), Keep("flows", 2)).lifetime("shop", 100, 0) is None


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
