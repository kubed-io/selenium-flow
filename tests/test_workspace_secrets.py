"""A view per workspace: the global secrets and the workspace's own, held as one
snapshot. Global wins a name clash, refusing the workspace's entry whole."""

import json
import logging
import threading
from types import SimpleNamespace

import pytest

from kubed.selenium_flow import binding, faults, redaction, secrets
from kubed.selenium_flow.config import SecretsSettings, leaves
from kubed.selenium_flow.flows.store import LocalFlowStore
from kubed.selenium_flow.names import CONFIG_FILE
from kubed.selenium_flow.secrets import Catalogue, FilesystemSource, WorkspaceMappings
from kubed.selenium_flow.workspace.config import Configs, server_credentials
from kubed.selenium_flow.workspace.scrub import Scrubber

from .fakes import MappedSource, quick
from .test_secrets import make_secret

A = "https://a.example.com"

clock = [0.0]


@pytest.fixture(autouse=True)
def _frozen():
    """Each test starts the frozen clock at zero, whatever ran before it."""
    clock[0] = 0.0


@pytest.fixture
def configs(tmp_path):
    return Configs(LocalFlowStore(tmp_path / "data"))


def scoped(listing) -> list:
    return [(e["name"], e["scope"]) for e in listing["secrets"]]


def write_config(tmp_path, ws, text):
    """``ws``'s `workspace.yaml`, written whole and renamed over the old one,
    as a save writes it."""
    folder = tmp_path / "data" / ws
    folder.mkdir(parents=True, exist_ok=True)
    fresh = folder / (CONFIG_FILE + ".new")
    fresh.write_text(text, encoding="utf-8")
    fresh.replace(folder / CONFIG_FILE)


def mapping(tmp_path, ws, **entries):
    write_config(tmp_path, ws, json.dumps({"secrets": {"entries": entries}}))


def test_a_view_holds_the_global_secrets_and_its_own_never_another_workspaces(tmp_path):
    make_secret(tmp_path, "shared", password="glob-111", _allowed_urls=A)
    mapped = MappedSource(
        {
            "a": {"mine": ([A], {"password": "mine-222"})},
            "b": {"theirs": ([A], {"password": "their-333"})},
        }
    )
    cat = Catalogue([FilesystemSource(tmp_path)], workspace_sources=[mapped])
    assert scoped(cat.view("a").listing()) == [
        ("mine", "workspace"),
        ("shared", "global"),
    ]
    assert cat.view("a").entry("mine")["workspace"] == "a"
    assert cat.view("a").entry("theirs") is None
    assert cat.shared_view().entry("mine") is None
    assert cat.view("a").value("mine", "password") == "mine-222"


def test_a_view_needs_a_workspace_name(tmp_path):
    make_secret(tmp_path, "shared", password="glob-111", _allowed_urls=A)
    cat = Catalogue([FilesystemSource(tmp_path)])
    with pytest.raises(ValueError, match="a secrets view needs a workspace name"):
        cat.view("")
    assert scoped(cat.shared_view().listing()) == [("shared", "global")]


def test_a_clash_leaves_the_global_secret_whole_and_refuses_the_workspaces(tmp_path):
    make_secret(tmp_path, "shared", password="glob-111", _allowed_urls=A)
    alone = Catalogue([FilesystemSource(tmp_path)]).view("a").entry("shared")
    mapped = MappedSource(
        {"a": {"shared": (["https://b.example.com"], {"pin": "ws-444"})}}
    )
    view = Catalogue([FilesystemSource(tmp_path)], workspace_sources=[mapped]).view("a")
    assert view.entry("shared") == alone
    assert view.value("shared", "pin") is None
    assert scoped(view.listing()) == [("shared", "global"), ("shared", "workspace")]
    assert view.own()[0]["refused"] == (
        "a global secret is named `shared`: rename this one in the workspace's config"
    )


def test_a_global_secret_added_later_refuses_the_workspaces_at_the_next_view(tmp_path):
    mapped = MappedSource({"a": {"app": ([A], {"password": "ws-555"})}})
    cat = Catalogue(
        [FilesystemSource(tmp_path)], clock=lambda: clock[0], workspace_sources=[mapped]
    )
    assert cat.view("a").entry("app")["scope"] == "workspace"
    make_secret(tmp_path, "app", password="glob-666", _allowed_urls=A)
    clock[0] += secrets.CACHE_SECONDS + 1
    view = cat.view("a")
    assert view.entry("app")["scope"] == "global"
    assert view.value("app", "password") == "glob-666"


