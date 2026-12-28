"""A workspace's own config: the file `workspace.yaml` in its folder.

Read through the store's layout, while the server runs, through a cache keyed
by the file's revision. A file that does not parse or validate is held as
refused, with its reason, so the server can refuse the workspace until an admin
fixes it.
"""

import json
import logging
import os
import shutil

import kubed.mcp
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from kubed.selenium_flow import config as settings
from kubed.selenium_flow import faults
from kubed.selenium_flow.flows.store import LocalFlowStore
from kubed.selenium_flow.names import InvalidName
from kubed.selenium_flow.workspace import config as config_module
from kubed.selenium_flow.workspace.config import CONFIG_FILE, Configs, Denied
from kubed.selenium_flow.workspace.keepers import ConfigKeeper, Keepers
from kubed.selenium_flow.workspace.store import MemoryStore, RedisStore, Workspace

from .conftest import TOKEN, log_lines
from .fakes import FakeRedis, record_of, seated

pytestmark = pytest.mark.unit

NAME = "desktop"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def configs(tmp_path):
    return Configs(LocalFlowStore(tmp_path))


def write(tmp_path, text, name=NAME):
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    path = folder / CONFIG_FILE
    path.write_text(text, encoding="utf-8")
    return path


# ---- reading -----------------------------------------------------------------


def test_a_workspace_with_no_file_has_no_config(configs):
    loaded = configs.load(NAME)
    assert (loaded.config, loaded.error) == (None, None)
    assert configs.rows(loaded) == {
        "flows.global": {"value": None, "source": "default"},
        "secrets.entries": {"value": None, "source": "default"},
        "sites.allow": {"value": None, "source": "default"},
        "sites.block": {"value": None, "source": "default"},
    }


def test_no_data_dir_is_no_config():
    configs = Configs(None)
    assert configs.load(NAME).config is None
    assert configs.load(NAME).error is None
    assert configs.kept(NAME) is False


def test_a_file_sets_its_rows_and_says_so(configs, tmp_path):
    write(
        tmp_path,
        "flows:\n  global:\n  - shop,login\n  - admin\n"
        "sites:\n  allow: [example.com., '*.example.org', 'localhost:8080']\n"
        "  block: [bad.example.org]\n",
    )
    loaded = configs.load(NAME)
    assert loaded.error is None
    assert configs.rows(loaded) == {
        "flows.global": {"value": ["shop,login", "admin"], "source": "workspace"},
        "secrets.entries": {"value": None, "source": "default"},
        "sites.allow": {
            "value": ["example.com.", "*.example.org", "localhost:8080"],
            "source": "workspace",
        },
        "sites.block": {"value": ["bad.example.org"], "source": "workspace"},
    }


def test_a_json_object_reads_too(configs, tmp_path):
    write(tmp_path, json.dumps({"flows": {"global": ["shop"]}}))
    assert configs.rows(configs.load(NAME))["flows.global"]["value"] == ["shop"]


def test_an_empty_file_is_a_config_with_every_default(configs, tmp_path):
    write(tmp_path, "")
    loaded = configs.load(NAME)
    assert loaded.error is None and loaded.config is not None
    assert configs.rows(loaded)["flows.global"]["source"] == "default"


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("colour: blue\n", "colour"),
        ("flows:\n  colour: blue\n", "flows.colour"),
        ("flows:\n  global: [a]\n  password: hunter2\n", "flows.password"),
    ],
)
def test_an_unknown_key_at_any_level_is_refused_naming_it(
    configs, tmp_path, text, named
):
    write(tmp_path, text)
    loaded = configs.load(NAME)
    assert loaded.config is None
    assert f"`{named}`" in loaded.error
    assert "hunter2" not in loaded.error, "a refusal never quotes a value"


@pytest.mark.parametrize(
    "text",
    [
        "- a\n- b\n",
        "just words\n",
        "flows: [a]\n",
        "flows:\n  global: shop\n",
        "flows:\n  global:\n  - ''\n",
        "flows:\n  global:\n  - '   '\n",
        "flows:\n  global:\n  - 3\n",
    ],
)
def test_a_file_of_the_wrong_shape_is_refused(configs, tmp_path, text):
    write(tmp_path, text)
    loaded = configs.load(NAME)
    assert loaded.config is None and loaded.error


