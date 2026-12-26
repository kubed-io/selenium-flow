"""The secrets catalogue: what it publishes, and what it never does.

Two things are being protected. A value must not reach a caller through any
surface — there is no tool that returns one, which is asserted rather than
assumed. And the reader has to cope with a real Kubernetes mount, which is a
directory of symlinks through a timestamped `..data` directory rather than the
plain tree it looks like from outside.
"""

import json
import time
from types import SimpleNamespace
from urllib.parse import quote_plus

import pytest

from kubed.selenium_flow import secrets
from kubed.selenium_flow.config import (
    FromFile,
    FromValue,
    KeySettings,
    SecretEntry,
    SecretsSettings,
)
from kubed.selenium_flow.secrets import (
    ALLOWED_URLS,
    DESCRIPTION,
    Catalogue,
    ConfigEntries,
    FilesystemSource,
    origin,
)
from kubed.selenium_flow.workspace.calls import Calls
from kubed.selenium_flow.workspace.origins import Origins
from kubed.selenium_flow.workspace.scrub import Scrubber
from kubed.selenium_flow.workspace.store import Session

from .fakes import record_of, seated, shared_of, untabbed, visits

pytestmark = pytest.mark.unit


def make_secret(root, name, **keys):
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    for key, value in keys.items():
        (directory / key).write_text(value)
    return directory


def make(
    root,
    secrets_: dict[str, dict[str, str]],
    ttl=secrets.CACHE_SECONDS,
    clock=time.monotonic,
) -> Catalogue:
    """A catalogue over ``root`` holding each named secret's keys (`_allowed_urls`
    and `_description` are keys like any other)."""
    for name, keys in secrets_.items():
        make_secret(root, name, **keys)
    return Catalogue([FilesystemSource(root)], ttl=ttl, clock=clock)


@pytest.fixture
def source(tmp_path):
    make_secret(tmp_path, "nextcloud-admin", username="admin", password="hunter2")
    return FilesystemSource(tmp_path)


# ---- reading a directory of files --------------------------------------------


def test_a_directory_is_a_secret_and_a_file_is_a_key(source):
    entry = source.entry("nextcloud-admin")
    assert entry["name"] == "nextcloud-admin"
    assert entry["keys"] == ["password", "username"]


def test_a_value_is_read_only_when_it_is_asked_for(source):
    assert source.value("nextcloud-admin", "password") == "hunter2"


def test_no_published_entry_carries_a_value(source):
    """The whole point. If this ever fails, the feature is off."""
    assert "hunter2" not in str(source.entry("nextcloud-admin"))


def test_a_trailing_newline_is_not_part_of_the_password(tmp_path):
    """`echo secret > file` is how these get made by hand, and a stray newline
    typed into a login form fails in a way nobody would guess."""
    make_secret(tmp_path, "app", token="abc123\n")
    assert FilesystemSource(tmp_path).value("app", "token") == "abc123"


def test_a_missing_secret_and_a_missing_key_are_both_none(source):
    assert source.entry("nope") is None
    assert source.value("nope", "password") is None
    assert source.value("nextcloud-admin", "nope") is None


def test_an_unreadable_files_bytes_never_reach_the_log(tmp_path, caplog):
    """A `UnicodeDecodeError`'s message quotes the offending bytes, and
    `ConfigEntries.value` already logs `type(exc).__name__` instead for this
    same reason — `FilesystemSource._read` must match it."""
    import logging

    make_secret(tmp_path, "app", token="t")
    (tmp_path / "app" / "bad").write_bytes(b"\xff\xfe\x00bad")
    with caplog.at_level(logging.WARNING, logger="kubed.selenium_flow.secrets"):
        assert FilesystemSource(tmp_path).value("app", "bad") is None
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "0xff" not in logged and "\\xff" not in logged
    assert "UnicodeDecodeError" in logged


def test_only_one_level_deep(tmp_path):
    """A Kubernetes mount is exactly one level; recursing would invent a shape
    nothing else produces."""
    directory = make_secret(tmp_path, "app", token="t")
    (directory / "nested").mkdir()
    (directory / "nested" / "deep").write_text("x")
    assert FilesystemSource(tmp_path).entry("app")["keys"] == ["token"]


# ---- a real Kubernetes mount --------------------------------------------------


def test_it_reads_the_shape_kubernetes_actually_mounts(tmp_path):
    """Not the tree it looks like. A projected volume is a timestamped
    directory, a `..data` symlink to it, and one symlink per key through that —
    verified against this pod's own service account mount.
    """
    root = tmp_path / "secrets"
    mount = root / "nextcloud-admin"
    stamped = mount / "..2026_09_11_00_00_00.123456789"
    stamped.mkdir(parents=True)
    (stamped / "username").write_text("admin")
    (stamped / "password").write_text("hunter2")
    (mount / "..data").symlink_to(stamped, target_is_directory=True)
    (mount / "username").symlink_to(mount / "..data" / "username")
    (mount / "password").symlink_to(mount / "..data" / "password")

    source = FilesystemSource(root)
    assert source.names() == ["nextcloud-admin"]
    entry = source.entry("nextcloud-admin")
    # The machinery is not keys, and the timestamped directory is not a secret.
    assert entry["keys"] == ["password", "username"]
    assert source.value("nextcloud-admin", "password") == "hunter2"


def test_the_dotted_machinery_is_never_listed_as_a_secret(tmp_path):
    root = tmp_path
    (root / "..2026_09_11").mkdir()
    (root / "..data").symlink_to(root / "..2026_09_11", target_is_directory=True)
    make_secret(root, "real", token="t")
    assert FilesystemSource(root).names() == ["real"]


# ---- metadata, which is not a key ---------------------------------------------


def test_the_reserved_keys_describe_the_secret_without_being_keys(tmp_path):
    make_secret(
        tmp_path,
        "nextcloud-admin",
        password="hunter2",
        **{
            DESCRIPTION: "Admin login for the homelab Nextcloud",
            ALLOWED_URLS: "https://nextcloud.example.com\nhttps://other.example.com\n",
        },
    )
    entry = FilesystemSource(tmp_path).entry("nextcloud-admin")
    assert entry["keys"] == ["password"]
    assert entry["description"] == "Admin login for the homelab Nextcloud"
    assert entry["allowed_urls"] == [
        "https://nextcloud.example.com",
        "https://other.example.com",
    ]


def test_a_reserved_key_cannot_be_bound(tmp_path):
    """So a bind cannot read its own leash."""
    make_secret(tmp_path, "app", password="p", **{ALLOWED_URLS: "https://x.test"})
    assert FilesystemSource(tmp_path).value("app", ALLOWED_URLS) is None


# ---- several directories ------------------------------------------------------


def test_the_first_directory_wins_like_path(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    make_secret(first, "shared", token="from-first")
    make_secret(second, "shared", token="from-second")
    make_secret(second, "only-in-second", token="t")
    catalogue = Catalogue([FilesystemSource(first), FilesystemSource(second)])
    assert [s["name"] for s in catalogue.shared_view().listing()["secrets"]] == [
        "only-in-second",
        "shared",
    ]
    assert catalogue.value("shared", "token") == "from-first"


def test_an_entry_says_where_it_came_from(tmp_path):
    """ "Why am I getting the wrong password" is otherwise unanswerable."""
    make_secret(tmp_path, "app", token="t")
    entry = Catalogue([FilesystemSource(tmp_path)]).entry("app")
    assert entry["origins"][0]["source"] == "filesystem"
    assert entry["origins"][0]["location"] == str(tmp_path)


def test_a_directory_that_does_not_exist_is_not_an_error(tmp_path):
    """An operator naming a mount that is not there should get no secrets, not
    a server that will not start."""
    catalogue = Catalogue([FilesystemSource(tmp_path / "nope")])
    assert catalogue.shared_view().listing()["secrets"] == []


# ---- the catalogue is cached, values are not ----------------------------------


def test_the_catalogue_is_cached_but_a_value_is_read_every_time(tmp_path):
    """A rotated credential must never be served from memory after it stopped
    being valid."""
    make_secret(tmp_path, "app", token="first")
    clock = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])
    catalogue = Catalogue(
        [FilesystemSource(tmp_path)], ttl=100, clock=lambda: next(clock)
    )
    assert catalogue.shared_view().listing()["count"] == 1
    make_secret(tmp_path, "added-later", token="t")
    # Still cached.
    assert catalogue.shared_view().listing()["count"] == 1
    # But the value is not.
    make_secret(tmp_path, "app", token="rotated")
    assert catalogue.value("app", "token") == "rotated"


def test_the_cache_expires(tmp_path):
    make_secret(tmp_path, "app", token="t")
    now = [0.0]
    catalogue = Catalogue([FilesystemSource(tmp_path)], ttl=30, clock=lambda: now[0])
    assert catalogue.shared_view().listing()["count"] == 1
    make_secret(tmp_path, "later", token="t")
    now[0] = 31.0
    assert catalogue.shared_view().listing()["count"] == 2


# ---- allowed URLs, matched by origin ------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://nextcloud.example.com/login", True),
        ("https://nextcloud.example.com:443/x", False),  # a different origin
        ("http://nextcloud.example.com/login", False),  # scheme matters
        # The attack the substring check lets through.
        ("https://nextcloud.example.com.evil.com/login", False),
        ("https://evil.com/?x=https://nextcloud.example.com", False),
    ],
)
def test_allowed_urls_are_matched_by_origin_never_by_substring(tmp_path, url, expected):
    make_secret(
        tmp_path,
        "app",
        password="p",
        **{ALLOWED_URLS: "https://nextcloud.example.com"},
    )
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    assert catalogue.allows("app", url) is expected


