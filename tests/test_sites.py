"""The sites a workspace may visit: the verdict on a URL, and its refusal.

A block beats an allow, and with neither list every site is allowed (WS-100).
A URL is judged by its host and port as the browser reads them (WS-101), and
refused naming its site and never the URL (WS-102).
"""

import pytest

from kubed.selenium_flow.errors import status_for
from kubed.selenium_flow.faults import SiteRefused
from kubed.selenium_flow.flows.places import parse_site
from kubed.selenium_flow.flows.store import LocalFlowStore
from kubed.selenium_flow.workspace.config import CONFIG_FILE, Configs
from kubed.selenium_flow.workspace.sites import SitesRule

pytestmark = pytest.mark.unit

NAME = "desktop"
ADMIN = "https://admin.example.com"
CONFIG_URL = f"{ADMIN}/#/workspaces/{NAME}/config"

ALLOW = (
    "{} is not one of the sites this workspace may visit (sites.allow). "
    "An admin adds it in workspace.yaml"
)
BLOCK = (
    "{} is blocked in this workspace (sites.block). "
    "An admin removes the entry that matches it in workspace.yaml"
)
UNREADABLE = (
    "this URL's host or port cannot be read, so the sites this workspace may "
    "visit cannot allow it: check the URL"
)


def rule(allow=None, block=None, config_url=None) -> SitesRule:
    def sites(entries):
        return None if entries is None else tuple(parse_site(e) for e in entries)

    return SitesRule(sites(allow), sites(block), config_url)


@pytest.mark.parametrize(
    "lists, url, kept_by, site",
    [
        # The browser's reading, not urllib's (WS-101).
        (
            {"block": ["example.org"]},
            "https://example.org\\@example.com/",
            "block",
            "example.org",
        ),
        (
            {"block": ["example.org"]},
            "https://example.com@example.org/",
            "block",
            "example.org",
        ),
        # A block beats an allow (WS-100).
        (
            {"allow": ["*.example.com"], "block": ["bad.example.com"]},
            "https://a.b.example.com/",
            None,
            None,
        ),
        (
            {"allow": ["*.example.com"], "block": ["bad.example.com"]},
            "https://bad.example.com/",
            "block",
            "bad.example.com",
        ),
        (
            {"allow": ["*.example.com"], "block": ["bad.example.com"]},
            "https://example.com/",
            "allow",
            "example.com",
        ),
        # Ports: an entry with one matches only it, one without any.
        ({"allow": ["example.com:8443"]}, "https://example.com:8443/", None, None),
        (
            {"allow": ["example.com:8443"]},
            "https://example.com/",
            "allow",
            "example.com",
        ),
        ({"allow": ["example.com"]}, "https://example.com:8443/", None, None),
        # An address matches only the entry naming it; nothing is resolved.
        ({"allow": ["127.0.0.1"]}, "http://2130706433/", None, None),
        ({"allow": ["127.0.0.1"]}, "http://127.1/", None, None),
        ({"allow": ["localhost"]}, "http://127.0.0.1/", "allow", "127.0.0.1"),
        ({"allow": ["*.example.com"]}, "http://[::1]/", "allow", "[::1]"),
        # An IDN host as UTS 46 maps it, named in its xn-- form.
        ({"block": ["faß.de"]}, "https://xn--fa-hia.de/", "block", "xn--fa-hia.de"),
        ({"block": ["faß.de"]}, "https://fass.de/", None, None),
        # A port that is not the scheme's default is named.
        ({"allow": ["example.com"]}, "http://example.com:8080/", None, None),
        (
            {"allow": ["www.example.com"]},
            "http://example.com:8080/",
            "allow",
            "example.com:8080",
        ),
        ({"allow": ["example.com"]}, "http://[::1]:8080/", "allow", "[::1]:8080"),
        # An IPv4-mapped IPv6 address is the IPv4 address it reaches (WS-101).
        (
            {"block": ["192.0.2.1"]},
            "http://[::ffff:192.0.2.1]/",
            "block",
            "192.0.2.1",
        ),
        (
            {"block": ["[::ffff:192.0.2.1]"]},
            "http://192.0.2.1/",
            "block",
            "192.0.2.1",
        ),
        # A URL with no host reaches no site; a blob: is judged by its inside.
        ({"allow": ["example.com"]}, "about:blank", None, None),
        ({"allow": ["example.com"]}, "about:srcdoc", None, None),
        ({"allow": ["example.com"]}, "data:text/html,x", None, None),
        (
            {"allow": ["example.com"]},
            "blob:https://other.example/1",
            "allow",
            "other.example",
        ),
    ],
)
def test_the_verdict(lists, url, kept_by, site):
    refused = rule(**lists).refusal(url)
    if kept_by is None:
        assert refused is None
        return
    assert isinstance(refused, SiteRefused)
    assert (refused.kept_by, refused.site) == (kept_by, site)
    assert str(refused) == (BLOCK if kept_by == "block" else ALLOW).format(site)
    assert status_for(refused) == 409


def test_with_neither_list_nothing_is_read():
    assert SitesRule.EVERYWHERE.refusal("https://exa mple.com/") is None


@pytest.mark.parametrize(
    "lists", [{"allow": ["example.com"]}, {"block": ["example.org"]}]
)
@pytest.mark.parametrize("url", ["https://exa mple.com/", "https://example.com:99999/"])
def test_with_a_list_an_unreadable_host_or_port_is_a_400(lists, url):
    with pytest.raises(ValueError) as refused:
        rule(**lists, config_url=CONFIG_URL).refusal(url)
    assert str(refused.value) == UNREADABLE
    assert status_for(refused.value) == 400


