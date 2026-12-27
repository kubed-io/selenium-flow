"""secrets.entries: merged over the collected secrets, or defined whole.

Each catalogue here is built as the server builds it, from a config file that
kubed-mcp loads: only a loaded config holds references (CFG-42).
"""

import json

import pytest

from kubed.selenium_flow import secrets
from kubed.selenium_flow.config import SecretsSettings
from kubed.selenium_flow.secrets import Catalogue, ConfigEntries, FilesystemSource

from .fakes import quick

pytestmark = pytest.mark.unit
CFG = "/etc/selenium-flow/config.yaml"
A = "https://app.example.com"


@pytest.fixture
def dirs(tmp_path):
    root = tmp_path / "dirs"
    grafana = root / "grafana"
    grafana.mkdir(parents=True)
    (grafana / "username").write_text("viewer")
    (grafana / "password").write_text("pw")
    (grafana / "_allowed_urls").write_text("staging.internal\n")  # broken on disk
    return root


def _loaded(tmp_path, entries, environ=None, dirs=None):
    """The `QuickMCP` that loaded a config file holding ``entries``, and
    ``dirs`` when given."""
    section = {"entries": entries} | ({"dirs": [str(dirs)]} if dirs else {})
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps({"secrets": section}), encoding="utf-8")
    return quick(argv=["--config-file", str(path)], environ=environ or {})


def _catalogue(tmp_path, entries, environ=None, dirs=None):
    """The catalogue a server builds from that config."""
    mcp = _loaded(tmp_path, entries, environ, dirs)
    return secrets.from_settings(
        mcp.config.secrets, CFG, references=mcp.config_references
    )


def _clocked(mcp, clock, sources=()):
    """The catalogue over that config, on ``clock``: a listing is rebuilt once
    `CACHE_SECONDS` pass."""
    config = ConfigEntries(
        mcp.config.secrets.entries, CFG, references=mcp.config_references
    )
    return Catalogue(list(sources), clock=lambda: clock[0], config=config)


def _bind(cat, name, key, url=A):
    return secrets.bind(cat, {"name": name, "key": key}, url, tool="write")


def _swap(path, text):
    """Replace a file the way Kubernetes does: a new file, then a rename."""
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text)
    fresh.replace(path)


def test_config_merges_description_and_leash_over_a_directory(tmp_path, dirs):
    cat = _catalogue(
        tmp_path,
        {
            "grafana": {
                "description": "Viewer",
                "allowed_urls": ["https://grafana.example.com"],
            }
        },
        dirs=dirs,
    )
    e = cat.entry("grafana")
    assert e["description"] == "Viewer"
    assert e["allowed_urls"] == ["https://grafana.example.com"] and e["restricted"]
    assert "allowed_urls_rejected" not in e  # the config replaced the broken file
    assert e["keys"] == ["password", "username"]
    assert e["origins"] == [
        {"source": "filesystem", "location": str(dirs)},
        {"source": "config", "location": CFG},
    ]
    assert cat.allows("grafana", "https://grafana.example.com/login")


def test_a_config_key_replaces_a_file_key_of_the_same_name(tmp_path, dirs):
    cat = _catalogue(
        tmp_path,
        {"grafana": {"keys": {"password": "env://GF_PW"}}},
        {"GF_PW": "from-env"},
        dirs=dirs,
    )
    assert cat.value("grafana", "password") == "from-env"
    assert cat.value("grafana", "username") == "viewer"
    assert cat.entry("grafana")["key_sources"]["password"] == {
        "from": "env",
        "name": "GF_PW",
    }
    assert cat.entry("grafana")["key_sources"]["username"] == {"from": "filesystem"}


def test_a_secret_defined_whole_in_config(tmp_path):
    token = tmp_path / "token"
    token.write_text("abc\n")
    cat = _catalogue(
        tmp_path,
        {
            "admin": {
                "allowed_urls": ["https://s.example.com"],
                "keys": {"token": f"file://{token}", "user": "env://U"},
            }
        },
        {"U": "me"},
    )
    assert cat is not None  # secrets are on with entries alone
    assert cat.value("admin", "token") == "abc" and cat.value("admin", "user") == "me"
    e = cat.entry("admin")
    assert e["origins"] == [{"source": "config", "location": CFG}]
    assert e["key_sources"]["token"] == {"from": "file", "path": str(token)}