def test_a_secret_with_no_declaration_is_allowed_nowhere(tmp_path):
    catalogue = make(tmp_path, {"app": {"password": "p"}})
    assert catalogue.allows("app", "https://anywhere.test/") is False
    assert catalogue.entry("app")["allowed_urls"] == []


def test_a_secret_that_does_not_exist_is_allowed_nowhere(tmp_path):
    assert (
        Catalogue([FilesystemSource(tmp_path)]).allows("nope", "https://x.test")
        is False
    )


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://Example.COM/path", "https://example.com"),
        ("https://example.com:8443/x", "https://example.com:8443"),
        ("not a url", ""),
        ("", ""),
    ],
)
def test_origin_keeps_scheme_host_and_port_and_nothing_else(url, expected):
    assert origin(url) == expected


# ---- traversal ----------------------------------------------------------------


def test_a_secret_name_cannot_escape_its_directory(source):
    from kubed.selenium_flow.names import InvalidName

    with pytest.raises(InvalidName):
        source._dir("../../etc")
    assert source.entry("../../etc") is None
    assert source.value("../../etc", "passwd") is None


def test_a_symlinked_secret_directory_is_refused(tmp_path, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "token").write_text("leaked")
    root = tmp_path / "secrets"
    root.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    source = FilesystemSource(root)
    assert source.names() == []
    assert source.entry("linked") is None


# ---- configuration -------------------------------------------------------------


def test_secrets_are_off_unless_directories_are_named():
    assert secrets.from_settings(SecretsSettings()).active is False
    assert secrets.from_settings(SecretsSettings(dirs="   ")).active is False
    assert secrets.from_settings(SecretsSettings()).view("a").off


def test_naming_directories_turns_them_on(tmp_path):
    catalogue = secrets.from_settings(SecretsSettings(dirs=str(tmp_path)))
    assert catalogue.active
    assert len(catalogue.sources) == 1


def test_the_directories_keep_their_order_and_the_config_overlays_them(tmp_path):
    first, second = tmp_path / "zz-first", tmp_path / "aa-second"
    make_secret(first, "app", username="alpha-11", _allowed_urls="https://a.test")
    make_secret(second, "app", username="beta-22", _allowed_urls="https://a.test")
    catalogue = secrets.from_settings(
        SecretsSettings(
            dirs=[str(first), str(second)],
            entries={"app": SecretEntry(description="from config")},
        ),
        "/etc/selenium-flow/config.yaml",
    )
    entry = catalogue.entry("app")
    assert entry["origins"] == [
        {"source": "filesystem", "location": str(first)},
        {"source": "config", "location": "/etc/selenium-flow/config.yaml"},
    ]
    assert entry["description"] == "from config"
    assert catalogue.value("app", "username") == "alpha-11"


def test_a_registered_kind_is_built_with_nothing_else_configured(tmp_path):
    make_secret(tmp_path, "app", username="alpha-11", _allowed_urls="https://a.test")

    class Probe(FilesystemSource):
        kind = "probe"

        @classmethod
        def build(cls, settings, *, config_file):
            return [cls(tmp_path)]

    with secrets.SECRET_KINDS.add("probe", Probe):
        catalogue = secrets.from_settings(SecretsSettings())
    assert catalogue is not None
    assert catalogue.entry("app")["origins"] == [
        {"source": "probe", "location": str(tmp_path)}
    ]


def test_a_kind_is_refused_under_another_name_or_outside_the_base():
    with pytest.raises(TypeError, match="not its entry name"):
        secrets.SECRET_KINDS.add("other", FilesystemSource)
    with pytest.raises(TypeError, match="not a subclass"):
        secrets.SECRET_KINDS.add("plain", type("Plain", (), {"kind": "plain"}))


def test_a_built_in_kind_missing_stops_the_boot(monkeypatch):
    found = {k.kind: k for k in secrets.kinds()}
    del found["config"]
    monkeypatch.setattr(secrets.SECRET_KINDS, "discover", lambda: found)
    with pytest.raises(
        RuntimeError, match="the built-in kind 'config' is not installed"
    ):
        secrets.kinds()


@pytest.mark.parametrize(
    "attrs",
    [
        {"role": "cache"},
        {"role": None},
        {"scope": None},
        {"scope": "tenant"},
        {"scope": "workspace", "role": "overlay"},
    ],
)
def test_a_kind_with_no_known_role_or_scope_stops_the_boot(attrs):
    Odd = type("Odd", (FilesystemSource,), {"kind": "odd", **attrs})
    with secrets.SECRET_KINDS.add("odd", Odd), pytest.raises(TypeError, match="'odd'"):
        secrets.kinds()


def test_kinds_in_one_role_go_by_order_then_name():
    class Early(FilesystemSource):
        kind = "zz-early"
        order = 50

    class Late(FilesystemSource):
        kind = "aa-late"
        order = 200

    with (
        secrets.SECRET_KINDS.add("zz-early", Early),
        secrets.SECRET_KINDS.add("aa-late", Late),
    ):
        assert [k.kind for k in secrets.kinds()] == [
            "zz-early",
            "filesystem",
            "aa-late",
            "temp",
            "config",
            "workspace",
            "temp-workspace",
        ]


# ---- the surface ---------------------------------------------------------------


@pytest.fixture
def secret_server(tmp_path, monkeypatch):
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import NAMED, TOKEN, calling_as

    make_secret(
        tmp_path / "secrets-src",
        "nextcloud-admin",
        username="admin",
        password="hunter2",
        **{DESCRIPTION: "Homelab Nextcloud", ALLOWED_URLS: "https://nc.example.com"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path / "secrets-src")},
                "data": {"dir": str(tmp_path / "flows")},
            }
        )
    )
    calling_as(monkeypatch, NAMED)
    return server


async def _read(server, uri):
    import json

    result = await server.mcp.server.read_resource(uri)
    return json.loads(result.contents[0].content)


async def test_the_catalogue_is_a_resource(secret_server):
    uris = {str(r.uri) for r in await secret_server.mcp.server.list_resources()}
    assert secrets.LIST_URI in uris
    assert await secret_server.mcp.get_tool("list_secrets") is None


async def test_listing_secrets_never_returns_a_value(secret_server):
    result = await _read(secret_server, secrets.LIST_URI)
    assert result["count"] == 1
    entry = result["secrets"][0]
    assert entry["keys"] == ["password", "username"]
    assert entry["description"] == "Homelab Nextcloud"
    assert "hunter2" not in str(result)


async def test_nothing_readable_on_this_server_returns_a_secret_value(
    secret_server, monkeypatch
):
    """The hard rule, asserted across everything there is to read rather than
    assumed: every resource the server lists, read the way a client that cannot
    read resources reads it. If one ever grows a way to produce the value, this
    is what should fail.
    """
    from fastmcp import Client

    # A session is open, so session://downloads answers rather than refusing.
    monkeypatch.setattr(secret_server.workspaces, "browser", lambda name: "abc")
    monkeypatch.setattr(secret_server.actions.grid, "files", lambda session_id: [])

    # A saved flow that BINDS the secret is the case that matters most: the
    # document names it, and must never carry it.
    save = await secret_server.mcp.get_tool("save_flow")
    await save.fn(
        name="login",
        steps=[
            {
                "tool": "write",
                "args": {
                    "selector": {"css": "#password"},
                    "secret": {"name": "nextcloud-admin", "key": "password"},
                },
            }
        ],
    )
    async with Client(secret_server.mcp.server) as client:
        listed = await client.call_tool("list_resources", {})
        rows = json.loads(listed.content[0].text)["resources"]
        # A folder reads as its indexes.
        uris = [
            uri
            for row in rows
            if "uri" in row
            for uri in (
                [f"{row['uri']}/_index.json", f"{row['uri']}/_index.md"]
                if row.get("mimeType") == "inode/directory"
                else [row["uri"]]
            )
        ] + ["flow://flows/login"]
        assert secrets.LIST_URI in uris
        for uri in uris:
            result = await client.call_tool("read_resource", {"uri": uri})
            assert "hunter2" not in str(result.content), uri


async def test_with_no_directories_the_catalogue_says_so():
    from mcp.shared.exceptions import MCPError

    from kubed.selenium_flow.server import SeleniumMCP

    server = untabbed(SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}}))
    assert server.secrets.active is True
    with pytest.raises(MCPError, match=r"secrets\.dirs"):
        await server.mcp.server.read_resource(secrets.LIST_URI)


def test_the_endpoint_serves_the_catalogue_and_needs_the_token(secret_server):
    from starlette.testclient import TestClient

    from .conftest import NAMED, TOKEN

    client = TestClient(secret_server.mcp.server.http_app())
    assert client.get("/secrets").status_code == 401
    response = client.get(
        "/secrets", headers={"Authorization": f"Bearer {TOKEN}", "Sf-Workspace": NAMED}
    )
    assert response.status_code == 200
    assert response.json()["secrets"][0]["name"] == "nextcloud-admin"
    assert "hunter2" not in response.text


# ---- what the review caught ---------------------------------------------------


def test_a_declaration_that_parses_to_nothing_allows_nothing(tmp_path):
    """One typo in a metadata file must not turn a leashed credential into an
    unleashed one. A broken leash is still a leash."""
    make_secret(
        tmp_path, "app", password="p", **{ALLOWED_URLS: "nextcloud.example.com"}
    )
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    assert catalogue.allows("app", "https://nextcloud.example.com/") is False
    assert catalogue.allows("app", "https://anywhere.test/") is False