@pytest.mark.parametrize(
    "lists, url",
    [
        ({"block": ["example.org"]}, "https://a..example.org/"),
        ({"block": ["example.org"]}, "https://example.org../"),
        ({"block": ["*.example.org"]}, "https://a..example.org/"),
        ({"block": ["*.example.org"]}, "https://example.org../"),
        # The fullwidth dot leaves an empty label, which is no subdomain.
        (
            {"allow": ["*.example.com"]},
            "https://\N{FULLWIDTH FULL STOP}example.com/",
        ),
    ],
)
def test_with_a_list_a_host_with_an_empty_label_is_a_400(lists, url):
    with pytest.raises(ValueError) as refused:
        rule(**lists).refusal(url)
    assert str(refused.value) == UNREADABLE
    assert status_for(refused.value) == 400


def test_a_409_ends_with_where_an_admin_fixes_it_and_never_quotes_the_url():
    url = "https://u:pw@other.example/secret/path?token=t"
    allowed_only = rule(allow=["example.com"], config_url=CONFIG_URL).refusal(url)
    assert str(allowed_only) == ALLOW.format("other.example") + f": {CONFIG_URL}"
    blocked = rule(block=["other.example"], config_url=CONFIG_URL).refusal(url)
    assert str(blocked) == BLOCK.format("other.example") + f": {CONFIG_URL}"


# ---- the rule a workspace's config gives -------------------------------------


@pytest.fixture
def configs(tmp_path):
    return Configs(LocalFlowStore(tmp_path), ADMIN)


def write(tmp_path, text):
    folder = tmp_path / NAME
    folder.mkdir(exist_ok=True)
    (folder / CONFIG_FILE).write_text(text, encoding="utf-8")


def test_the_config_gives_its_lists_and_where_to_fix_them(configs, tmp_path):
    write(tmp_path, "sites:\n  allow: [example.com]\n  block: [bad.example.com]\n")
    assert configs.sites(NAME) == rule(
        allow=["example.com"], block=["bad.example.com"], config_url=CONFIG_URL
    )


def test_a_rewritten_file_gives_its_new_rule_at_the_next_read(configs, tmp_path):
    write(tmp_path, "sites:\n  allow: [example.com]\n")
    assert configs.sites(NAME).refusal("https://other.example/") is not None
    write(tmp_path, "sites:\n  allow: [example.com, other.example]\n")
    assert configs.sites(NAME).refusal("https://other.example/") is None


def test_no_file_or_no_lists_allows_every_site(configs, tmp_path):
    assert configs.sites(NAME).refusal("https://other.example/") is None
    write(tmp_path, "flows:\n  global: [shop]\n")
    assert configs.sites(NAME).refusal("https://other.example/") is None


def test_a_refused_file_allows_nothing(configs, tmp_path):
    write(tmp_path, "sites:\n  allow: []\n")
    refused = configs.sites(NAME).refusal("https://example.com/")
    assert str(refused) == ALLOW.format("example.com") + f": {CONFIG_URL}"


@pytest.mark.parametrize(
    "lists, site, reached",
    [
        ({}, "example.com", True),
        ({"allow": ["example.com"]}, "example.com", True),
        ({"allow": ["example.com"]}, "other.example", False),
        ({"allow": ["*.example.com"]}, "app.example.com", True),
        ({"allow": ["*.example.com"]}, "a.b.example.com", True),
        ({"allow": ["*.example.com"]}, "example.com", False),
        ({"allow": ["*.example.com"]}, "notexample.com", False),
        ({"allow": ["app.example.com"]}, "*.example.com", True),
        ({"allow": ["example.com"]}, "*.example.com", False),
        ({"allow": ["*.example.com"]}, "*.example.com", True),
        ({"allow": ["*.a.example.com"]}, "*.example.com", True),
        ({"allow": ["*.example.com"]}, "*.a.example.com", True),
        ({"allow": ["*.example.org"]}, "*.example.com", False),
        ({"allow": ["example.com:8443"]}, "example.com", True),
        ({"allow": ["example.com"]}, "example.com:8443", True),
        ({"allow": ["example.com:8443"]}, "example.com:443", False),
        ({"allow": ["faß.de"]}, "xn--fa-hia.de", True),
        ({"block": ["example.org"]}, "example.com", True),
        ({"block": ["example.com"]}, "example.com", False),
        ({"block": ["example.com"]}, "example.com:8443", False),
        ({"block": ["example.com"]}, "*.example.com", True),
        ({"block": ["example.com:443"]}, "example.com", True),
        ({"block": ["example.com:443"]}, "example.com:443", False),
        ({"block": ["*.example.com"]}, "app.example.com", False),
        ({"block": ["*.example.com"]}, "example.com", True),
        ({"block": ["*.example.com"]}, "*.example.com", False),
        ({"block": ["*.example.com"]}, "*.a.example.com", False),
        ({"block": ["*.a.example.com"]}, "*.example.com", True),
        ({"block": ["app.example.com"]}, "*.example.com", True),
        ({"block": ["example.com:80", "example.com:443"]}, "example.com", True),
        ({"allow": ["example.com"], "block": ["example.com"]}, "example.com", False),
        (
            {"allow": ["*.example.com"], "block": ["bad.example.com"]},
            "bad.example.com",
            False,
        ),
        # An allow overlap that a block removes in part still reads as reachable.
        (
            {"allow": ["app.example.com"], "block": ["app.example.com"]},
            "*.example.com",
            True,
        ),
    ],
)
def test_which_of_a_flows_sites_can_be_visited(lists, site, reached):
    assert rule(**lists).reaches(parse_site(site)) is reached