@pytest.mark.parametrize(
    ("text", "says"),
    [  # WS-99's sentences, word for word
        (
            "sites:\n  block: ['*.192.0.2.1']\n",
            "sites.block: '*.192.0.2.1' puts *. before an address; write the address",
        ),
        (
            "sites:\n  block: ['*.[::1]']\n",
            "sites.block: '*.[::1]' puts *. before an address; write the address",
        ),
        (
            "sites:\n  allow: ['*.127.1']\n",
            "sites.allow: '*.127.1' puts *. before an address; write the address",
        ),
        (
            "sites:\n  allow: []\n",
            "sites.allow is empty: leave it out to allow every site",
        ),
        ("sites:\n  block: []\n", "sites.block is empty: leave it out to block none"),
        (
            "sites:\n  allow: [https://example.com]\n",
            "sites.allow: 'https://example.com' has a scheme; write example.com: "
            "a site matches http and https alike",
        ),
        (
            "sites:\n  allow: [example.com/x]\n",
            "sites.allow: 'example.com/x' has a path; write example.com: "
            "a list holds sites only",
        ),
        ("sites:\n  allow: [a..b]\n", "sites.allow: 'a..b' is not a host name"),
        (
            "sites:\n  allow: example.com\n",
            "sites.allow must be a list of sites, such as [example.com, *.example.com]",
        ),
        (
            "sites:\n  allow: ['*']\n",
            "sites.allow: '*' matches every site; leave sites.allow out to allow "
            "every site",
        ),
        (
            "sites:\n  block: ['*']\n",
            "sites.block: '*' matches every site; list the sites to allow in "
            "sites.allow",
        ),
        (
            "sites:\n  colour: x\n",
            f"`sites.colour` is not a setting {CONFIG_FILE} holds: it holds "
            "flows.global, secrets.entries, sites.allow, sites.block",
        ),
        (
            "sites:\n  allow: [a..b, 'https://x.example']\n",
            "sites.allow: 'a..b' is not a host name; sites.allow: 'https://x.example' "
            "has a scheme; write x.example: a site matches http and https alike",
        ),
    ],
)
def test_a_sites_list_is_refused_saying_why(text, says):
    with pytest.raises(ValueError) as refused:
        config_module.parse(text)
    assert str(refused.value) == says


def test_yaml_that_does_not_parse_is_refused_with_where_not_what(configs, tmp_path):
    write(tmp_path, "flows:\n  global: [secret-value\n")
    loaded = configs.load(NAME)
    assert loaded.config is None
    assert "line" in loaded.error
    assert "secret-value" not in loaded.error


def test_a_file_that_is_a_link_is_refused_not_followed(configs, tmp_path):
    elsewhere = tmp_path / "elsewhere.yaml"
    elsewhere.write_text("flows:\n  global: [a]\n")
    (tmp_path / NAME).mkdir()
    (tmp_path / NAME / CONFIG_FILE).symlink_to(elsewhere)
    loaded = configs.load(NAME)
    assert loaded.config is None and loaded.error


def test_a_name_that_cannot_be_a_folder_is_refused(configs):
    with pytest.raises(InvalidName):
        configs.load("../escape")


def test_a_row_that_is_not_a_tag_filter_is_refused_naming_it(configs, tmp_path):
    write(tmp_path, "flows:\n  global:\n  - shop\n  - 'Not A Tag!'\n")
    error = configs.load(NAME).error
    assert "`flows.global`" in error and "Not A Tag!" in error


# ---- secrets -----------------------------------------------------------------


def mapped(**entry):
    return json.dumps({"secrets": {"entries": {"app": entry}}})


LEASH = ["https://app.example.com"]


def test_a_mapping_is_a_row_of_names_paths_and_sites_never_a_value(configs, tmp_path):
    write(
        tmp_path,
        mapped(
            description="The app's admin",
            allowed_urls=LEASH,
            keys={
                "password": "file:///mnt/app/password",
                "token": {"value": "env://APP_TOKEN", "masked": False},
                # The scheme in any case, held lowercased (SEC-76).
                "pin": "FILE:///mnt/app/pin",
            },
        ),
    )
    assert configs.rows(configs.load(NAME))["secrets.entries"] == {
        "value": {
            "app": {
                "description": "The app's admin",
                "allowed_urls": ["https://app.example.com"],
                "keys": {
                    "password": {"from": "file", "path": "/mnt/app/password"},
                    "token": {"from": "env", "name": "APP_TOKEN", "masked": False},
                    "pin": {"from": "file", "path": "/mnt/app/pin"},
                },
            }
        },
        "source": "workspace",
    }