def test_each_key_lists_where_it_is_read_from_never_its_text(tmp_path):
    """SEC-13, from the loaded config's record of its references."""
    pw = tmp_path / "pw"
    pw.write_text("s3cret\n")
    cat = _catalogue(
        tmp_path,
        {
            "app": {
                "allowed_urls": [A],
                "keys": {
                    "password": f"file://{pw}",
                    "token": "env://APP_TOKEN",
                    "username": "alice",
                    "email": {"value": "env://APP_EMAIL", "masked": False},
                    "pin": {"value": "4321"},
                },
            }
        },
        {"APP_TOKEN": "t-123", "APP_EMAIL": "a@example.com"},
    )
    entry = cat.entry("app")
    assert entry["key_sources"] == {
        "password": {"from": "file", "path": str(pw)},
        "token": {"from": "env", "name": "APP_TOKEN"},
        "username": {"from": "value"},
        "email": {"from": "env", "name": "APP_EMAIL", "masked": False},
        "pin": {"from": "value"},
    }
    assert entry["inline_keys"] == ["pin", "username"]
    assert "keys_unresolved" not in entry
    assert [
        _bind(cat, "app", k) for k in ("password", "token", "username", "email", "pin")
    ] == ["s3cret", "t-123", "alice", "a@example.com", "4321"]


def test_a_secret_whose_name_holds_a_dot_is_read_by_its_exact_path(tmp_path):
    pw = tmp_path / "pw"
    pw.write_text("s3cret")
    cat = _catalogue(
        tmp_path, {"a.b": {"allowed_urls": [A], "keys": {"password": f"file://{pw}"}}}
    )
    assert cat.entry("a.b")["key_sources"] == {
        "password": {"from": "file", "path": str(pw)}
    }
    assert _bind(cat, "a.b", "password") == "s3cret"


def test_an_unresolved_key_is_listed_with_its_reason_and_refused_with_it(tmp_path):
    """A variable set blank is not set, and the rest of the secret binds."""
    cat = _catalogue(
        tmp_path,
        {
            "github": {
                "allowed_urls": ["https://github.com"],
                "keys": {"token": "env://GITHUB_TOKEN", "user": "octo"},
            }
        },
        {"GITHUB_TOKEN": ""},
    )
    assert cat.entry("github")["keys_unresolved"] == [
        {"key": "token", "reason": "env GITHUB_TOKEN is not set"}
    ]
    assert cat.unresolved("github", "token") == "env GITHUB_TOKEN is not set"
    with pytest.raises(secrets.Refused, match="GITHUB_TOKEN is not set"):
        _bind(cat, "github", "token", "https://github.com")
    assert _bind(cat, "github", "user", "https://github.com") == "octo"


def test_a_key_file_missing_or_gone_blank_is_listed_and_the_rest_binds(tmp_path):
    missing = tmp_path / "nope"
    blanked = tmp_path / "pin"
    blanked.write_text("4321")
    cat = _catalogue(
        tmp_path,
        {
            "app": {
                "allowed_urls": [A],
                "keys": {
                    "password": f"file://{missing}",
                    "pin": f"file://{blanked}",
                    "user": "alice",
                },
            }
        },
    )
    _swap(blanked, "  \n")
    assert cat.entry("app")["keys_unresolved"] == [
        {"key": "password", "reason": f"file {missing} is missing"},
        {"key": "pin", "reason": f"file {blanked} is blank or cannot be read"},
    ]
    assert _bind(cat, "app", "user") == "alice"


def test_a_key_whose_file_appears_after_boot_binds_and_leaves_the_list(tmp_path):
    late = tmp_path / "late"
    mcp = _loaded(
        tmp_path, {"app": {"allowed_urls": [A], "keys": {"password": f"file://{late}"}}}
    )
    clock = [0.0]
    cat = _clocked(mcp, clock)
    assert [u["key"] for u in cat.entry("app")["keys_unresolved"]] == ["password"]
    late.write_text("now\n")
    clock[0] += secrets.CACHE_SECONDS + 1
    assert "keys_unresolved" not in cat.entry("app")
    assert _bind(cat, "app", "password") == "now"


