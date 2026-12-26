"""Serving the built UI, and serving without one."""

import html
import json
import logging
import pathlib
import re
import shutil

import pytest
from starlette.testclient import TestClient

from kubed.selenium_flow.config import OidcSettings
from kubed.selenium_flow.http.admin import page as admin
from kubed.selenium_flow.mcp import apps
from kubed.selenium_flow.server import SeleniumMCP

from .conftest import SHELL, TOKEN
from .jwks import AUDIENCE

pytestmark = pytest.mark.unit

UI = pathlib.Path(__file__).resolve().parent.parent / "ui"
FLOW_TS = UI / "src" / "admin" / "flow.ts"
SHELLS = UI / "public"


def _server():
    return SeleniumMCP(
        {"grid": {"url": "http://grid.invalid:4444"}, "auth": {"token": TOKEN}}
    )


def test_without_a_build_the_page_is_the_placeholder():
    res = TestClient(_server().mcp.server.http_app()).get("/")
    assert res.status_code == 200
    assert res.text == admin.PLACEHOLDER
    assert (
        "<title>Selenium Flow</title>" in res.text
        and "<h1>Selenium Flow</h1>" in res.text
    )


def test_live_js_is_served_with_an_etag_and_answers_304(built_ui):
    client = TestClient(_server().mcp.server.http_app())
    res = client.get("/live.js")
    assert res.status_code == 200 and res.text == "/* live js */"
    assert res.headers["content-type"].startswith("text/javascript")
    assert res.headers["cache-control"] == "no-cache"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert re.fullmatch(r'"[0-9a-f]{32}"', res.headers["etag"])
    again = client.get("/live.js", headers={"If-None-Match": res.headers["etag"]})
    assert again.status_code == 304
    assert (
        client.get("/live.js", headers={"If-None-Match": '"other"'}).status_code == 200
    )


def test_live_js_needs_no_credential_and_a_rebuild_changes_its_etag(built_ui):
    client = TestClient(_server().mcp.server.http_app())
    first = client.get("/live.js").headers["etag"]
    (built_ui / "live.js").write_text("/* live js, rebuilt */")
    second = client.get("/live.js")
    assert second.text == "/* live js, rebuilt */" and second.headers["etag"] != first


def test_without_a_build_live_js_is_404():
    res = TestClient(_server().mcp.server.http_app()).get("/live.js")
    assert res.status_code == 404
    assert res.json() == {"error": "the live view is not built"}


def test_without_a_build_no_app_is_offered_and_the_files_resource_stays():
    import asyncio

    uris = {str(r.uri) for r in asyncio.run(_server().mcp.server.list_resources())}
    assert apps.RESOURCE_URI not in uris
    assert "workspace://files" in uris


def test_without_a_build_startup_says_how_to_build(caplog):
    with caplog.at_level(logging.INFO):
        _server()
    assert any("npm --prefix ui run build" in r.getMessage() for r in caplog.records)


def test_with_a_build_the_page_inlines_its_bundle_and_fills_the_server_values(built_ui):
    res = TestClient(_server().mcp.server.http_app()).get("/")
    assert "/* admin css */" in res.text and "/* admin js */" in res.text
    assert 'data-console="/"' in res.text and 'data-mount=""' in res.text
    assert "__" not in res.text.replace("__init__", "")


def test_a_server_value_is_escaped_for_the_attribute_it_lands_in(built_ui):
    """A quote in the mount prefix must not end ``data-mount`` early."""
    out = admin.page("admin", MOUNT='/a"><b>&', CONSOLE="/")
    assert 'data-mount="/a&quot;&gt;&lt;b&gt;&amp;"' in out
    assert "<b>" not in out


def test_a_server_value_shaped_like_a_bundle_placeholder_is_not_rescanned(built_ui):
    """A configured value that happens to read ``__JS__`` or ``__CSS__`` is
    data in an attribute, not a second slot for the bundle — the whole shell
    is filled in one pass so a substitution is never rescanned for one."""
    out = admin.page("admin", MOUNT="/__JS__", CONSOLE="/__CSS__")
    assert 'data-mount="/__JS__"' in out
    assert 'data-console="/__CSS__"' in out
    assert out.count("/* admin css */") == 1
    assert out.count("/* admin js */") == 1