NO_VALUE = (
    "key `k` takes `env://<NAME>` or `file://<path>`: "
    "a workspace never holds a secret's value"
)
SHAPE = (
    "key `k` is a reference, `env://<NAME>` or `file://<path>`, "
    "or `{value: <reference>, masked: <boolean>}`"
)


@pytest.mark.parametrize(
    ("key", "says"),
    [
        ("env://N", None),
        ("file:///p", None),
        ({"value": "env://N", "masked": False}, None),
        ("FILE:///p", None),
        (
            {"file": "/p"},
            "key `k`: `{file: <path>}` is no longer read: write `file://<path>`",
        ),
        (
            {"env": "N"},
            "key `k`: `{env: <NAME>}` is no longer read: write `env://<NAME>`",
        ),
        ("hunter2", NO_VALUE),
        ({"value": "hunter2"}, NO_VALUE),
        (
            "https://example.com/x",
            "key `k`: a workspace reads only `env://` and `file://`",
        ),
        ({"masked": False}, SHAPE),
        ({"value": "env://N", "other": 1}, SHAPE),
        ({"value": 3}, SHAPE),
        ({"value": "env://N", "masked": "no"}, SHAPE),
        ([], SHAPE),
    ],
)
def test_a_key_takes_a_reference_and_refuses_every_other_form(
    configs, tmp_path, key, says
):
    """SEC-76: each clause names the key, never what it holds."""
    write(tmp_path, mapped(allowed_urls=LEASH, keys={"k": key}))
    loaded = configs.load(NAME)
    if says is None:
        assert loaded.error is None
    else:
        assert loaded.error == f"`secrets.entries.app.keys`: {says}"


@pytest.mark.parametrize(
    ("entry", "where", "says"),
    [
        (
            {
                "allowed_urls": LEASH,
                "keys": {"password": "file:///p"},
                "colour": "red",
            },
            "secrets.entries.app.colour",
            "not a field of a workspace secret",
        ),
        (
            {"keys": {"password": "file:///p"}},
            "secrets.entries.app.allowed_urls",
            "required",
        ),
        (
            {"allowed_urls": [], "keys": {"password": "file:///p"}},
            "secrets.entries.app.allowed_urls",
            "names no site",
        ),
        (
            {
                "allowed_urls": ["https://app.example.com/login"],
                "keys": {"password": "file:///p"},
            },
            "secrets.entries.app.allowed_urls",
            "not a bare origin",
        ),
        (
            {"allowed_urls": LEASH, "keys": {}},
            "secrets.entries.app.keys",
            "names no key",
        ),
    ],
)
def test_a_mapping_the_server_could_not_hold_safely_is_refused_naming_where(
    configs, tmp_path, entry, where, says
):
    write(tmp_path, mapped(**entry))
    loaded = configs.load(NAME)
    assert loaded.config is None
    assert f"`{where}`" in loaded.error and says in loaded.error
    assert "hunter2" not in loaded.error
    assert "FromFile" not in loaded.error


def test_save_asks_the_guard_before_it_writes(configs, tmp_path):
    path = write(tmp_path, "flows:\n  global: [shop]\n")

    def guard(name, config):
        assert name == NAME and "app" in config.secrets.entries
        raise ValueError("refused by the guard")

    configs.guard = guard
    with pytest.raises(ValueError, match="refused by the guard"):
        configs.save(NAME, mapped(allowed_urls=LEASH, keys={"p": "file:///p"}))
    assert path.read_text() == "flows:\n  global: [shop]\n"


DENIED_WHICH = "the service-account token"


def _refusing(denied):
    return Configs(
        LocalFlowStore(denied.parent / "store"),
        denied=Denied(
            paths=((denied.resolve(), DENIED_WHICH),),
            envs=(("AUTH_TOKEN", "the server's auth.token"),),
        ),
    )


@pytest.fixture
def sa(tmp_path):
    folder = tmp_path / "denied"
    folder.mkdir()
    (folder / "token").write_text("t")
    (tmp_path / "elsewhere").mkdir()
    return folder