def test_a_workspace_change_is_seen_at_the_next_view(tmp_path):
    mapped = MappedSource({"a": {"app": ([A], {"password": "one-777"})}})
    cat = Catalogue([], clock=lambda: clock[0], workspace_sources=[mapped])
    before = cat.view("a").revision()
    mapped.change({"a": {"app": (["https://b.example.com"], {"password": "one-777"})}})
    view = cat.view("a")
    assert view.entry("app")["allowed_urls"] == ["https://b.example.com"]
    assert view.revision() != before


def test_a_global_token_that_moves_rebuilds_inside_the_cache(tmp_path):
    make_secret(tmp_path, "app", password="tok-888", _allowed_urls=A)
    token = ["one"]

    class Tokened(FilesystemSource):
        def token(self):
            return token[0]

    cat = Catalogue([Tokened(tmp_path)], clock=lambda: clock[0])
    before = cat.view("a").revision()
    make_secret(tmp_path, "later", password="tok-999", _allowed_urls=A)
    assert cat.view("a").entry("later") is None
    token[0] = "two"
    view = cat.view("a")
    assert view.entry("later") is not None and view.revision() != before


def test_without_a_token_the_global_part_waits_for_the_cache(tmp_path):
    cat = Catalogue([FilesystemSource(tmp_path)], clock=lambda: clock[0])
    cat.view("a")
    make_secret(tmp_path, "later", password="tok-999", _allowed_urls=A)
    assert cat.view("a").entry("later") is None
    clock[0] += secrets.CACHE_SECONDS + 1
    assert cat.view("a").entry("later") is not None


def test_a_view_reads_each_token_once_however_many_keys_it_reads(tmp_path):
    make_secret(tmp_path, "g", user="g-user-1", password="g-pass-1", _allowed_urls=A)
    calls = []

    class Tokened(FilesystemSource):
        def token(self):
            calls.append(1)
            return "one"

    mapped = MappedSource(
        {"a": {"w": ([A], {"user": "w-user-1", "password": "w-pass-1"})}}
    )
    view = Catalogue([Tokened(tmp_path)], workspace_sources=[mapped]).view("a")
    view.leashed(), view.forms_for(A), view.revision(), view.value("g", "password")
    assert (len(calls), mapped.tokens) == (1, 1)


def test_a_token_that_raises_fails_the_view_even_with_a_good_one_cached(tmp_path):
    class Broken(FilesystemSource):
        broken = False

        def token(self):
            if self.broken:
                raise OSError("store unreachable")
            return 0

    glob = Broken(tmp_path)
    mapped = MappedSource({"a": {"app": ([A], {"password": "ws-1"})}})
    cat = Catalogue([glob], clock=lambda: clock[0], workspace_sources=[mapped])
    assert cat.view("a").entry("app")["scope"] == "workspace"
    glob.broken = True
    with pytest.raises(OSError):
        cat.view("a")
    glob.broken = False
    assert cat.view("a").entry("app")["scope"] == "workspace"
    mapped.broken = True
    with pytest.raises(OSError):
        cat.view("a")


def test_a_key_moved_to_another_file_moves_the_revision(tmp_path):
    mapped = MappedSource({"a": {"app": ([A], {"password": "ws-1"})}})
    cat = Catalogue([], clock=lambda: clock[0], workspace_sources=[mapped])
    before = cat.view("a").revision()
    mapped.paths[("a", "app", "password")] = "/elsewhere/password"
    mapped.change(mapped.mapped)
    assert cat.view("a").revision() != before


def test_nothing_usable_is_empty_and_nothing_at_all_is_off(tmp_path):
    make_secret(tmp_path, "bare", password="bare-123")  # no leash: refused
    mapped = MappedSource({"a": {"app": ([A], {"password": "ws-321"})}})
    assert Catalogue([FilesystemSource(tmp_path)]).view("b").empty
    assert not Catalogue([FilesystemSource(tmp_path)]).view("b").off
    cat = Catalogue([], workspace_sources=[mapped])
    assert cat.active and cat.view("b").off and not cat.view("a").off
    assert not Catalogue([]).active


def test_a_workspace_secret_naming_no_site_is_told_to_fix_its_workspace_yaml():
    mapped = MappedSource({"a": {"app": ([], {"password": "ws-1"})}})
    entry = Catalogue([], workspace_sources=[mapped]).view("a").entry("app")
    assert entry["refused"] == (
        "its allowed sites do not parse, so it cannot be used: fix "
        "`secrets.entries.app.allowed_urls` in a/workspace.yaml, which names no usable site."
    )