def test_the_bundle_goes_in_after_the_placeholders(built_ui):
    """A placeholder-shaped string inside the bundle is never substituted."""
    (built_ui / "admin.js").write_text("const s = '__MOUNT__'")
    assert "const s = '__MOUNT__'" in admin.page("admin", MOUNT="/flow", CONSOLE="/")


def test_one_bundle_is_never_searched_for_the_other(built_ui):
    """The stylesheet goes in first; a `__JS__` inside it is text, not a slot."""
    (built_ui / "admin.css").write_text("/* __JS__ */")
    out = admin.page("admin", MOUNT="", CONSOLE="/")
    assert "<style>/* __JS__ */</style>" in out
    assert '<script type="module">/* admin js */</script>' in out


def test_a_script_close_in_the_bundle_cannot_end_the_inline_script(built_ui):
    (built_ui / "admin.js").write_text(
        "const s = '</script><b>'; const t = '</SCRIPT>'"
    )
    out = admin.page("admin", MOUNT="", CONSOLE="/")
    assert out.count("</script>") == 1 and "</SCRIPT>" not in out


def test_a_placeholder_named_in_a_shell_comment_does_not_take_the_bundle(built_ui):
    """The bundle goes in once, so it has to go in where it runs — not into a
    comment that mentions the placeholder, leaving the real one unfilled."""
    shell = "<!-- __CSS__ and __JS__ are the bundle -->\n" + SHELL.format(name="admin")
    (built_ui / "admin.html").write_text(shell)
    out = admin.page("admin", MOUNT="", CONSOLE="/")
    assert "<style>/* admin css */</style>" in out
    assert '<script type="module">/* admin js */</script>' in out
    assert "__CSS__" not in out and "__JS__" not in out


@pytest.mark.skipif(
    not SHELLS.is_dir(), reason="ui/ is not in this tree (an sdist without it)"
)
@pytest.mark.parametrize("name", ["admin", "app"])
def test_the_real_shells_are_filled_completely(built_ui, name):
    """Against the shells the build actually copies, not a stand-in."""
    shutil.copy(SHELLS / f"{name}.html", built_ui / f"{name}.html")
    out = admin.page(name, MOUNT="/flow", CONSOLE="/", OIDC="")
    assert f"<style>/* {name} css */</style>" in out
    assert f">/* {name} js */</script>" in out
    assert not re.search(r"__[A-Z]+__", out)


def test_ui_built_needs_all_three_files(ui_dir):
    (ui_dir / "admin.html").write_text("x")
    (ui_dir / "admin.js").write_text("x")
    assert not admin.ui_built("admin")
    (ui_dir / "admin.css").write_text("x")
    assert admin.ui_built("admin")


async def test_with_a_build_the_app_shell_is_a_ui_resource(built_ui):
    uris = {str(r.uri) for r in await _server().mcp.server.list_resources()}
    assert apps.RESOURCE_URI in uris


def test_the_app_csp_admits_our_own_origin_and_nothing_else():
    """The SDK is bundled now, so no CDN is declared (spec, difference 1)."""
    csp = apps.config_for("https://selenium.example.com/flow").csp
    assert csp.resource_domains == ["https://selenium.example.com"]
    assert csp.connect_domains == ["https://selenium.example.com"]


@pytest.mark.skipif(
    not FLOW_TS.is_file(), reason="ui/ is not in this tree (an sdist without it)"
)
def test_every_runnable_action_has_a_glyph_and_no_glyph_is_stale():
    """An outline row drops the tool's name, so a tool with no icon would be a
    step with no identity; the unknown glyph is reserved for a flow naming an
    action that does not exist. And a glyph for an action the runner no longer
    knows is a rename that only half happened."""
    from kubed.selenium_flow.flows.api import RUNNABLE

    body = re.search(
        r"export const TOOL_ICON[^=]*=\s*\{(.*?)\n\}", FLOW_TS.read_text(), re.DOTALL
    )
    assert body, "TOOL_ICON is no longer an object literal in flow.ts"
    keys = set(re.findall(r"(?:^|[\s,{])([A-Za-z_]\w*)\s*:", body.group(1)))
    assert keys, "no keys parsed out of TOOL_ICON"
    assert sorted(set(RUNNABLE) - keys) == [], "runnable actions with no glyph"
    assert sorted(keys - set(RUNNABLE)) == [], (
        "glyphs for actions the runner does not know"
    )