@pytest.mark.parametrize("how", ["symlink", "dotdot", "relative"])
def test_a_path_trick_into_a_denied_directory_is_refused(
    tmp_path, sa, monkeypatch, how
):
    configs = _refusing(sa)
    if how == "symlink":
        (tmp_path / "link").symlink_to(sa / "token")
        ref = str(tmp_path / "link")
    elif how == "dotdot":
        ref = f"{tmp_path}/elsewhere/../denied/token"
    else:
        monkeypatch.chdir(tmp_path / "elsewhere")
        ref = "../denied/token"
    with pytest.raises(ValueError) as refused:
        configs.save(NAME, mapped(allowed_urls=LEASH, keys={"k": f"file://{ref}"}))
    assert str(refused.value) == (
        "`secrets.entries.app.keys.k`: it names one of the server's own credentials "
        "(the service-account token), so a workspace cannot map it"
    )
    assert not (tmp_path / "store" / NAME / CONFIG_FILE).exists()


def test_a_key_on_a_secret_volume_stays_denied_after_the_secret_is_updated(tmp_path):
    """Kubelet's layout: ``key -> ..data/key``, ``..data -> ..<stamp>``. An update
    points ``..data`` at a new folder and deletes the old one, after boot."""
    volume = tmp_path / "volume"
    (volume / "..2026_12_01").mkdir(parents=True)
    (volume / "..2026_12_01" / "key").write_text("old")
    (volume / "..data").symlink_to("..2026_12_01")
    (volume / "key").symlink_to("..data/key")
    configs = Configs(
        LocalFlowStore(tmp_path / "store"),
        denied=config_module.server_credentials(
            {"secrets.temp.key": f"file://{volume / 'key'}"}, settings.leaves()
        ),
    )
    (volume / "..2026_12_02").mkdir()
    (volume / "..2026_12_02" / "key").write_text("new")
    (volume / "..data").unlink()
    (volume / "..data").symlink_to("..2026_12_02")
    shutil.rmtree(volume / "..2026_12_01")
    with pytest.raises(ValueError, match=r"\(what secrets\.temp\.key references\)"):
        configs.save(
            NAME, mapped(allowed_urls=LEASH, keys={"k": f"file://{volume / 'key'}"})
        )


def _which(denied, env):
    """What ``denied`` calls a mapping of the variable ``env``, or None."""
    text = mapped(allowed_urls=LEASH, keys={"k": f"env://{env}"})
    refused = denied.refusal(config_module.parse(text))
    if refused is None:
        return None
    assert refused.startswith("`secrets.entries.app.keys.k`: ")
    return refused.split("credentials (", 1)[1].split("), so", 1)[0]


def test_the_env_names_denied_are_what_the_settings_tab_hides():
    """SEC-84: what the schema marks sensitive, and what CFG-59 hides in part."""
    denied = config_module.server_credentials({}, settings.leaves())
    assert {
        env: _which(denied, env)
        for env in (
            "AUTH_TOKEN",
            "REDIS_PASSWORD",
            "LIVE_PASSWORD",
            "TELEMETRY_PROFILES",
            "GRID_URL",
            "GRID_CONSOLE_URL",
            "PUBLIC_BASE_URL",
            "OIDC_ISSUER",
            "OIDC_JWKS_URI",
            "SESSION_CAPABILITIES",
            "LINK_TTL",
        )
    } == {
        "AUTH_TOKEN": "the server's auth.token",
        "REDIS_PASSWORD": "the server's redis.password",
        "LIVE_PASSWORD": "the server's live.password",
        "TELEMETRY_PROFILES": "the server's telemetry.profiles",
        "GRID_URL": "the server's grid.url",
        "GRID_CONSOLE_URL": "the server's grid.console_url",
        "PUBLIC_BASE_URL": "the server's server.public_base_url",
        "OIDC_ISSUER": "the server's oidc.issuer",
        "OIDC_JWKS_URI": "the server's oidc.jwks_uri",
        "SESSION_CAPABILITIES": "the server's session.capabilities",
        "LINK_TTL": None,
    }