def test_a_broken_leash_is_published_so_an_operator_can_see_it(tmp_path):
    make_secret(tmp_path, "app", password="p", **{ALLOWED_URLS: "not a url\n"})
    entry = Catalogue([FilesystemSource(tmp_path)]).entry("app")
    assert entry["restricted"] is True
    assert entry["allowed_urls"] == []
    # Not echoed: a line is rebuilt from the parts that are safe to publish, and
    # one with no origin in it has none of those.
    assert entry["allowed_urls_rejected"] == ["<a line that is not a URL>"]


def test_one_bad_line_invalidates_the_whole_declaration(tmp_path):
    """Not "use the lines that parsed": the author wrote two permissions and
    only one of them means anything, so the file has to be fixed."""
    make_secret(
        tmp_path,
        "app",
        password="p",
        **{ALLOWED_URLS: "https://good.example.com\noops\n"},
    )
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    assert catalogue.allows("app", "https://good.example.com/") is False


def test_a_declaration_carrying_a_path_is_refused_not_trimmed(tmp_path):
    """Origins are what the leash compares, so https://host/admin and https://host
    are the same permission. Quietly widening one into the other makes the file
    say less than its author wrote."""
    make_secret(
        tmp_path,
        "app",
        password="p",
        **{ALLOWED_URLS: "https://nextcloud.example.com/admin"},
    )
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    assert catalogue.entry("app")["allowed_urls_rejected"] == [
        "https://nextcloud.example.com (+ a path)"
    ]
    assert catalogue.allows("app", "https://nextcloud.example.com/admin") is False


@pytest.mark.parametrize(
    "line", ["https://host", "https://host/", "https://host:8443", "HTTPS://Host/"]
)
def test_a_bare_origin_is_accepted_with_or_without_a_trailing_slash(tmp_path, line):
    make_secret(tmp_path, "app", password="p", **{ALLOWED_URLS: line})
    entry = Catalogue([FilesystemSource(tmp_path)]).entry("app")
    assert "allowed_urls_rejected" not in entry
    assert len(entry["allowed_urls"]) == 1


def test_an_unreadable_directory_does_not_take_down_the_catalogue(tmp_path):
    """ "Unreadable is absent" is a promise this module makes, and iterdir can
    raise PermissionError."""
    make_secret(tmp_path, "readable", token="t")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "token").write_text("t")
    locked.chmod(0o000)
    try:
        catalogue = Catalogue([FilesystemSource(tmp_path)])
        names = [s["name"] for s in catalogue.shared_view().listing()["secrets"]]
        assert "readable" in names
    finally:
        locked.chmod(0o755)


def test_an_unreadable_root_is_no_secrets_rather_than_a_crash(tmp_path):
    root = tmp_path / "locked-root"
    root.mkdir()
    root.chmod(0o000)
    try:
        assert FilesystemSource(root).names() == []
    finally:
        root.chmod(0o755)


# ---- binding: the one path that reads a value ---------------------------------


@pytest.fixture
def bindable(tmp_path):
    make_secret(
        tmp_path,
        "nextcloud",
        username="admin",
        password="hunter2",
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    make_secret(tmp_path, "anywhere", token="free")
    make_secret(
        tmp_path, "everywhere", token="free", **{ALLOWED_URLS: "https://wherever.test"}
    )
    return Catalogue([FilesystemSource(tmp_path)])


def test_a_bind_returns_the_value_to_exactly_one_caller(bindable):
    value = secrets.bind(
        bindable,
        {"name": "nextcloud", "key": "password"},
        "https://nc.example.com/login",
    )
    assert value == "hunter2"


@pytest.mark.parametrize(
    ("refusal", "reference", "url"),
    [
        pytest.param(
            "may not be used",
            {"name": "nextcloud", "key": "password"},
            "https://evil.test/login",
            id="a-bind-on-a-page-the-secret-does-not-allow-is-refused",
        ),
        pytest.param(
            "cannot be used: no allowed sites",
            {"name": "anywhere", "key": "token"},
            "https://wherever.test/",
            id="an-unleashed-secret-is-refused-at-bind-time",
        ),
    ],
)
def test_a_bind_the_leash_does_not_allow_is_refused(bindable, refusal, reference, url):
    with pytest.raises(secrets.Refused, match=refusal):
        secrets.bind(bindable, reference, url)


def test_the_origin_suffix_attack_is_refused_at_bind_time(bindable):
    with pytest.raises(secrets.Refused):
        secrets.bind(
            bindable,
            {"name": "nextcloud", "key": "password"},
            "https://nc.example.com.evil.test/login",
        )


def test_a_leashed_secret_binds_on_its_site(bindable):
    assert (
        secrets.bind(
            bindable,
            {"name": "everywhere", "key": "token"},
            "https://wherever.test/",
        )
        == "free"
    )


def test_a_secret_with_no_declaration_is_refused(tmp_path):  # ruling 5
    catalogue = make(tmp_path, {"open": {"password": "x"}})
    entry = catalogue.entry("open")
    assert entry["restricted"] is False
    assert entry["refused"].startswith("no allowed sites are declared")
    assert "_allowed_urls" in entry["refused"]
    assert catalogue.allows("open", "https://anything.example") is False


def test_an_unleashed_secret_is_refused_by_bind_before_the_page_is_read(tmp_path):
    from kubed.selenium_flow import binding

    catalogue = make(tmp_path, {"open": {"password": "x"}})
    read = []
    with pytest.raises(secrets.Refused, match="cannot be used: no allowed sites"):
        binding.bind_into(
            {"secret": {"name": "open", "key": "password"}},
            catalogue,
            lambda: read.append(1) or ("https://a",),
            "write",
            binding.DIRECT,
            workspace="a",
        )
    assert read == []


def test_check_returns_the_entry_of_a_usable_secret(tmp_path):
    catalogue = make(
        tmp_path, {"ok": {"password": "x", ALLOWED_URLS: "https://a.example"}}
    )
    assert secrets.check(catalogue, {"name": "ok", "key": "password"})["name"] == "ok"


def test_a_broken_leash_is_refused_with_its_own_reason(tmp_path):
    catalogue = make(tmp_path, {"bad": {"password": "x", "_allowed_urls": "not a url"}})
    entry = catalogue.entry("bad")
    assert entry["refused"].startswith("its allowed sites do not parse")
    assert "allowed_urls_rejected" in entry["refused"]


def test_an_empty_leash_is_told_how_to_fill_it(tmp_path):
    """No line is listed in `allowed_urls_rejected` for an empty file, so the
    sentence says what to add as well as what to fix (final review 5)."""
    catalogue = make(tmp_path, {"bad": {"password": "x", "_allowed_urls": ""}})
    entry = catalogue.entry("bad")
    assert "allowed_urls_rejected" not in entry
    assert entry["refused"].startswith("its allowed sites do not parse")
    assert "one origin per line" in entry["refused"]


def test_a_refused_secret_is_logged_once(tmp_path, caplog):
    catalogue = make(tmp_path, {"open": {"password": "x"}}, ttl=0)
    with caplog.at_level("WARNING"):
        catalogue.shared_view().listing()
        catalogue.shared_view().listing()
    assert (
        len([r for r in caplog.records if "open cannot be used" in r.getMessage()]) == 1
    )


def test_a_refused_bind_is_logged_without_a_value(tmp_path, caplog):
    catalogue = make(tmp_path, {"open": {"password": "hunter22"}})
    with caplog.at_level("WARNING"), pytest.raises(secrets.Refused):
        secrets.bind(
            catalogue, {"name": "open", "key": "password"}, "https://a.example"
        )
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "REFUSED binding secret open/password: no usable allowed sites" in text
    assert "hunter22" not in text


@pytest.mark.parametrize("tool", ["execute_script", "navigate", "press_key", "extract"])
def test_only_write_may_receive_a_secret(bindable, tool):
    """A script is arbitrary code; a URL lands in history, the referrer and our
    own workspace record. Neither may carry a credential."""
    with pytest.raises(secrets.Refused, match="cannot be bound into"):
        secrets.bind(
            bindable,
            {"name": "anywhere", "key": "token"},
            "https://x.test/",
            tool=tool,
        )


def test_upload_file_says_not_yet_rather_than_never(bindable):
    """A credentials file is a plausible later case, and the refusal should say
    which kind of no it is."""
    with pytest.raises(secrets.Refused, match="cannot take a secret yet"):
        secrets.bind(
            bindable,
            {"name": "anywhere", "key": "token"},
            "https://x.test/",
            tool="upload_file",
        )


def test_a_missing_secret_or_key_says_what_there_is(bindable):
    with pytest.raises(secrets.Refused, match="secret://secrets"):
        secrets.bind(bindable, {"name": "nope", "key": "k"}, "https://x.test/")
    with pytest.raises(secrets.Refused, match="has no key") as caught:
        secrets.bind(
            bindable, {"name": "nextcloud", "key": "nope"}, "https://nc.example.com/"
        )
    assert "password" in str(caught.value)


def test_a_refusal_never_carries_the_value(bindable):
    for source, url in (
        ({"name": "nextcloud", "key": "password"}, "https://evil.test/"),
        ({"name": "nextcloud", "key": "nope"}, "https://nc.example.com/"),
    ):
        try:
            secrets.bind(bindable, source, url)
        except secrets.Refused as exc:
            assert "hunter2" not in str(exc)


def test_the_binder_still_refuses_a_tool_that_has_no_secret_parameter():
    """Defence in depth, and the reason `secrets.BINDABLE` survives the removal
    of the validator's copy of it.

    `write` is now the only action with a `secret` argument, so the tool schemas
    refuse one anywhere else and the flow validator needs no list. But `bind` is
    reached from a stored YAML document that may never have been validated, and
    every rule that protects a secret is checked again at the moment it is used.
    """
    assert set(secrets.BINDABLE) == {"write"}


def test_the_audit_trail_never_contains_a_value(bindable, caplog):
    """The audit line names the secret and the key it was looked up by, which
    is the point of an audit line. Both are read off the catalogue's own entry
    rather than the caller's reference, so the line records what was *resolved*
    — and nothing in it is derived from the `{"secret": ...}` object a scanner
    reads as the credential itself.
    """
    import logging

    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.secrets"):
        secrets.bind(
            bindable,
            {"name": "nextcloud", "key": "password"},
            "https://nc.example.com/login",
        )
    logged = "\n".join(r.getMessage() for r in caplog.records)
    # The identifiers are there — an audit line without them says nothing.
    assert "nextcloud/password" in logged
    # Compared whole rather than as a substring: "is this URL in that string"
    # is the shape of check that lets nc.example.com.evil.test through, and it
    # should not be modelled even in a test.
    assert any(part == "https://nc.example.com" for part in logged.split())
    # The credential is not.
    assert "hunter2" not in logged


def test_a_refused_bind_is_logged_loudly_and_still_without_the_value(bindable, caplog):
    import logging

    with (
        caplog.at_level(logging.INFO, logger="kubed.selenium_flow.secrets"),
        pytest.raises(secrets.Refused),
    ):
        secrets.bind(
            bindable,
            {"name": "nextcloud", "key": "password"},
            "https://evil.test/login",
        )
    refusals = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert refusals, "a credential used somewhere it may not be is a warning"
    assert "hunter2" not in "\n".join(r.getMessage() for r in caplog.records)


def test_an_unparseable_port_is_a_rejected_line_not_a_crash(tmp_path):
    """`SplitResult.port` PARSES, and raises for anything out of range — so one
    bad line would have taken down catalogue construction rather than being
    recorded as rejected."""
    make_secret(
        tmp_path,
        "app",
        password="p",
        **{ALLOWED_URLS: "https://host:99999\nhttps://good.test\n"},
    )
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    entry = catalogue.entry("app")
    # The port is what could not be parsed, so there is no origin to show.
    assert entry["allowed_urls_rejected"] == ["<a line that is not a URL>"]
    assert (
        catalogue.allows("app", "https://good.test/") is False
    )  # one bad line voids it


@pytest.mark.parametrize(
    ("allowed", "reported", "hidden", "also_hidden"),
    [
        # netloc carries userinfo, so accepting one would put a password in the
        # permission file and make the same site read as two origins.
        pytest.param(
            {ALLOWED_URLS: "https://user:s3cr3t@host.test"},
            ["https://host.test (+ credentials)"],
            "s3cr3t",
            "user",
            id="credentials-in-an-allowed-url-are-refused",
        ),
        # The sharpest shape of this: a line is refused *because* it carries a
        # credential, and `?token=` is how one usually arrives. Removing userinfo and
        # echoing the rest handed it straight back through /secrets.
        pytest.param(
            {ALLOWED_URLS: "https://host.test/login?token=hunter2"},
            ["https://host.test (+ a path)"],
            "hunter2",
            "token",
            id="a-rejected-line-never-publishes-its-query",
        ),
    ],
)
def test_a_rejected_allowed_url_is_reported_without_what_it_hid(
    tmp_path, allowed, reported, hidden, also_hidden
):
    make_secret(tmp_path, "app", password="p", **allowed)
    entry = Catalogue([FilesystemSource(tmp_path)]).entry("app")
    # Reported so an operator can find the line — with the credential taken
    # out, since /secrets is the last place one should turn up.
    assert entry["allowed_urls_rejected"] == reported
    assert hidden not in str(entry)
    assert also_hidden not in str(entry)


def test_a_rejected_line_still_says_which_host_it_was(tmp_path):
    """Rebuilt, not blanked: an operator with three permission lines has to be
    able to tell which one is wrong, and the origin is the part that is safe."""
    make_secret(
        tmp_path,
        "app",
        password="p",
        **{ALLOWED_URLS: "https://good.test\nhttps://other.test:8443/admin\n"},
    )
    entry = Catalogue([FilesystemSource(tmp_path)]).entry("app")
    assert entry["allowed_urls_rejected"] == ["https://other.test:8443 (+ a path)"]


def test_an_origin_never_carries_userinfo():
    assert origin("https://user:pass@example.com/x") == "https://example.com"


# ---- the HTTP binding path, which had no test of its own --------------------


@pytest.fixture
def bound_http(tmp_path, monkeypatch):
    """A real server with a real secret, and doubles only at the browser."""
    from starlette.testclient import TestClient

    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import TOKEN

    monkeypatch.delenv("SECRETS_DIRS", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    make_secret(
        tmp_path,
        "nextcloud",
        password="hunter2",
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    typed = []

    def write(
        self,
        session_id,
        text,
        xpath=None,
        url=None,
        clear=True,
        submit=False,
        wait_timeout=30,
        css=None,
        read_back=True,
    ):
        # The signature matters: `routes.py` derives the accepted request fields
        # from it, so a double taking **kwargs would silently drop `url` and
        # make the navigation refusal untestable.
        typed.append((text, read_back))
        return {
            # As the real one does: the read does not happen when it is off.
            "value": text if read_back else None,
            "url": "https://nc.example.com/",
            "title": "Home",
        }

    # Patched on the CLASS, before the server is built: `routes.py` binds each
    # method at registration time, so patching the instance afterwards is too
    # late and the real one dials the Grid.
    from kubed.selenium_flow.core.actions import Actions

    monkeypatch.setattr(Actions, "write", write)
    monkeypatch.setattr(
        Actions,
        "page",
        lambda self, sid: {"url": "https://nc.example.com/login", "title": "Log in"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path)},
            }
        )
    )
    # A named workspace holding a browser: this surface addresses one by naming
    # itself now, so there is no id to put in the body.
    monkeypatch.setattr(server.workspaces, "resolved", lambda name: ("b1", "chrome"))
    client = TestClient(
        server.mcp.server.http_app(), headers={"Sf-Workspace": "desktop"}
    )
    return client, typed