def test_the_page_is_built_once_and_rebuilt_when_the_ui_is(built_ui, monkeypatch):
    reads = []
    real = admin.read
    monkeypatch.setattr(admin, "read", lambda n: reads.append(n) or real(n))
    first = admin.page("admin", MOUNT="/flow", CONSOLE="/")
    assert admin.page("admin", MOUNT="/flow", CONSOLE="/") == first
    assert len(reads) == 3, "the second call re-read the shell"
    admin.page("admin", MOUNT="/other", CONSOLE="/")
    assert len(reads) == 6, "another mount is another page"
    (built_ui / "admin.js").write_text("/* a rebuilt admin js */")
    assert "/* a rebuilt admin js */" in admin.page("admin", MOUNT="/flow", CONSOLE="/")


def test_the_page_says_to_revalidate_and_answers_304_to_its_etag(built_ui):
    client = TestClient(_server().mcp.server.http_app())
    res = client.get("/")
    etag = res.headers["etag"]
    assert res.headers["cache-control"] == "no-cache"
    assert etag.startswith('"') and etag.endswith('"')
    for sent in (etag, f"W/{etag}", f'"nope", {etag}', "*"):
        again = client.get("/", headers={"If-None-Match": sent})
        assert again.status_code == 304 and again.content == b"", sent
        assert again.headers["etag"] == etag
    assert client.get("/", headers={"If-None-Match": '"stale"'}).text == res.text
    (built_ui / "admin.css").write_text("/* a rebuilt admin css */")
    assert client.get("/", headers={"If-None-Match": etag}).status_code == 200


def _framed(server):
    return TestClient(server.mcp.server.http_app()).get("/").headers


def test_the_built_page_forbids_framing_and_sniffing(built_ui):
    headers = _framed(_server())
    assert headers["content-security-policy"] == "frame-ancestors 'none'"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "same-origin"


def test_the_placeholder_carries_the_same_headers():
    headers = _framed(_server())
    assert headers["content-security-policy"] == "frame-ancestors 'none'"
    assert headers["x-content-type-options"] == "nosniff"


def test_listed_frame_ancestors_are_the_only_framers_and_a_304_says_so(built_ui):
    server = SeleniumMCP(
        {
            "grid": {"url": "http://grid.invalid:4444"},
            "auth": {"token": TOKEN},
            "security": {
                "frame_ancestors": ["https://cloud.example", "https://g.example"]
            },
        }
    )
    client = TestClient(server.mcp.server.http_app())
    res = client.get("/")
    assert (
        res.headers["content-security-policy"]
        == "frame-ancestors https://cloud.example https://g.example"
    )
    again = client.get("/", headers={"If-None-Match": res.headers["etag"]})
    assert again.status_code == 304
    assert "frame-ancestors" in again.headers["content-security-policy"]


def test_the_page_offers_oidc_only_with_an_admin_ui_client(built_ui, issuer):
    off = TestClient(_server().mcp.server.http_app()).get("/")
    assert 'data-oidc=""' in off.text
    server = SeleniumMCP(issuer.settings(TOKEN, admin_roles=("admin",)))
    on = TestClient(server.mcp.server.http_app()).get("/")
    raw = re.search(r'data-oidc="([^"]*)"', on.text)[1]
    assert json.loads(html.unescape(raw)) == {
        "issuer": issuer.issuer,
        "client_id": "selenium-flow-admin",
    }
    # The two public values and nothing else.
    assert issuer.jwks_uri not in on.text and AUDIENCE not in on.text


def test_sign_in_is_empty_without_a_client():
    assert admin.sign_in(OidcSettings()) == ""