def test_every_otel_variable_is_denied():
    """SEC-84: the prefix is matched with its case, as an env name is."""
    denied = config_module.server_credentials({}, settings.leaves())
    assert {
        env: _which(denied, env)
        for env in (
            "OTEL_EXPORTER_OTLP_HEADERS",
            "OTEL_SERVICE_NAME",
            "MY_OTEL_X",
            "OTELX",
            "otel_x",
        )
    } == {
        "OTEL_EXPORTER_OTLP_HEADERS": "the server's telemetry",
        "OTEL_SERVICE_NAME": "the server's telemetry",
        "MY_OTEL_X": None,
        "OTELX": None,
        "otel_x": None,
    }


def test_a_sensitive_item_added_to_the_schema_is_denied_with_no_list_edited():
    @kubed.mcp.config("vault")
    class VaultSettings(settings.Section):
        token: SecretStr | None = kubed.mcp.Field(
            None, env="VAULT_TOKEN", arg="--vault-token"
        )

    sections = {**settings.SECTION_CLASSES, "vault": VaultSettings}
    denied = config_module.server_credentials({}, settings.leaves(sections))
    assert _which(denied, "VAULT_TOKEN") == "the server's vault.token"


def test_a_near_miss_is_not_refused_and_saves(tmp_path, sa):
    configs = _refusing(sa)
    (tmp_path / "deniedX").mkdir()
    text = mapped(
        allowed_urls=LEASH,
        keys={
            "a": f"file://{tmp_path / 'deniedX' / 'token'}",
            "b": "env://AUTH_TOKEN_X",
        },
    )
    configs.save(NAME, text)
    assert configs.read_text(NAME) == text


def test_a_path_that_cannot_resolve_is_refused_on_save_and_load(tmp_path, sa):
    configs = _refusing(sa)
    text = mapped(allowed_urls=LEASH, keys={"k": "file://a\u0000b"})
    assert "\\u0000" in text
    clause = (
        "`secrets.entries.app.keys.k`: it names a path the server cannot resolve, "
        "so a workspace cannot map it"
    )
    with pytest.raises(ValueError) as refused:
        configs.save(NAME, text)
    assert str(refused.value) == clause
    (tmp_path / "store").mkdir()
    write(tmp_path / "store", text)
    assert configs.load(NAME).error == clause


OWN = "it names one of the server's own credentials ({})"


@pytest.mark.parametrize("how", ["dotdot", "relative", "symlink"])
def test_the_rule_resolves_the_path_itself(tmp_path, how):
    """SEC-84: the rule never trusts the URL as written."""
    (tmp_path / "token").write_text("t")
    (tmp_path / "ok").mkdir()
    (tmp_path / "hop").symlink_to(tmp_path / "token")
    denied = config_module.server_credentials(
        {"auth.token": f"file://{tmp_path}/token"}, settings.leaves(), tmp_path
    )
    url = {
        "dotdot": f"file://{tmp_path}/ok/../token",
        # Against the server's working directory, not this process's.
        "relative": "file://./token",
        "symlink": f"file://{tmp_path}/hop",
    }[how]
    assert denied.rule(url) == OWN.format("what auth.token references")
    assert denied.rule(f"file://{tmp_path}/token2") is None


@pytest.mark.parametrize("fds", ["/proc/self/fd", "/dev/fd"])
def test_a_deleted_file_held_open_is_refused(tmp_path, fds):
    """Its fd resolves to `<path> (deleted)`, yet opens the live file."""
    held = tmp_path / "held"
    held.write_text("t")
    denied = config_module.server_credentials({}, settings.leaves(), tmp_path)
    with held.open() as f:
        held.unlink()
        reason = denied.rule(f"file://{fds}/{f.fileno()}")
    assert reason == "it names a path the server cannot resolve"


def test_a_path_the_rule_cannot_resolve_is_refused(tmp_path):
    (tmp_path / "x").symlink_to(tmp_path / "y")
    (tmp_path / "y").symlink_to(tmp_path / "x")
    denied = config_module.server_credentials({}, settings.leaves(), tmp_path)
    unresolvable = "it names a path the server cannot resolve"
    assert denied.rule("file:///a\x00b") == unresolvable
    assert denied.rule(f"file://{tmp_path}/x") == unresolvable


