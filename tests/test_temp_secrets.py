"""Temp secrets in the catalogue: the `temp` and `temp-workspace` kinds.

A global temp secret is in every view and a workspace's in its own alone; a
change is seen at the next view through the store's tokens, never after the
cache; nothing is shadowed silently; only a bind slides the TTL; and a store
that fails fails the view and the scrub.
"""

import base64
import re
from types import SimpleNamespace

import pytest
from kubed.mcp import load_config

from kubed.selenium_flow import faults, main, secrets
from kubed.selenium_flow.config import (
    SECTIONS,
    ConfigError,
    SecretEntry,
    SecretsSettings,
)
from kubed.selenium_flow.secrets import (
    SHADOWED,
    Catalogue,
    ConfigEntries,
    FilesystemSource,
)
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.temp_secrets import (
    TempSecrets,
    TempStore,
    WorkspaceTempSecrets,
    parse,
)
from kubed.selenium_flow.workspace.keepers import Keep, Keepers, TempKeeper
from kubed.selenium_flow.workspace.scrub import Scrubber
from kubed.selenium_flow.workspace.store import MemoryStore, Workspace

from .fakes import Clock, FlakyKeys, MappedSource
from .test_secrets import make_secret

pytestmark = pytest.mark.unit

A = "https://app.example.com"
REF = {"name": "w", "key": "password"}


def new(name="app", **over):
    return parse(
        {
            "name": name,
            "keys": {"password": "hunter2-value"},
            "allowed_urls": [A],
            **over,
        }
    )


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def keys(clock):
    return FlakyKeys(clock)


@pytest.fixture
def temp(keys, clock):
    return TempStore(keys, engine="memory", prefix="sf:secrets:", clock=clock)


def catalogue(temp, *sources, overlays=(), mapped=None):
    return Catalogue(
        [*sources, TempSecrets(temp)],
        clock=lambda: 0.0,
        overlays=list(overlays),
        workspace_sources=[*([mapped] if mapped else []), WorkspaceTempSecrets(temp)],
    )


def scoped(listing):
    return [(e["name"], e["scope"]) for e in listing["secrets"]]


def test_a_global_temp_secret_is_in_every_view_and_a_workspaces_in_its_own_alone(temp):
    temp.add("global", new("g"))
    temp.add("a", new("w"))
    cat = catalogue(temp)
    assert scoped(cat.view("a").listing()) == [("g", "global"), ("w", "workspace")]
    assert scoped(cat.view("b").listing()) == [("g", "global")]
    assert cat.view("a").value("w", "password") == "hunter2-value"


def test_an_add_or_a_delete_is_seen_at_the_next_view_inside_the_cache(temp):
    cat = catalogue(temp)
    before = cat.view("a").revision()
    temp.add("a", new("w"))
    temp.add("global", new("g"))
    view = cat.view("a")
    assert view.entry("w") and view.entry("g") and view.revision() != before
    temp.delete("global", "g")
    assert cat.view("a").entry("g") is None


def test_an_expiry_drops_the_secret_and_moves_the_revision(temp, clock):
    temp.add("a", new("w", ttl=3600))
    cat = catalogue(temp)
    before = cat.view("a").revision()
    clock.now += 3600
    view = cat.view("a")
    assert view.entry("w") is None and view.revision() != before


def test_a_directory_over_a_global_temp_secret_lists_it_shadowed(tmp_path, temp):
    temp.add("global", new("w"))
    make_secret(tmp_path, "w", password="dir-111", _allowed_urls=A)
    view = catalogue(temp, FilesystemSource(tmp_path)).view("a")
    assert view.entry("w")["origins"][0]["source"] == "filesystem"
    assert view.value("w", "password") == "dir-111"
    assert [e["refused"] for e in view.listing()["secrets"] if e.get("temp")] == [
        SHADOWED.format(name="w")
    ]


def test_secrets_entries_never_merges_onto_a_temp_secret(temp):
    temp.add("global", new("w"))
    config = ConfigEntries(
        {
            "w": SecretEntry(
                allowed_urls=["https://b.example.com"],
                keys={"password": "cfg-222"},
            )
        },
        "cfg",
    )
    view = catalogue(temp, overlays=[config]).view("a")
    assert view.entry("w")["origins"] == [{"source": "config", "location": "cfg"}]
    assert view.value("w", "password") == "cfg-222"
    assert [e["refused"] for e in view.listing()["secrets"] if e.get("temp")] == [
        SHADOWED.format(name="w")
    ]