# ---- the mapping kind: a workspace.yaml's secrets.entries --------------------


def connections(environ=None):
    """kubed-mcp's connections, reading ``environ`` for an `env://` key."""
    return quick(environ=environ or {}).connections


def mapped_catalogue(configs, environ=None):
    return Catalogue(
        [],
        clock=lambda: clock[0],
        workspace_sources=WorkspaceMappings.build(
            SecretsSettings(),
            config_file=None,
            configs=configs,
            connections=connections(environ),
        ),
    )


def test_a_mapped_file_is_a_secret_of_its_workspace_alone(tmp_path, configs):
    key = tmp_path / "pw"
    key.write_text("mapped-123\n")
    mapping(
        tmp_path,
        "a",
        app={"allowed_urls": [A], "keys": {"password": {"file": str(key)}}},
    )
    catalogue = secrets.from_settings(
        SecretsSettings(), None, configs, connections=connections()
    )
    assert catalogue.active
    entry = catalogue.view("a").entry("app")
    assert entry["origins"] == [{"source": "workspace", "location": "a/workspace.yaml"}]
    assert (entry["scope"], entry["workspace"]) == ("workspace", "a")
    assert catalogue.view("a").value("app", "password") == "mapped-123"
    assert catalogue.view("b").entry("app") is None


def test_a_saved_mapping_is_seen_at_the_next_view(tmp_path, configs):
    mapping(tmp_path, "a", app={"allowed_urls": [A], "keys": {"p": {"env": "P"}}})
    catalogue = mapped_catalogue(configs)
    assert catalogue.view("a").entry("app")["allowed_urls"] == [A]
    mapping(
        tmp_path,
        "a",
        app={"allowed_urls": ["https://b.example.com"], "keys": {"p": {"env": "P"}}},
    )
    assert catalogue.view("a").entry("app")["allowed_urls"] == ["https://b.example.com"]


def test_a_rotated_mapped_file_moves_the_revision(tmp_path, configs):
    key = tmp_path / "pw"
    key.write_text("mapped-123\n")
    mapping(
        tmp_path,
        "a",
        app={"allowed_urls": [A], "keys": {"password": {"file": str(key)}}},
    )
    catalogue = mapped_catalogue(configs)
    before = catalogue.view("a").revision()
    fresh = tmp_path / "pw.new"
    fresh.write_text("mapped-456\n")
    fresh.replace(key)
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.view("a").revision() != before


def test_a_refused_config_or_an_unfoldered_name_maps_nothing(tmp_path, configs):
    write_config(tmp_path, "a", "secrets: [")
    catalogue = secrets.from_settings(
        SecretsSettings(), None, configs, connections=connections()
    )
    assert catalogue.view("a").listing()["count"] == 0
    assert catalogue.view("../x").listing()["count"] == 0


def test_a_key_file_that_appears_later_binds(tmp_path, configs):
    """SEC-15: listed missing, then read once it is there."""
    key = tmp_path / "late"
    mapping(tmp_path, "a", app={"allowed_urls": [A], "keys": {"p": {"file": str(key)}}})
    catalogue = mapped_catalogue(configs)
    assert catalogue.view("a").entry("app")["keys_unresolved"] == [
        {"key": "p", "reason": f"file {key} is missing"}
    ]
    assert catalogue.view("a").value("app", "p") is None
    key.write_text("late-123\n")
    assert catalogue.view("a").value("app", "p") == "late-123"
    clock[0] += secrets.CACHE_SECONDS + 1
    assert "keys_unresolved" not in catalogue.view("a").entry("app")


def test_an_env_key_reads_the_environment_the_server_loaded(tmp_path, configs):
    mapping(tmp_path, "a", app={"allowed_urls": [A], "keys": {"p": {"env": "APP_P"}}})
    catalogue = mapped_catalogue(configs, {"APP_P": "env-123"})
    assert catalogue.view("a").value("app", "p") == "env-123"