@pytest.mark.xfail(
    strict=True,
    reason="kubed-mcp 0.18.0rc1 stops the load on a blank file under "
    "references='optional' (kubed-io/quick-mcp#274)",
)
def test_a_blank_key_file_at_boot_is_listed_unresolved(tmp_path):
    blank = tmp_path / "blank"
    blank.write_text("  \n")
    cat = _catalogue(
        tmp_path,
        {
            "app": {
                "allowed_urls": [A],
                "keys": {"password": f"file://{blank}", "user": "alice"},
            }
        },
    )
    assert cat.entry("app")["keys_unresolved"] == [
        {"key": "password", "reason": f"file {blank} is blank or cannot be read"}
    ]
    assert _bind(cat, "app", "user") == "alice"


def test_an_inline_value_is_marked_and_never_listed(tmp_path):
    cat = _catalogue(
        tmp_path,
        {
            "demo": {
                "allowed_urls": ["https://d.example"],
                "keys": {"password": {"value": "s3cret"}},
            }
        },
    )
    assert cat.entry("demo")["inline_keys"] == ["password"]
    assert "s3cret" not in str(cat.shared_view().listing())
    assert cat.value("demo", "password") == "s3cret"


def test_a_file_key_is_read_at_bind_time_not_at_listing(tmp_path):
    key = tmp_path / "u"
    key.write_text("one")
    cat = _catalogue(
        tmp_path,
        {"d": {"allowed_urls": ["https://x.example"], "keys": {"u": f"file://{key}"}}},
    )
    cat.shared_view().listing()
    _swap(key, "two")
    assert _bind(cat, "d", "u", "https://x.example") == "two"


def test_config_keys_that_never_rotate_keep_the_revision(tmp_path):
    keyfile = tmp_path / "cert"
    keyfile.write_text("one")
    mcp = _loaded(
        tmp_path,
        {
            "a": {
                "allowed_urls": ["https://a.test"],
                "keys": {
                    "token": "env://A_TOKEN",
                    "pin": {"value": "4321"},
                    "cert": f"file://{keyfile}",
                },
            }
        },
        {"A_TOKEN": "tok-123456"},
    )
    clock = [0.0]
    catalogue = _clocked(mcp, clock)
    before = catalogue.revision()
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.revision() == before


def test_a_directory_secret_with_a_config_file_key_lists_and_rotates(tmp_path):
    root = tmp_path / "dir"
    (root / "a").mkdir(parents=True)
    (root / "a" / "username").write_text("alice-9")
    (root / "a" / "_allowed_urls").write_text("https://a.test")
    keyfile = tmp_path / "override"
    keyfile.write_text("one")
    mcp = _loaded(tmp_path, {"a": {"keys": {"password": f"file://{keyfile}"}}})
    clock = [0.0]
    catalogue = _clocked(mcp, clock, [FilesystemSource(root)])
    assert catalogue.shared_view().listing()["count"] == 1
    assert catalogue.allows("a", "https://a.test/x")
    assert catalogue.forms_for("https://a.test").ids == {
        ("a", "username"),
        ("a", "password"),
    }
    before = catalogue.revision()
    _swap(keyfile, "two")
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.revision() != before
    assert _bind(catalogue, "a", "password", "https://a.test") == "two"


def test_no_dirs_and_no_entries_is_off():
    assert secrets.from_settings(SecretsSettings()).active is False


def test_a_blank_dirs_entry_is_off_not_the_working_directory():
    # dirs=[""] must normalise away to no dirs, same as an unset SECRETS_DIRS
    # — never a FilesystemSource("") exposing the process's cwd.
    assert secrets.from_settings(SecretsSettings(dirs=[""])).active is False


def test_a_declared_empty_leash_is_usable_nowhere(tmp_path):
    """`allowed_urls: []` is a leash declared and immediately exhausted — not
    the same as never declaring one, and both are refused."""
    cat = _catalogue(tmp_path, {"d": {"allowed_urls": [], "keys": {"k": "v"}}})
    assert cat.allows("d", "https://x.example") is False
    assert cat.entry("d")["refused"].startswith("its allowed sites do not parse")
    assert "secrets.entries" in cat.entry("d")["refused"]
    with pytest.raises(secrets.Refused, match="do not parse"):
        _bind(cat, "d", "k", "https://x.example")


def test_a_config_entry_with_no_leash_is_refused_the_same_way(tmp_path):
    cat = _catalogue(tmp_path, {"d": {"keys": {"k": "v"}}})
    refused = cat.entry("d")["refused"]
    assert refused.startswith("no allowed sites are declared")
    assert "secrets.entries" in refused and "_allowed_urls" not in refused
    assert cat.allows("d", "https://x.example") is False