def test_a_mapping_over_a_workspace_temp_secret_lists_it_shadowed(temp):
    temp.add("a", new("w"))
    mapped = MappedSource({"a": {"w": ([A], {"password": "map-333"})}})
    view = catalogue(temp, mapped=mapped).view("a")
    assert view.value("w", "password") == "map-333"
    assert [e["refused"] for e in view.own() if e.get("temp")] == [
        SHADOWED.format(name="w")
    ]


def test_a_global_secret_over_a_workspace_temp_secret_is_a_temp_clash(tmp_path, temp):
    make_secret(tmp_path, "w", password="dir-111", _allowed_urls=A)
    temp.add("a", new("w"))
    assert catalogue(temp, FilesystemSource(tmp_path)).view("a").own()[0][
        "refused"
    ] == (
        "a global secret is named `w`: delete this temp secret and add it under another name"
    )


def test_a_save_naming_a_workspace_temp_secret_is_refused(temp):
    temp.add("a", new("w"))
    config = SimpleNamespace(secrets=SimpleNamespace(entries={"w": {}}))
    with pytest.raises(ValueError) as refused:
        catalogue(temp).refuse_clash("a", config)
    assert str(refused.value) == (
        "`secrets.entries.w`: a temp secret in this workspace is named `w`: delete it first"
    )
    catalogue(temp).refuse_clash("b", config)


def test_a_bind_slides_the_ttl_and_a_scrub_read_does_not(temp, clock):
    temp.add("a", new("w", ttl=3600))
    start = clock.now
    cat = catalogue(temp)
    clock.now += 3000
    cat.view("a").leashed()
    assert temp.held("a")[1] == start + 3600
    assert secrets.bind(cat.view("a"), REF, f"{A}/login") == "hunter2-value"
    assert temp.held("a")[1] == clock.now + 3600


def test_a_use_that_fails_never_fails_the_bind(temp, monkeypatch, caplog):
    temp.add("a", new("w"))

    def down(scope, name):
        raise ConnectionError("store unreachable")

    monkeypatch.setattr(temp, "used", down)
    assert secrets.bind(catalogue(temp).view("a"), REF, f"{A}/login") == "hunter2-value"
    assert "ConnectionError" in caplog.text and "hunter2-value" not in caplog.text


def test_a_record_deleted_after_the_view_was_built_has_no_value_at_bind(temp):
    temp.add("a", new("w"))
    view = catalogue(temp).view("a")
    temp.delete("a", "w")
    with pytest.raises(secrets.Refused, match="has no readable value"):
        secrets.bind(view, REF, f"{A}/login")


def test_a_failing_generation_read_fails_the_view_and_the_scrub(temp, keys):
    cat = catalogue(temp)
    keys.down = True
    with pytest.raises(ConnectionError):
        cat.view("a")
    scrubber = Scrubber(cat, ttl=60)
    try:
        with pytest.raises(faults.ScrubFailed):
            scrubber.result("a/default", "b1", {"text": "x"}, [A])
    finally:
        scrubber.close()


def test_a_failing_value_read_of_a_temp_secret_fails_the_scrub(temp, monkeypatch):
    temp.add("a", new("w"))

    def down(*args, **kwargs):
        raise ConnectionError("store unreachable")

    monkeypatch.setattr(temp, "value", down)
    scrubber = Scrubber(catalogue(temp), ttl=60)
    try:
        scrubber.opened("a/default", "b1")
        with pytest.raises(faults.ScrubFailed):
            scrubber.result("a/default", "b1", {"text": "x"}, [A])
    finally:
        scrubber.close()


def test_an_expired_temp_secret_stays_masked_in_a_browser_that_held_it(temp, clock):
    temp.add("a", new("w", ttl=3600))
    scrubber = Scrubber(catalogue(temp), ttl=60)
    try:
        scrubber.opened("a/default", "b1")
        scrubber.build("a/default", "b1", A).result(5)
        clock.now += 3600
        shown, _ = scrubber.result("a/default", "b1", {"text": "hunter2-value"}, [A])
        assert shown == {"text": "[secret:w/password]"}
    finally:
        scrubber.close()


def test_with_only_temp_secrets_and_none_yet_a_view_is_off(temp):
    cat = catalogue(temp)
    assert cat.active and cat.view("a").off and cat.view("a").empty
    temp.add("global", new("g"))
    assert not cat.view("a").off and not cat.view("b").off


def test_holders_list_a_workspace_holding_only_temp_secrets(temp):
    temp.add("b", new("w"))
    cat = catalogue(temp)
    assert cat.holders() == ["b"]
    assert [
        (e["name"], e["scope"], e.get("workspace"))
        for e in cat.listing_all(cat.holders())["secrets"]
    ] == [("w", "workspace", "b")]