def _hopping(tmp_path):
    """A workspace `a` whose secret maps `k` through the link `hop`, now at an
    allowed file, and `j` to a plain file; the server's config references
    `token`."""
    (tmp_path / "token").write_text("t0ken-1")
    (tmp_path / "allowed").write_text("allowed-1")
    (tmp_path / "plain").write_text("plain-1")
    (tmp_path / "hop").symlink_to(tmp_path / "allowed")
    configs = Configs(
        LocalFlowStore(tmp_path / "data"),
        denied=server_credentials(
            {"auth.token": f"file://{tmp_path}/token"}, leaves(), tmp_path
        ),
    )
    mapping(
        tmp_path,
        "a",
        app={
            "allowed_urls": [A],
            "keys": {
                "k": {"file": str(tmp_path / "hop")},
                "j": {"file": str(tmp_path / "plain")},
            },
        },
    )
    return mapped_catalogue(configs)


def _repoint(link, at):
    link.unlink()
    link.symlink_to(at)


def test_a_key_the_rule_refuses_at_the_read_is_listed_with_its_reason(tmp_path):
    """SEC-84, SEC-15: the read runs the rule, so a repoint after the load is
    caught; the secret's other key still binds."""
    catalogue = _hopping(tmp_path)
    assert catalogue.view("a").value("app", "k") == "allowed-1"
    _repoint(tmp_path / "hop", tmp_path / "token")
    clock[0] += secrets.CACHE_SECONDS + 1
    view = catalogue.view("a")
    assert view.entry("app")["keys_unresolved"] == [
        {
            "key": "k",
            "reason": "it names one of the server's own credentials "
            "(what auth.token references)",
        }
    ]
    assert (view.value("app", "k"), view.value("app", "j")) == (None, "plain-1")
    _repoint(tmp_path / "hop", tmp_path / "allowed")
    clock[0] += secrets.CACHE_SECONDS + 1
    assert "keys_unresolved" not in catalogue.view("a").entry("app")


def test_a_refused_key_is_logged_once_per_reason(tmp_path, caplog):
    """ERR-30: by its workspace, secret and key, never a path or a value."""
    catalogue = _hopping(tmp_path)
    assert catalogue.view("a").value("app", "k") == "allowed-1"  # loaded, then
    _repoint(tmp_path / "hop", tmp_path / "token")
    caplog.set_level(logging.WARNING)
    for _ in range(10):
        assert catalogue.view("a").value("app", "k") is None
    _repoint(tmp_path / "hop", "/proc/self/environ")
    assert catalogue.view("a").value("app", "k") is None
    warned = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING" and "credentials" in r.getMessage()
    ]
    assert len(warned) == 2
    assert "(what auth.token references)" in warned[0]
    assert "(the server's environment)" in warned[1]
    for line in warned:
        assert line.startswith("workspace a: secret app key k cannot be read: ")
    assert str(tmp_path) not in caplog.text and "t0ken-1" not in caplog.text


def test_a_scrub_reads_its_own_workspaces_secrets_and_never_anothers():
    mapped = MappedSource(
        {
            "a": {"x": ([A], {"password": "alpha-value-1"})},
            "b": {"y": ([A], {"password": "bravo-value-2"})},
        }
    )
    scrubber = Scrubber(Catalogue([], workspace_sources=[mapped]), ttl=60)
    try:
        text = "alpha-value-1 bravo-value-2"
        assert (
            scrubber.resource("a/default", text) == "[secret:x/password] bravo-value-2"
        )
        assert (
            scrubber.resource("b/default", text) == "alpha-value-1 [secret:y/password]"
        )
        assert redaction.scrub(text, scrubber.every("a/default").result(5)) == (
            "[secret:x/password] bravo-value-2"
        )
    finally:
        scrubber.close()


def test_a_workspace_with_nothing_in_scope_gets_the_very_object():
    mapped = MappedSource({"a": {"x": ([A], {"password": "alpha-value-1"})}})
    scrubber = Scrubber(Catalogue([], workspace_sources=[mapped]), ttl=60)
    try:
        value = {"url": f"{A}/", "text": "alpha-value-1"}
        assert scrubber.result("b/default", "b1", value, [A]) == (value, False)
        assert scrubber.result("b/default", "b1", value, [A])[0] is value
    finally:
        scrubber.close()


def test_an_emptied_view_still_masks_what_the_browser_kept():
    mapped = MappedSource({"a": {"x": ([A], {"password": "alpha-value-1"})}})
    scrubber = Scrubber(Catalogue([], workspace_sources=[mapped]), ttl=60)
    try:
        scrubber.opened("a/default", "b1")
        scrubber.build("a/default", "b1", A).result(5)
        mapped.change({})
        shown, _ = scrubber.result("a/default", "b1", {"text": "alpha-value-1"}, [A])
        assert shown == {"text": "[secret:x/password]"}
    finally:
        scrubber.close()