AUTH = {"Authorization": "Bearer test-token-abc123"}


def test_an_http_caller_can_bind_a_secret_it_never_sees(bound_http):
    """The HTTP half of the capability. It existed with no test of its own —
    the end-to-end one drives the MCP tool, and test_surfaces only compares
    registration sets, so resolution, read_back and scrubbing were all free to
    regress silently."""
    client, typed = bound_http
    response = client.post(
        "/browser/write",
        json={
            "selector": {"css": "#password"},
            "secret": {"name": "nextcloud", "key": "password"},
        },
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    # It reached the browser...
    assert typed == [("hunter2", False)]
    # ...the read-back was turned off, not merely redacted...
    # ...and nothing came back.
    assert "hunter2" not in response.text
    assert response.json()["value"] is None
    assert response.json()["text_from"] == "secret"


def test_an_http_write_whose_scrub_fails_answers_the_fixed_sentence(
    bound_http, monkeypatch
):
    """Ruling 2 over HTTP: an ordinary 500, saying the fixed sentence."""
    from kubed.selenium_flow import faults

    client, _ = bound_http

    def broken(self):
        raise OSError("cannot stat hunter2")

    monkeypatch.setattr(secrets.View, "revision", broken)
    response = client.post(
        "/browser/write",
        json={
            "selector": {"css": "#password"},
            "secret": {"name": "nextcloud", "key": "password"},
        },
        headers=AUTH,
    )
    assert response.status_code == 500
    assert response.json() == {"error": faults.SCRUB_FAILED}


def test_an_http_bind_on_a_disallowed_page_is_refused(bound_http, monkeypatch):
    client, typed = bound_http
    response = client.post(
        "/browser/write",
        json={
            "selector": {"css": "#password"},
            "secret": {"name": "nextcloud", "key": "nope"},
        },
        headers=AUTH,
    )
    assert response.status_code == 400
    assert typed == []
    assert "hunter2" not in response.text


def test_an_http_bind_may_not_also_navigate(bound_http):
    """`_at` navigates before typing, so the leash would be checked against the
    page being left."""
    client, typed = bound_http
    response = client.post(
        "/browser/write",
        json={
            "selector": {"css": "#password"},
            "url": "https://evil.test/",
            "secret": {"name": "nextcloud", "key": "password"},
        },
        headers=AUTH,
    )
    assert response.status_code == 400
    assert "may not also navigate" in response.json()["error"]
    assert typed == []


@pytest.mark.parametrize(
    "reference", ["secret", {"name": "x"}, {}, {"param": "email"}, 7]
)
def test_a_malformed_binding_over_http_is_a_400_not_a_500(bound_http, reference):
    """The HTTP surface hands raw JSON to the shared binder, without the typed
    model the MCP parameter has — so the binder has to check the shape itself
    or a caller's mistake reads as our outage."""
    client, _ = bound_http
    response = client.post(
        "/browser/write",
        json={"selector": {"css": "#p"}, "secret": reference},
        headers=AUTH,
    )
    assert response.status_code == 400, response.text


def test_an_http_caller_cannot_ask_for_the_read_back_to_be_skipped(bound_http):
    """`read_back` is an internal switch, not a request field: accepting it
    would let a caller get `value: null` with no binding at all."""
    client, typed = bound_http
    response = client.post(
        "/browser/write",
        json={"selector": {"css": "#p"}, "text": "plain", "read_back": False},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    # The caller asked for False and the action was called with its default,
    # so the field was dropped rather than honoured.
    assert typed == [("plain", True)]
    assert response.json()["value"] == "plain"


def test_port_zero_is_a_port_and_not_the_default(tmp_path):
    """This is the exact-origin boundary, so an edge that collapses two origins
    into one is the kind that matters."""
    assert origin("https://host:0/") == "https://host:0"
    make_secret(tmp_path, "app", password="p", **{ALLOWED_URLS: "https://host:0"})
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    assert catalogue.allows("app", "https://host:0/x") is True
    assert catalogue.allows("app", "https://host/x") is False


def recording(touched):
    """A `Workspaces._touch` that notes each page and browser it is handed,
    and answers as a touch with no reopen's report, nothing to hint and no
    move's notice."""

    def touch(name, url, browser=None, **kw):
        touched.append((url, browser))
        return None, None, None

    return touch


async def test_a_direct_bound_write_never_stores_the_page_it_typed_on(
    tmp_path, monkeypatch
):
    """The third surface of the same rule. It decided by comparing the URL with
    its scrubbed form, so a secret whose value is the marker compared equal and
    the credential URL went into the workspace record — from where a reattach
    would have navigated back to it.
    """
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import NAMED, TOKEN, calling_as

    monkeypatch.delenv("SECRETS_DIRS", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    make_secret(
        tmp_path,
        "nextcloud",
        password="[secret:nextcloud/password]",
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path)},
            }
        )
    )
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(
        server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    monkeypatch.setattr(
        server.actions,
        "page",
        lambda sid: {"url": "https://nc.example.com/login", "title": "Log in"},
    )
    monkeypatch.setattr(
        server.actions,
        "write",
        lambda sid, text, **kw: {
            "value": None,
            # Submitted, so the page carries what was typed.
            "url": f"https://nc.example.com/?q={text}",
            "title": "Home",
        },
    )
    touched = []
    monkeypatch.setattr(server.workspaces, "_touch", recording(touched))

    write = await server.mcp.get_tool("write")
    result = write.fn(
        selector={"css": "#password"},
        secret={"name": "nextcloud", "key": "password"},
        actions=server.actions,
    )
    # The value is the marker itself, which scrub leaves alone (ruling 20), so
    # only `taints` knows it reached the page.
    # The page the value reached is never remembered, whatever the value is —
    # but the workspace is still touched, because withholding the page must not
    # also stop the clock that keeps the workspace alive.
    assert touched == [(None, "browser-1")], "touched as the browser it resolved"
    assert result["url"] == "https://nc.example.com/?q=[secret:nextcloud/password]"


async def test_a_direct_bound_write_still_remembers_an_untouched_page(
    tmp_path, monkeypatch
):
    """The other half: refusing to remember every bound write would lose the
    workspace's page for the ordinary case, where the value never reaches the URL.
    """
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import NAMED, TOKEN, calling_as

    monkeypatch.delenv("SECRETS_DIRS", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    make_secret(
        tmp_path,
        "nextcloud",
        password="hunter2",
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path)},
            }
        )
    )
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(
        server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    monkeypatch.setattr(
        server.actions,
        "page",
        lambda sid: {"url": "https://nc.example.com/login", "title": "Log in"},
    )
    monkeypatch.setattr(
        server.actions,
        "write",
        lambda sid, text, **kw: {
            "value": None,
            "url": "https://nc.example.com/home",
            "title": "Home",
        },
    )
    touched = []
    monkeypatch.setattr(server.workspaces, "_touch", recording(touched))

    write = await server.mcp.get_tool("write")
    write.fn(
        selector={"css": "#password"},
        secret={"name": "nextcloud", "key": "password"},
        actions=server.actions,
    )
    assert touched == [("https://nc.example.com/home", "browser-1")]


VALUE = "p@ss word/1"  # has a quoting form distinct from itself


def _direct(tmp_path, monkeypatch, write):
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import NAMED, TOKEN, calling_as

    monkeypatch.delenv("SECRETS_DIRS", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    make_secret(
        tmp_path,
        "nextcloud",
        password=VALUE,
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path)},
            }
        )
    )
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(
        server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    monkeypatch.setattr(
        server.actions,
        "page",
        lambda sid: {"url": "https://nc.example.com/login", "title": "Log in"},
    )
    monkeypatch.setattr(server.actions, "write", write)
    touched = []
    monkeypatch.setattr(server.workspaces, "_touch", recording(touched))
    return server, touched


async def test_a_direct_bound_write_scrubs_every_spelling_it_comes_back_in(
    tmp_path, monkeypatch
):
    """The result scrub of the third surface, with a value that is not the
    marker: a page that echoes what was typed, in its title and encoded in
    its URL, hands back neither."""

    def write(sid, text, **kw):
        return {
            "value": None,
            "url": f"https://nc.example.com/?q={quote_plus(text)}",
            "title": f"Welcome back, {text}",
        }

    server, touched = _direct(tmp_path, monkeypatch, write)
    tool = await server.mcp.get_tool("write")
    result = tool.fn(
        selector={"css": "#p"},
        secret={"name": "nextcloud", "key": "password"},
        actions=server.actions,
    )
    shown = json.dumps(result)
    assert VALUE not in shown and quote_plus(VALUE) not in shown, shown
    assert result["title"] == "Welcome back, [secret:nextcloud/password]"
    assert result["url"] == "https://nc.example.com/?q=[secret:nextcloud/password]"
    assert touched == [(None, "browser-1")]


async def test_a_direct_bound_writes_failure_never_quotes_the_value(
    tmp_path, monkeypatch
):
    def write(sid, text, **kw):
        raise ValueError(f"could not type {text!r} into #p")

    server, _ = _direct(tmp_path, monkeypatch, write)
    tool = await server.mcp.get_tool("write")
    with pytest.raises(ValueError) as caught:
        tool.fn(
            selector={"css": "#p"},
            secret={"name": "nextcloud", "key": "password"},
            actions=server.actions,
        )
    assert VALUE not in str(caught.value)
    # Scrubbed in place (ruling 23): the same exception, so its type survives.
    assert "[secret:nextcloud/password]" in str(caught.value)


async def test_a_bound_write_after_a_silent_reopen_says_what_came_back(
    tmp_path, monkeypatch
):
    """A bound write is a call like any other: the first one after a reopen
    carries the reopen's report, which `touch` hands over."""
    from kubed.selenium_flow.server import SeleniumMCP

    from .conftest import NAMED, TOKEN, calling_as

    monkeypatch.delenv("SECRETS_DIRS", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    make_secret(
        tmp_path,
        "nextcloud",
        password="hunter2",
        **{ALLOWED_URLS: "https://nc.example.com"},
    )
    server = untabbed(
        SeleniumMCP(
            {
                "grid": {"url": "http://grid.invalid:4444"},
                "auth": {"token": TOKEN},
                "secrets": {"dirs": str(tmp_path)},
            }
        )
    )
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(
        server.workspaces, "resolved", lambda name: ("browser-1", "chrome")
    )
    monkeypatch.setattr(
        server.actions,
        "page",
        lambda sid: {"url": "https://nc.example.com/login", "title": "Log in"},
    )
    monkeypatch.setattr(
        server.actions,
        "write",
        lambda sid, text, **kw: {
            "value": None,
            "url": "https://nc.example.com/home",
            "title": "Home",
        },
    )
    report = {
        "restored": ["nc.example.com"],
        "skipped": [],
        "uri": "workspace://site-data",
    }
    monkeypatch.setattr(
        server.workspaces,
        "_touch",
        lambda name, url, browser=None, **kw: (
            {"cause": "lost", "report": report},
            None,
            None,
        ),
    )

    write = await server.mcp.get_tool("write")
    result = write.fn(
        selector={"css": "#password"},
        secret={"name": "nextcloud", "key": "password"},
        actions=server.actions,
    )
    assert result["site_data"] == report
    assert result["reopened"]["cause"] == "lost"


def test_an_http_binding_naming_two_sources_is_refused(bound_http, monkeypatch):
    """`bind` reads `secret` and ignores whatever else is there, so the shape
    check has to happen before it. A body saying two things is malformed, not a
    request to pick one."""
    client, typed = bound_http
    response = client.post(
        "/browser/write",
        headers=AUTH,
        json={
            "session_id": "browser-1",
            "selector": {"css": "#password"},
            "secret": {"name": "nextcloud", "key": "password"},
            "text": "typed as well",
        },
    )
    assert response.status_code == 400
    assert "not both" in response.json()["error"]
    # Refused before anything was typed.
    assert typed == []


def test_a_workspace_in_use_is_kept_alive_even_when_its_page_is_withheld():
    """`touch` slides the TTL as well as recording the page, and the two are
    separate facts. A login flow binding a secret every few minutes — the exact
    thing secrets exist for — expired out of the store *because* its URL was
    correctly kept out of it.

    Driven through `touch` rather than the store: `Workspace.at` has always
    kept the old page when given nothing, and it was `touch`'s own early return
    that threw the refresh away. A test on the store would have passed
    throughout.
    """
    from kubed.selenium_flow.workspace.store import MemoryStore

    from .conftest import NAMED, NAMED_KEY, manager

    clock = [1000.0]
    store = MemoryStore(ttl=60, clock=lambda: clock[0])
    seated(
        store,
        NAMED,
        record=Session(session_id="browser-1"),
        history=visits("https://nc.test/home"),
    )
    workspaces = manager(store=store)

    clock[0] += 50
    # The page is withheld, the way a bound write withholds it.
    workspaces.touch(NAMED_KEY, None)

    clock[0] += 50  # past the original expiry, inside the slid one
    assert record_of(store, NAMED) is not None, "the session expired while it was used"
    kept = shared_of(store, NAMED)
    assert kept is not None, "the workspace expired while it was being used"
    # And the page it already knew survives being touched with nothing.
    assert kept.page("default") == "https://nc.test/home"


@pytest.mark.parametrize(
    ("body", "refusal"),
    [
        # There is no "two sources" any more — a secret is one argument. What is
        # still refusable, and still refused on every surface, is naming the value
        # twice: `text` beside `secret` says two things that cannot both be true.
        pytest.param(
            {
                "session_id": "browser-1",
                "selector": {"css": "#password"},
                "text": "typed as well",
                "secret": {"name": "nextcloud", "key": "password"},
            },
            "not both",
            id="every-surface-refuses-a-value-given-twice",
        ),
        pytest.param(
            {
                "session_id": "browser-1",
                "selector": {"css": "#password"},
                "secret": {"name": "nextcloud", "key": "password", "namespace": "x"},
            },
            "does not take namespace",
            id="an-http-reference-with-an-unknown-field-is-a-400",
        ),
    ],
)
async def test_a_bound_write_with_a_bad_reference_is_a_400(bound_http, body, refusal):
    client, typed = bound_http
    response = client.post("/browser/write", headers=AUTH, json=body)
    assert response.status_code == 400
    assert refusal in response.json()["error"]
    assert typed == []


def test_a_leash_and_a_value_always_describe_the_same_secret(tmp_path):
    """The policy was read from a cached listing while the owner was resolved by
    walking the sources live. A name appearing in a higher-priority directory
    during the TTL meant one secret's leash was checked and another's value was
    returned."""
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    # Only the low-priority directory has it to begin with.
    make_secret(second, "shared", password="old", **{ALLOWED_URLS: "https://b.test"})

    clock = [1000.0]
    catalogue = Catalogue(
        [FilesystemSource(first), FilesystemSource(second)],
        ttl=60,
        clock=lambda: clock[0],
    )
    assert catalogue.allows("shared", "https://b.test/") is True

    # A higher-priority secret of the same name appears inside the TTL.
    make_secret(first, "shared", password="new", **{ALLOWED_URLS: "https://a.test"})

    # The snapshot has not expired, so the whole bind still describes the old
    # secret: its leash AND its value. Not one of each.
    assert catalogue.allows("shared", "https://b.test/") is True
    assert catalogue.value("shared", "password") == "old"

    clock[0] += 61  # the snapshot expires and the new owner takes over, whole
    assert catalogue.allows("shared", "https://a.test/") is True
    assert catalogue.allows("shared", "https://b.test/") is False
    assert catalogue.value("shared", "password") == "new"


@pytest.mark.parametrize(
    "reference",
    [
        {"name": "nextcloud", "key": "password", "namespace": "other"},
        {"name": "nextcloud", "kye": "password"},
        {"name": "nextcloud", "key": "password", "kye": "x"},
    ],
)
def test_a_reference_with_a_field_the_binder_ignores_is_refused(bindable, reference):
    """The binder read `name` and `key` and dropped the rest, so over HTTP a
    reference could run as a different binding than it described — while the
    validator and the MCP model both refused the same shape."""
    with pytest.raises(secrets.Refused):
        secrets.bind(bindable, {"secret": reference}, "https://nc.example.com/login")


async def test_the_http_catalogue_is_in_the_published_contract(secret_server):
    """The route shipped without an operation in the spec, so an HTTP caller
    could not discover it and the wiki had no page (Copilot, #39). Held to the
    real response: every field the catalogue returns is declared."""
    from starlette.testclient import TestClient

    from kubed.selenium_flow.core.capabilities import ENDPOINTS
    from kubed.selenium_flow.spec import build_spec

    from .conftest import NAMED, TOKEN

    spec = await build_spec(secret_server.mcp, ENDPOINTS, "", authenticated=True)
    operation = spec["paths"]["/secrets"]["get"]
    assert operation["x-mcp-resource"] == secrets.LIST_URI

    body = (
        TestClient(secret_server.mcp.server.http_app())
        .get(
            "/secrets",
            headers={"Authorization": f"Bearer {TOKEN}", "Sf-Workspace": NAMED},
        )
        .json()
    )
    schemas = spec["components"]["schemas"]
    assert not set(body) - set(schemas["SecretList"]["properties"])
    for entry in body["secrets"]:
        undeclared = set(entry) - set(schemas["SecretEntry"]["properties"])
        assert not undeclared, undeclared


# ---- the leash sees the frame (F2) -------------------------------------------

ALLOWED = "https://nc.example.com"
ELSEWHERE = "https://evil.test"


def write_host():
    """The `Workspaces` a bound write asks of, for a browser ``b1``: secrets
    off, nothing recorded, and its tabs never checked."""
    return SimpleNamespace(
        resolved=lambda name: ("b1", "chrome"),
        settle=lambda *a, **k: None,
        failed=lambda *a, **k: None,
        followed=lambda *a, **k: {},
        _arrived=lambda *a: None,
        calls=Calls(),
        origins=Origins(),
        scrubber=Scrubber(None, ttl=60),
    )


@pytest.fixture
def framed(tmp_path):
    """A real `Actions` on a scripted browser whose top page is allowed, and a
    write that records what reached it instead of typing."""
    from types import SimpleNamespace

    from kubed.selenium_flow.core.actions import Actions

    from .fakes import ScriptedDriver

    make_secret(tmp_path, "nextcloud", password="hunter2", **{ALLOWED_URLS: ALLOWED})
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    typed = []

    def build(frame_origin=None, top=ALLOWED, forged=False):
        # The selected context's origin is the top page's unless a frame is
        # selected; `forged` is a frame that ran `self = top`, so a check that
        # reads `window.self` says it is not one.
        scripts = {"location.origin": frame_origin or top}
        if forged:
            scripts = {"window.self": False, **scripts}
        driver = ScriptedDriver(url=f"{top}/login", title="Log in", scripts=scripts)
        actions = Actions(SimpleNamespace(reconnect=lambda session_id: driver))
        actions.write = lambda session_id, text, **_: (
            typed.append(text)
            or {
                "value": None,
                "url": f"{ALLOWED}/login",
                "title": "Log in",
            }
        )
        return actions

    held = write_host()

    def write(frame_origin=None, top=ALLOWED, forged=False):
        return secrets.perform_write(
            catalogue,
            build(frame_origin, top, forged),
            held,
            "desktop",
            {
                "selector": {"css": "#p"},
                "secret": {"name": "nextcloud", "key": "password"},
            },
        )

    return write, typed


def test_a_secret_is_never_typed_into_a_frame_from_another_origin(framed):
    """The top page is allowed; the field is in a frame the session switched
    into, and the frame is someone else's. The keystroke lands in the frame, so
    the frame's origin is checked too, and the refusal names it."""
    write, typed = framed
    with pytest.raises(secrets.Refused) as refused:
        write(frame_origin=ELSEWHERE)
    assert f"may not be used on {ELSEWHERE}" in str(refused.value)
    assert typed == []


def test_an_allowed_frame_inside_a_page_that_is_not_allowed_is_refused(framed):
    """The frame tightens the leash and never loosens it: what the top-page
    check refused is still refused, in the words it always used."""
    write, typed = framed
    with pytest.raises(secrets.Refused) as refused:
        write(frame_origin=ALLOWED, top=ELSEWHERE)
    assert str(refused.value) == (
        f"the secret 'nextcloud' may not be used on {ELSEWHERE}. It allows: {ALLOWED}"
    )
    assert typed == []


@pytest.mark.parametrize(
    "frame_origin,named", [(ELSEWHERE, ELSEWHERE), ("null", "this page")]
)
def test_a_frame_that_forges_self_is_still_checked(framed, frame_origin, named):
    """A hostile frame runs `self = top`. The origin is read whatever any frame
    check says, so the frame is still refused, and an opaque one too."""
    write, typed = framed
    with pytest.raises(secrets.Refused) as refused:
        write(frame_origin=frame_origin, forged=True)
    assert f"may not be used on {named}." in str(refused.value)
    assert typed == []


def test_a_frame_of_an_allowed_origin_takes_the_secret(framed):
    write, typed = framed
    write(frame_origin=ALLOWED)
    assert typed == ["hunter2"]


def test_the_top_page_is_checked_when_no_frame_is_selected(framed):
    write, typed = framed
    write()
    assert typed == ["hunter2"]


@pytest.mark.parametrize(
    "top,frame,named",
    [(ALLOWED, ELSEWHERE, ELSEWHERE), (ELSEWHERE, ALLOWED, ELSEWHERE)],
)
def test_a_flow_step_is_held_to_the_page_and_the_frame(tmp_path, top, frame, named):
    """The other place a secret is bound reads the page the same way, and needs
    both allowed too."""
    from kubed.selenium_flow.flows.run import run

    from .fakes import FakeActions

    make_secret(tmp_path, "nextcloud", password="hunter2", **{ALLOWED_URLS: ALLOWED})

    class InAFrame(FakeActions):
        def page(self, session_id):
            return {"url": f"{top}/login", "title": "Log in", "frame_origin": frame}

    actions = InAFrame()
    step = {
        "tool": "write",
        "args": {
            "selector": {"css": "#p"},
            "secret": {"name": "nextcloud", "key": "password"},
        },
    }
    report = run(
        actions,
        {"name": "login", "steps": [step]},
        "b",
        catalogue=Catalogue([FilesystemSource(tmp_path)]),
        library="a",
    )
    assert report["status"] == "failed"
    assert f"may not be used on {named}" in report["steps"][0]["error"]
    assert actions.calls == []


# ---- the leash sees the frame element too (final review C1) ------------------

FRAME_REFUSAL = (
    "a secret cannot be typed into an element that hosts another document; "
    "switch into the frame first"
)


@pytest.fixture
def targeting(tmp_path):
    """A real `Actions` on a scripted browser on an allowed page with nothing
    framed selected, whose selector finds an element of the tag a test sets.
    Keys sent to an `<iframe>` land in its document whatever context is
    selected, so the leash's two origins say nothing about where they go."""
    from types import SimpleNamespace

    from kubed.selenium_flow.core.actions import Actions

    from .fakes import ScriptedDriver

    make_secret(tmp_path, "nextcloud", password="hunter2", **{ALLOWED_URLS: ALLOWED})
    catalogue = Catalogue([FilesystemSource(tmp_path)])
    driver = ScriptedDriver(
        url=f"{ALLOWED}/login", title="Log in", scripts={"location.origin": ALLOWED}
    )
    actions = Actions(SimpleNamespace(reconnect=lambda session_id: driver))
    return catalogue, driver, actions


def typed_into(driver):
    return [entry[2:] for entry in driver.log if entry[:2] == ("element", "send_keys")]


@pytest.mark.parametrize(
    "tag", ["iframe", "frame", "object", "embed", "fencedframe", "portal", "IFRAME"]
)
def test_a_direct_bound_write_never_types_into_a_frame_element(targeting, tag):
    from kubed.selenium_flow.errors import status_for

    catalogue, driver, actions = targeting
    driver.element.tag = tag
    held = write_host()
    with pytest.raises(ValueError) as refused:
        secrets.perform_write(
            catalogue,
            actions,
            held,
            "desktop",
            {
                "selector": {"css": "iframe#xo"},
                "clear": False,
                "secret": {"name": "nextcloud", "key": "password"},
            },
        )
    assert str(refused.value) == FRAME_REFUSAL
    assert status_for(refused.value) == 400
    assert typed_into(driver) == []
    assert ("element", "clear") not in driver.log


def test_a_flow_step_never_types_a_secret_into_a_frame_element(targeting):
    from kubed.selenium_flow.flows.run import run

    catalogue, driver, actions = targeting
    driver.element.tag = "iframe"
    step = {
        "tool": "write",
        "args": {
            "selector": {"css": "iframe#xo"},
            "secret": {"name": "nextcloud", "key": "password"},
        },
    }
    report = run(
        actions,
        {"name": "login", "steps": [step]},
        "b",
        catalogue=catalogue,
        library="a",
    )
    assert report["status"] == "failed"
    assert report["steps"][0]["error"] == FRAME_REFUSAL
    assert typed_into(driver) == []


@pytest.mark.parametrize("tag", ["input", "div", "textarea"])
def test_a_bound_write_into_a_field_still_types(targeting, tag):
    catalogue, driver, actions = targeting
    driver.element.tag = tag
    held = write_host()
    shown = secrets.perform_write(
        catalogue,
        actions,
        held,
        "desktop",
        {"selector": {"css": "#p"}, "secret": {"name": "nextcloud", "key": "password"}},
    )
    assert typed_into(driver) == [("hunter2",)]
    assert "hunter2" not in json.dumps(shown)


def test_an_unbound_write_into_a_frame_element_still_types(targeting):
    """A rich-text editor is an iframe, and typing literal text into one is
    legal: only a bound value has a leash to escape."""
    _, driver, actions = targeting
    driver.element.tag = "iframe"
    actions.write("b1", "hello", selector={"css": "iframe.editor"})
    assert typed_into(driver) == [("hello",)]


async def test_a_direct_bound_writes_dead_browser_keeps_its_type_and_status(
    tmp_path, monkeypatch
):
    """Ruling 23: scrubbed in place, so a dead browser stays a 404 and is not
    rewrapped as the 400 a ValueError is."""
    from selenium.common.exceptions import InvalidSessionIdException

    from kubed.selenium_flow import errors

    def write(sid, text, **kw):
        raise InvalidSessionIdException(f"window gone while typing {text!r}")

    server, _ = _direct(tmp_path, monkeypatch, write)
    tool = await server.mcp.get_tool("write")
    with pytest.raises(InvalidSessionIdException) as caught:
        tool.fn(
            selector={"css": "#p"},
            secret={"name": "nextcloud", "key": "password"},
            actions=server.actions,
        )
    assert errors.status_for(caught.value) == 404
    assert VALUE not in str(caught.value)
    assert "[secret:nextcloud/password]" in str(caught.value)


async def test_a_failed_bound_write_keeps_its_status(tmp_path, monkeypatch):
    """Ruling 23, through the scope's scrub too: the error keeps its type, so
    its status is the one its type has (a `NoSession` is the caller's 400)."""
    from kubed.selenium_flow import errors, faults

    def write(sid, text, **kw):
        raise faults.NoSession(f"no session while typing {text!r}")

    server, touched = _direct(tmp_path, monkeypatch, write)
    tool = await server.mcp.get_tool("write")
    with pytest.raises(faults.NoSession) as caught:
        tool.fn(
            selector={"css": "#p"},
            secret={"name": "nextcloud", "key": "password"},
            actions=server.actions,
        )
    assert type(caught.value) is faults.NoSession
    assert errors.status_for(caught.value) == errors.status_for(faults.NoSession("x"))
    assert VALUE not in faults.message(caught.value)
    assert "[secret:nextcloud/password]" in faults.message(caught.value)
    assert touched == []
    server.workspaces.scrubber.close()


async def test_an_mcp_write_whose_scrub_fails_answers_the_fixed_sentence(
    tmp_path, monkeypatch, caplog
):
    """Ruling 2 over MCP: a tool error saying the fixed sentence, nothing else."""
    from fastmcp import Client

    from kubed.selenium_flow import faults

    def write(sid, text, **kw):
        return {"value": None, "url": "https://nc.example.com/", "title": text}

    server, _ = _direct(tmp_path, monkeypatch, write)

    def broken(self):
        raise OSError(f"cannot stat {VALUE}")

    monkeypatch.setattr(secrets.View, "revision", broken)
    async with Client(server.mcp.server) as client:
        result = await client.call_tool(
            "write",
            {
                "selector": {"css": "#p"},
                "secret": {"name": "nextcloud", "key": "password"},
            },
            raise_on_error=False,
        )
    assert result.is_error
    text = result.content[0].text
    assert text.endswith(faults.SCRUB_FAILED) and VALUE not in text
    assert "ScrubFailed" in caplog.text and VALUE not in caplog.text


async def test_a_bound_write_marks_the_value_in_its_result(tmp_path, monkeypatch):
    """The value comes back as its marker wherever the page echoes it, and the
    URL it reached is withheld from the record."""

    def write(sid, text, **kw):
        return {
            "value": None,
            "url": f"https://nc.example.com/?q={quote_plus(text)}",
            "title": "Home",
            "html": f"<p>{text}</p>",
        }

    server, touched = _direct(tmp_path, monkeypatch, write)
    tool = await server.mcp.get_tool("write")
    result = tool.fn(
        selector={"css": "#p"},
        secret={"name": "nextcloud", "key": "password"},
        actions=server.actions,
    )
    assert result["html"] == "<p>[secret:nextcloud/password]</p>"
    assert "<hidden>" not in json.dumps(result)
    assert touched == [(None, "browser-1")]
    server.workspaces.scrubber.close()


# ---- the forms of an origin, and when they rotate -----------------------------


def swap(path, text):
    """Replace a file the way Kubernetes does: a new file, then a rename."""
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text)
    fresh.replace(path)


def test_forms_for_an_origin_are_the_secrets_allowed_there(tmp_path):
    catalogue = make(
        tmp_path,
        {
            "a": {"password": "alpha-1", "_allowed_urls": "https://a.test"},
            "b": {"password": "bravo-2", "_allowed_urls": "https://b.test"},
            "open": {"password": "open-3"},
        },
    )
    forms = catalogue.forms_for("https://a.test")
    assert forms.ids == {("a", "password")}
    assert not catalogue.forms_for("https://nowhere.test")


def test_leashed_is_every_usable_secret_and_never_a_refused_one(tmp_path):
    catalogue = make(
        tmp_path,
        {
            "a": {"password": "alpha-1", "_allowed_urls": "https://a.test"},
            "b": {"password": "bravo-2", "_allowed_urls": "https://b.test"},
            "open": {"password": "open-3"},
            "broken": {"password": "broken-4", "_allowed_urls": "not a url"},
        },
    )
    assert catalogue.leashed().ids == {("a", "password"), ("b", "password")}


def test_the_revision_moves_when_a_key_file_is_replaced(tmp_path):
    clock = [0.0]
    catalogue = make(
        tmp_path,
        {"a": {"password": "one", "_allowed_urls": "https://a.test"}},
        clock=lambda: clock[0],
    )
    before = catalogue.revision()
    swap(tmp_path / "a" / "password", "two")
    assert catalogue.revision() == before
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.revision() != before


def test_a_key_that_cannot_be_read_adds_nothing(tmp_path, monkeypatch):
    catalogue = make(
        tmp_path,
        {
            "a": {
                "password": "alpha-1",
                "username": "alice-9",
                "_allowed_urls": "https://a.test",
            }
        },
    )
    real = catalogue.value

    def flaky(name, key):
        if key == "password":
            raise PermissionError("alpha-1")
        return real(name, key)

    monkeypatch.setattr(catalogue, "value", flaky)
    forms = catalogue.forms_for("https://a.test")
    assert forms.ids == {("a", "username")}
    assert catalogue.leashed().ids == {("a", "username")}


def test_forms_for_never_reads_a_refused_secret(tmp_path, monkeypatch):
    catalogue = make(
        tmp_path,
        {
            "a": {"password": "alpha-1", "_allowed_urls": "https://a.test"},
            "open": {"password": "open-3"},
        },
    )
    read = []
    real = catalogue.value
    monkeypatch.setattr(
        catalogue, "value", lambda name, key: read.append(name) or real(name, key)
    )
    catalogue.forms_for("https://a.test")
    catalogue.leashed()
    assert set(read) == {"a"}


def test_config_keys_that_never_rotate_keep_the_revision(tmp_path):
    from kubed.selenium_flow.config import FromEnv, FromFile, FromValue, SecretEntry

    keyfile = tmp_path / "cert"
    keyfile.write_text("one")
    clock = [0.0]
    conf = ConfigEntries(
        {
            "a": SecretEntry(
                allowed_urls=["https://a.test"],
                keys={
                    "token": FromEnv(env="A_TOKEN"),
                    "pin": FromValue(value="4321"),
                    "cert": FromFile(file=str(keyfile)),
                },
            )
        },
        None,
        environ={"A_TOKEN": "tok-123456"},
    )
    catalogue = Catalogue([], clock=lambda: clock[0], config=conf)
    before = catalogue.revision()
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.revision() == before


def test_config_keys_stamp_only_a_file(tmp_path):
    from kubed.selenium_flow.config import FromFile, FromValue

    path = tmp_path / "k"
    path.write_text("v")
    conf = ConfigEntries({}, None)
    assert conf.stamp(FromValue(value="x")) == ()
    assert conf.stamp(FromFile(file=str(path)))
    assert conf.stamp(FromFile(file=str(tmp_path / "missing"))) == ()


def test_a_directory_secret_with_a_config_file_key_lists_and_rotates(tmp_path):
    from kubed.selenium_flow.config import FromFile, SecretEntry

    root = tmp_path / "dir"
    make_secret(root, "a", username="alice-9", _allowed_urls="https://a.test")
    keyfile = tmp_path / "override"
    keyfile.write_text("one")
    clock = [0.0]
    conf = ConfigEntries(
        {"a": SecretEntry(keys={"password": FromFile(file=str(keyfile))})}, None
    )
    catalogue = Catalogue([FilesystemSource(root)], clock=lambda: clock[0], config=conf)
    assert catalogue.shared_view().listing()["count"] == 1
    assert catalogue.allows("a", "https://a.test/x")
    assert catalogue.forms_for("https://a.test").ids == {
        ("a", "username"),
        ("a", "password"),
    }
    before = catalogue.revision()
    swap(keyfile, "two")
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.revision() != before


def ldap(tmp_path, **keys):
    """``ldap`` from a directory, leashed to a.test, with ``keys`` over it."""
    root = tmp_path / "dir"
    make_secret(
        root,
        "ldap",
        username="drk-user",
        password="hunter2",
        _allowed_urls="https://a.test",
    )
    conf = ConfigEntries({"ldap": SecretEntry(keys=keys)}, None)
    return Catalogue([FilesystemSource(root)], config=conf)


def test_a_directory_key_not_masked_is_bound_but_never_in_the_forms(tmp_path):
    catalogue = ldap(tmp_path, username=KeySettings(masked=False))
    entry = catalogue.entry("ldap")
    assert entry["keys"] == ["password", "username"]
    assert entry["key_sources"] == {
        "password": {"from": "filesystem"},
        "username": {"from": "filesystem", "masked": False},
    }
    assert catalogue.forms_for("https://a.test").ids == {("ldap", "password")}
    assert catalogue.leashed().ids == {("ldap", "password")}
    reference = {"name": "ldap", "key": "username"}
    assert secrets.bind(catalogue, reference, "https://a.test/login") == "drk-user"


def test_a_config_key_not_masked_is_never_in_the_forms(tmp_path):
    catalogue = ldap(tmp_path, username=FromValue(value="drk-other", masked=False))
    sources = catalogue.entry("ldap")["key_sources"]
    assert sources["username"] == {"from": "value", "masked": False}
    assert catalogue.leashed().ids == {("ldap", "password")}


def test_masked_on_a_key_no_directory_has_is_unresolved(tmp_path):
    catalogue = ldap(tmp_path, email=KeySettings(masked=False))
    entry = catalogue.entry("ldap")
    assert entry["keys"] == ["password", "username"]
    assert entry["keys_unresolved"] == [{"key": "email", "reason": secrets.NO_SUCH_KEY}]
    assert "email" not in entry["key_sources"]


def test_a_key_is_masked_unless_set_otherwise(tmp_path):
    keyfile = tmp_path / "pw"
    keyfile.write_text("other-pw")
    catalogue = ldap(
        tmp_path,
        username=KeySettings(masked=True),
        password=FromFile(file=str(keyfile)),
    )
    assert catalogue.leashed().ids == {("ldap", "password"), ("ldap", "username")}
    sources = catalogue.entry("ldap")["key_sources"]
    assert all("masked" not in s for s in sources.values())


@pytest.mark.parametrize("leash", [None, "https://b.test"])
def test_a_leash_edit_moves_the_revision_and_the_origins_forms(tmp_path, leash):
    """Adding an origin to a secret's leash rescopes it: the revision moves, so
    a browser rebuilds its sets, and the origin's forms hold it (final review 1)."""
    keys = {"password": "alpha-1"}
    if leash:
        keys["_allowed_urls"] = leash
    clock = [0.0]
    catalogue = make(tmp_path, {"a": keys}, clock=lambda: clock[0])
    before = catalogue.revision()
    assert not catalogue.forms_for("https://a.test")
    swap(tmp_path / "a" / "_allowed_urls", "https://b.test\nhttps://a.test\n")
    clock[0] += secrets.CACHE_SECONDS + 1
    assert catalogue.allows("a", "https://a.test/")
    assert catalogue.revision() != before
    assert catalogue.forms_for("https://a.test").ids == {("a", "password")}


def test_a_leash_edit_rebuilds_the_browsers_set(tmp_path):
    """Through the scrubber: a set built before the edit is not taken as current."""
    clock = [0.0]
    catalogue = make(
        tmp_path,
        {"a": {"password": "alpha-1", "_allowed_urls": "https://b.test"}},
        clock=lambda: clock[0],
    )
    scrubber = Scrubber(catalogue, ttl=60)
    try:
        scrubber.build("w", "g1", "https://a.test").result(5)
        shown, _ = scrubber.result("w", "g1", {"t": "alpha-1"}, ["https://a.test"] * 2)
        assert shown == {"t": "alpha-1"}  # not allowed there yet
        swap(tmp_path / "a" / "_allowed_urls", "https://b.test\nhttps://a.test\n")
        clock[0] += secrets.CACHE_SECONDS + 1
        shown, _ = scrubber.result("w", "g1", {"t": "alpha-1"}, ["https://a.test"] * 2)
        assert shown == {"t": "[secret:a/password]"}
    finally:
        scrubber.close()


IPV6 = ["https://[::1]:8443", "http://[::1]", "https://[2001:db8::7]"]


@pytest.mark.parametrize("leash", IPV6)
def test_an_ipv6_literal_is_in_scope_where_it_is_allowed(tmp_path, leash):
    """`forms_for` takes an origin as `scope_origin` spells it, unbracketed, and
    never parses it again (final review 2)."""
    catalogue = make(tmp_path, {"a": {"password": "alpha-1", "_allowed_urls": leash}})
    url = leash + "/login"
    assert catalogue.allows("a", url)
    assert catalogue.forms_for(secrets.origin(url)).ids == {("a", "password")}
    assert catalogue.leashed().ids == {("a", "password")}


AGREEMENT = [  # (a URL, the `_allowed_urls` line naming its origin, or None)
    ("https://a.test/x", "https://a.test"),
    ("HTTPS://A.Test/", "https://a.test"),
    ("https://a.test:443/", "https://a.test:443"),
    ("https://a.test:8443/x", "https://a.test:8443"),
    ("https://user:pw@a.test/", "https://a.test"),
    ("http://[::1]:8080/", "http://[::1]:8080"),
    ("https://[2001:db8::7]/", "https://[2001:db8::7]"),
    ("chrome-error://chromewebdata/", "chrome-error://chromewebdata"),
    ("about:blank", None),
    ("data:text/html,hi", None),
    ("javascript:alert(1)", None),
    ("file:///etc/hosts", None),
    ("", None),
]


@pytest.mark.parametrize("url,leash", AGREEMENT)
def test_allows_and_forms_for_agree_on_every_origin_shape(tmp_path, url, leash):
    """A secret leashed to a URL's own origin is in scope there exactly when it
    may be typed there; an opaque page has no origin a leash can name."""
    keys = {"password": "alpha-1", "_allowed_urls": leash or "https://elsewhere.test"}
    catalogue = make(tmp_path, {"a": keys})
    in_scope = ("a", "password") in catalogue.forms_for(secrets.origin(url)).ids
    assert catalogue.allows("a", url) is in_scope
    assert in_scope is bool(leash)