def test_holder_of_names_who_holds_a_name(tmp_path, temp):
    make_secret(tmp_path, "d", password="dir-111", _allowed_urls=A)
    temp.add("global", new("g"))
    temp.add("a", new("w"))
    mapped = MappedSource({"a": {"m": ([A], {"password": "map-333"})}})
    cat = catalogue(temp, FilesystemSource(tmp_path), mapped=mapped)
    assert [cat.holder_of(n) for n in ("d", "g", "w")] == [
        "a secret in secrets.dirs",
        "a global temp secret",
        None,
    ]
    assert [cat.holder_of(n, "a") for n in ("d", "m", "w", "x")] == [
        "a secret in secrets.dirs",
        "a secret this workspace maps in its workspace.yaml",
        "a temp secret in this workspace",
        None,
    ]


def test_from_settings_builds_the_temp_kinds_from_the_given_store(temp):
    cat = secrets.from_settings(SecretsSettings(), temp=temp)
    assert [s.kind for s in cat.sources] == ["temp"]
    assert [s.kind for s in cat.workspace_sources] == ["temp-workspace"]
    assert not secrets.from_settings(SecretsSettings()).active


def test_a_kind_that_wants_what_the_server_does_not_give_stops_the_boot():
    class Wanting(FilesystemSource):
        kind = "wanting"
        wants = ("other",)

        @classmethod
        def build(cls, settings, *, config_file, other):
            return []

    with (
        secrets.SECRET_KINDS.add("wanting", Wanting),
        pytest.raises(TypeError, match="wants 'other'"),
    ):
        secrets.from_settings(SecretsSettings())


def _keyed(tmp_path, text):
    """The temp key's file holding ``text``, and the flags of a config whose
    `secrets.temp.key` references it."""
    key = tmp_path / "temp.key"
    key.write_text(text)
    conf = tmp_path / "c.yaml"
    conf.write_text(f"secrets:\n  temp:\n    key: file://{key}\n")
    return key, ["--config-file", str(conf)]


def test_a_temp_key_not_of_32_bytes_stops_the_boot_naming_its_reference(tmp_path):
    short = base64.b64encode(bytes(31)).decode()
    key, argv = _keyed(tmp_path, short)
    with pytest.raises(ConfigError) as refused:
        SeleniumMCP(argv=argv, environ={})
    assert str(refused.value) == (
        f"secrets.temp.key: the key in file://{key} is not base64 of 32 bytes"
    )


def test_a_temp_key_of_32_bytes_seals(tmp_path):
    _key, argv = _keyed(tmp_path, base64.b64encode(bytes(range(32))).decode())
    assert SeleniumMCP(argv=argv, environ={}).temp_secrets.encrypted


def test_a_temp_key_gone_between_the_load_and_the_build_stops_the_boot(tmp_path):
    key, argv = _keyed(tmp_path, base64.b64encode(bytes(range(32))).decode())
    loaded = load_config(sections=SECTIONS, argv=argv, environ={})
    key.unlink()
    with pytest.raises(ConfigError, match=re.escape("secrets.temp.key (file ")):
        SeleniumMCP(loaded=loaded, components=())


def test_a_server_always_has_the_temp_kinds():
    server = SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}})
    assert server.temp_secrets.engine == "memory"
    assert "temp" in [s.kind for s in server.secrets.sources]
    assert server.temp_secrets.retained == server.store.retain


def test_the_boot_line_says_where_temp_secrets_live_and_whether_sealed():
    sealed = TempStore(FlakyKeys(Clock()), engine="redis", prefix="p:", key=bytes(32))
    cat = secrets.from_settings(SecretsSettings(), temp=sealed)
    assert main._secrets_summary(cat, SecretsSettings(), sealed) == (
        "0 dirs, 0 from config, temp in redis, encrypted"
    )


def test_a_workspace_kept_only_by_temp_secrets_lasts_until_the_last_expires(
    temp, clock
):
    store = MemoryStore(ttl=600, clock=clock)
    store.keepers = Keepers([TempKeeper(temp)])
    temp.retained = store.retain
    store.set("a", Workspace())
    temp.add("a", new("w", ttl=3600))
    assert TempKeeper(temp)("a") == Keep("temp_secrets", 1, clock.now + 3600)
    assert TempKeeper(temp)("b") is None
    clock.now += 3599
    assert store.get("a") is not None
    clock.now += 2
    assert store.get("a") is None