def test_a_slow_read_in_one_workspace_never_serves_another():
    gate = threading.Event()
    entered = threading.Event()
    mapped = MappedSource(
        {
            "a": {"x": ([A], {"password": "alpha-value-1"})},
            "b": {"y": ([A], {"password": "bravo-value-2"})},
        },
        gate={"a": gate},
        entered={"a": entered},
    )
    scrubber = Scrubber(Catalogue([], workspace_sources=[mapped]), ttl=60)
    slow = threading.Thread(target=scrubber.resource, args=("a/default", "x"))
    slow.start()
    try:
        assert entered.wait(5), "a's leashed read never started"
        assert scrubber.resource("b/default", "bravo-value-2") == "[secret:y/password]"
    finally:
        gate.set()
        slow.join(5)
        scrubber.close()


def test_a_token_that_raises_fails_the_scrub_closed(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    make_secret(tmp_path, "g", password="glob-111", _allowed_urls=A)

    class Broken(FilesystemSource):
        def token(self):
            raise OSError("store unreachable glob-111")

    scrubber = Scrubber(Catalogue([Broken(tmp_path)]), ttl=60)
    try:
        with pytest.raises(faults.ScrubFailed):
            scrubber.result("a/default", "b1", {"text": "x"}, [A])
        with pytest.raises(faults.ScrubFailed):
            scrubber.resource("a/default", "x")
        assert "glob-111" not in caplog.text
    finally:
        scrubber.close()


# ---- binds take the view of their workspace ----------------------------------


def test_a_bind_types_its_own_workspaces_secret_and_no_one_elses():
    mapped = MappedSource({"a": {"x": ([A], {"password": "alpha-value-1"})}})
    cat = Catalogue([], workspace_sources=[mapped])
    ref = {"secret": {"name": "x", "key": "password"}, "selector": {"css": "#p"}}
    given, _ = binding.bind_into(ref, cat, f"{A}/login", "write", workspace="a")
    assert given[binding.SUPPLIES] == "alpha-value-1"
    with pytest.raises(
        secrets.Refused, match="secrets are not enabled for this workspace"
    ):
        binding.bind_into(ref, cat, f"{A}/login", "write", workspace="b")


def test_a_bound_write_reads_the_view_of_its_workspace():
    from .test_secrets import write_host

    mapped = MappedSource({"a": {"x": ([A], {"password": "alpha-value-1"})}})
    typed = []
    actions = SimpleNamespace(
        page=lambda _sid: {"url": f"{A}/login"},
        write=lambda _sid, text, **_: (
            typed.append(text) or {"value": None, "url": f"{A}/login"}
        ),
    )
    secrets.perform_write(
        Catalogue([], workspace_sources=[mapped]),
        actions,
        write_host(),
        "a/default",
        {"selector": {"css": "#p"}, "secret": {"name": "x", "key": "password"}},
    )
    assert typed == ["alpha-value-1"]


def test_a_workspace_whose_view_cannot_be_built_is_left_out_of_the_admin_listing(
    tmp_path, caplog
):
    make_secret(tmp_path, "shared", password="glob-111", _allowed_urls=A)
    mapped = MappedSource({"a": {"y": ([A], {"k": "ay-1"})}})
    mapped.broken = True
    listed = Catalogue(
        [FilesystemSource(tmp_path)], workspace_sources=[mapped]
    ).listing_all(["a"])
    assert [(e["name"], e["scope"]) for e in listed["secrets"]] == [
        ("shared", "global")
    ]
    assert "workspace a cannot be listed" in caplog.text


def test_a_global_failure_mid_listing_fails_the_listing_not_the_workspaces(tmp_path):
    make_secret(tmp_path, "g", password="glob-111", _allowed_urls=A)

    class Breaks(FilesystemSource):
        calls = 0

        def token(self):
            self.calls += 1
            if self.calls > 1:
                raise OSError("store unreachable")
            return 0

    mapped = MappedSource(
        {
            "a": {"x": ([A], {"password": "ws-a-1"})},
            "b": {"y": ([A], {"password": "ws-b-1"})},
        }
    )
    cat = Catalogue(
        [Breaks(tmp_path)], clock=lambda: clock[0], workspace_sources=[mapped]
    )
    with pytest.raises(OSError):
        cat.listing_all(["a", "b"])