def test_the_rule_matches_any_case_and_refuses_other_schemes():
    denied = config_module.server_credentials({}, settings.leaves())
    assert {
        url: denied.rule(url)
        for url in (
            "ENV://AUTH_TOKEN",
            "env://OTEL_EXPORTER_OTLP_HEADERS",
            "https://example.com/x",
            "env://AUTH_TOKEN_2",
        )
    } == {
        "ENV://AUTH_TOKEN": OWN.format("the server's auth.token"),
        "env://OTEL_EXPORTER_OTLP_HEADERS": OWN.format("the server's telemetry"),
        "https://example.com/x": "a workspace reads only `env://` and `file://`",
        "env://AUTH_TOKEN_2": None,
    }


def test_kept_names_are_the_workspaces_with_a_config(configs, tmp_path):
    write(tmp_path, "", name="b")
    write(tmp_path, "", name="a")
    (tmp_path / "c").mkdir()
    write(tmp_path, "", name="global")
    assert configs.kept_names() == ["a", "b"]
    assert Configs(None).kept_names() == []


# ---- the cache -----------------------------------------------------------------


def test_a_warm_read_opens_nothing(configs, tmp_path, monkeypatch):
    write(tmp_path, "flows:\n  global: [a]\n")
    first = configs.load(NAME)
    opened = []
    real = config_module.open_regular
    monkeypatch.setattr(
        config_module, "open_regular", lambda path: opened.append(path) or real(path)
    )
    assert configs.load(NAME) is first
    assert opened == []


def test_a_refused_file_is_cached_too(configs, tmp_path, monkeypatch):
    write(tmp_path, "colour: blue\n")
    first = configs.load(NAME)
    monkeypatch.setattr(
        config_module, "open_regular", lambda path: pytest.fail("read again")
    )
    assert configs.load(NAME) is first


def test_an_edit_on_disk_is_seen_at_the_next_read(configs, tmp_path):
    path = write(tmp_path, "flows:\n  global: [a]\n")
    assert configs.load(NAME).error is None
    path.write_text("colour: blue\n")
    assert configs.load(NAME).error
    path.write_text("flows:\n  global: [b]\n")
    assert configs.rows(configs.load(NAME))["flows.global"]["value"] == ["b"]


def test_an_edit_in_the_same_clock_tick_is_seen(configs, tmp_path):
    """Same mtime, different size: the revision carries size and inode beside it."""
    path = write(tmp_path, "flows:\n  global: [a]\n")
    stamp = path.stat().st_mtime_ns
    assert configs.load(NAME).error is None
    path.write_text("colour: blue, green\n")
    os.utime(path, ns=(stamp, stamp))
    assert configs.load(NAME).error


def test_a_removed_file_is_no_config_again(configs, tmp_path):
    path = write(tmp_path, "colour: blue\n")
    assert configs.load(NAME).error
    path.unlink()
    assert configs.load(NAME).error is None


def test_a_refused_file_is_logged_once_per_revision(configs, tmp_path):
    path = write(tmp_path, "colour: blue\n")
    with log_lines(config_module.log.name) as lines:
        configs.load(NAME)
        configs.load(NAME)
        path.write_text("colour: red, and more\n")
        configs.load(NAME)
        configs.load(NAME)
    warnings = [m for level, m, _ in lines if level == logging.WARNING]
    assert len(warnings) == 2
    assert all(NAME in m and "`colour`" in m for m in warnings)


# ---- writing -------------------------------------------------------------------


def test_save_writes_the_text_as_given(configs, tmp_path):
    text = "# offered here\nflows:\n  global:\n  - shop  # the store\n"
    configs.save(NAME, text)
    assert (tmp_path / NAME / CONFIG_FILE).read_text() == text
    assert configs.read_text(NAME) == text
    assert configs.kept(NAME)


def test_save_refuses_text_that_does_not_validate_and_keeps_the_file(configs, tmp_path):
    configs.save(NAME, "flows:\n  global: [a]\n")
    with pytest.raises(ValueError, match="`colour`"):
        configs.save(NAME, "colour: blue\n")
    assert configs.read_text(NAME) == "flows:\n  global: [a]\n"


def test_save_replaces_the_file_whole(configs, tmp_path, monkeypatch):
    """A new file renamed over the old: a reader holding the old inode never
    sees half of the new text."""
    configs.save(NAME, "flows:\n  global: [a]\n")
    before = (tmp_path / NAME / CONFIG_FILE).stat().st_ino
    configs.save(NAME, "flows:\n  global: [b]\n")
    assert (tmp_path / NAME / CONFIG_FILE).stat().st_ino != before
    assert [p.name for p in (tmp_path / NAME).iterdir()] == [CONFIG_FILE]


def test_remove_takes_the_file(configs, tmp_path):
    configs.save(NAME, "flows: {}\n")
    assert configs.remove(NAME) is True
    assert configs.kept(NAME) is False
    assert configs.remove(NAME) is False


def test_validate_answers_the_reason(configs):
    configs.validate("flows:\n  global: [a]\n")
    with pytest.raises(ValueError, match=r"`flows\.nope`"):
        configs.validate("flows:\n  nope: 1\n")


def test_with_no_data_dir_a_write_is_a_conflict():
    configs = Configs(None)
    for write_one in (
        lambda: configs.save(NAME, "flows: {}\n"),
        lambda: configs.remove(NAME),
    ):
        with pytest.raises(faults.Conflict, match=r"data\.dir is unset"):
            write_one()


# ---- kept: a workspace with a config never expires ------------------------------


def _kept_stores(tmp_path, configs):
    memory_now = [1000.0]
    memory = MemoryStore(ttl=60, clock=lambda: memory_now[0])
    fake = FakeRedis()
    redis = RedisStore(fake, prefix="p:", ttl=60)
    for store in (memory, redis):
        store.keepers = Keepers([ConfigKeeper(configs)])
    return memory, memory_now, redis, fake


def test_a_kept_workspace_is_written_with_no_expiry(configs, tmp_path):
    memory, now, redis, fake = _kept_stores(tmp_path, configs)
    configs.save(NAME, "flows: {}\n")
    seated(memory, NAME, session_id="a")
    seated(redis, NAME, session_id="a")
    redis.update(f"{NAME}/default", lambda r: r.with_site_data({"x": 1}))
    now[0] += 10**9
    assert memory.get(NAME) is not None
    assert record_of(memory, NAME) is not None, "its head is kept too"
    assert NAME in memory.records()
    assert fake.expiries[f"p:{NAME}"] is None
    assert fake.expiries[f"p:{NAME}/default"] is None


def test_the_first_write_after_the_file_goes_sets_the_expiry_again(configs, tmp_path):
    memory, now, redis, fake = _kept_stores(tmp_path, configs)
    configs.save(NAME, "flows: {}\n")
    seated(memory, NAME, session_id="a")
    seated(redis, NAME, session_id="a")
    configs.remove(NAME)
    memory.update(f"{NAME}/default", lambda r: r.with_site_data({"x": 1}))
    redis.upsert(f"{NAME}/default", lambda r: r.with_site_data({"x": 1}))
    assert fake.expiries[f"p:{NAME}/default"] == 60
    memory.update(NAME, lambda r: r.visited())
    redis.update(NAME, lambda r: r.visited())
    assert fake.expiries[f"p:{NAME}"] == 60
    now[0] += 61
    assert memory.get(NAME) is None
    assert record_of(memory, NAME) is None


def test_an_invalid_config_keeps_the_workspace_too(configs, tmp_path):
    """Kept is the file being there: a broken one is still the admin's."""
    write(tmp_path, "colour: blue\n")
    memory, now, _, _ = _kept_stores(tmp_path, configs)
    memory.set(NAME, Workspace())
    now[0] += 61
    assert memory.get(NAME) is not None


def test_the_server_keeps_a_workspace_its_config_names(data_server, tmp_path):
    """Wired at boot: the store asks the server's configs."""
    data_server.workspaces.configs.save(NAME, "flows: {}\n")
    store = data_server.store
    seated(store, NAME)
    assert store._data[NAME][0] == float("inf")


def test_the_admin_list_shows_a_kept_workspace_with_no_record(data_server):
    data_server.workspaces.configs.save("kept-only", "flows: {}\n")
    seated(data_server.store, NAME)
    client = TestClient(data_server.mcp.server.http_app(), headers=AUTH)
    rows = {r["key"]: r for r in client.get("/admin/workspaces").json()["workspaces"]}
    assert set(rows) == {"kept-only", NAME}
    assert rows["kept-only"]["kept"] is True
    assert rows["kept-only"]["attached"] is False
    assert rows[NAME]["kept"] is False
