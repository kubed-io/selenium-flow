"""Choosing between Chrome and Firefox.

Both are plain W3C WebDriver, so the risk here is not the protocol — it is the
two places a browser choice can silently become a different browser: a bad value
falling back to the default, and a refresh after the Grid reaps a session
reopening on the default instead of the one that was asked for.
"""

import pytest
from selenium import webdriver
from selenium.webdriver.remote.webdriver import WebDriver as RemoteWebDriver

from kubed.selenium_flow.config import SessionSettings
from kubed.selenium_flow.core.browser import Grid, is_partial
from kubed.selenium_flow.core.defaults import BROWSERS, normalize_browser
from kubed.selenium_flow.core.session_caps import build
from kubed.selenium_flow.workspace import settings as settings_module
from kubed.selenium_flow.workspace.settings import resolve, sourced, version_from

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "chrome"),
        ("", "chrome"),
        ("   ", "chrome"),
        ("chrome", "chrome"),
        ("firefox", "firefox"),
        ("Firefox", "firefox"),
        ("  FIREFOX  ", "firefox"),
    ],
)
def test_a_browser_name_is_normalized(value, expected):
    assert normalize_browser(value) == expected


def test_an_unknown_browser_is_refused_rather_than_defaulted():
    """The one coercion in this codebase that raises instead of falling back.

    Handing back Chrome to a caller that asked for Safari would let the task
    keep running on a browser it did not choose, which is the whole thing the
    argument exists to control.
    """
    with pytest.raises(ValueError) as exc:
        normalize_browser("safari")
    assert "safari" in str(exc.value)
    # The message has to say what IS allowed, the way `interact` does.
    for name in BROWSERS:
        assert name in str(exc.value)


def test_the_options_are_the_right_driver_class():
    grid = Grid("http://grid.invalid:4444")
    assert isinstance(grid._options(build("chrome")), webdriver.ChromeOptions)
    assert isinstance(grid._options(build("firefox")), webdriver.FirefoxOptions)
    assert isinstance(grid._options(build(None)), webdriver.ChromeOptions)
    assert isinstance(grid._options(), webdriver.ChromeOptions)


@pytest.mark.parametrize("name", BROWSERS)
def test_both_browsers_carry_the_two_capabilities_that_matter(name):
    """These are W3C, not vendor extensions, and neither is optional.

    Without `unhandledPromptBehavior: ignore` the browser answers dialogs on the
    caller's behalf; without `se:downloadsEnabled` the Grid keeps no per-session
    download store and `show` has nothing to list.
    """
    caps = Grid("http://grid.invalid:4444")._options(build(name)).to_capabilities()
    assert caps["unhandledPromptBehavior"] == "ignore"
    assert caps["se:downloadsEnabled"] is True


@pytest.mark.parametrize("name", ["chrome", "firefox"])
def test_recording_asks_the_grid_for_video_only_when_asked(name):
    plain = Grid("http://grid.invalid")._options(build(name)).to_capabilities()
    assert "se:recordVideo" not in plain and "se:videoName" not in plain
    caps = (
        Grid("http://grid.invalid")
        ._options(build(name, record=True, video_name="bot"))
        .to_capabilities()
    )
    assert caps["se:recordVideo"] is True
    assert caps["se:videoName"] == "bot"


def test_firefox_is_told_to_save_downloads_without_asking():
    """Firefox's analogue of Chrome's automatic-downloads prompt.

    A PDF a site serves would hang without it: Firefox opens a PDF in its own
    viewer rather than saving, so the file never reaches the Grid's store.
    """
    caps = Grid("http://grid.invalid:4444")._options(build("firefox")).to_capabilities()
    prefs = caps["moz:firefoxOptions"]["prefs"]
    assert prefs["browser.download.folderList"] == 2
    assert "application/pdf" in prefs["browser.helperApps.neverAsk.saveToDisk"]


def test_chrome_is_never_offered_the_chance_to_save_a_password():
    """The worst-shaped failure this server has had.

    Submitting a password makes Chrome offer to remember it, and that offer is
    browser furniture rather than anything in the page: it takes the input focus
    and keeps it. Every later click and keystroke is then delivered to the
    bubble, while WebDriver still finds elements and still reports success — so
    a flow that logs in leaves a browser that looks fine and does nothing.
    Nobody is here to answer the offer, so it must never be made.
    """
    prefs = (
        Grid("http://grid.invalid:4444")
        ._options(build("chrome"))
        .to_capabilities()["goog:chromeOptions"]["prefs"]
    )
    assert prefs["credentials_enable_service"] is False
    assert prefs["profile.password_manager_enabled"] is False
    # Same popup, reached by a different route.
    assert prefs["profile.password_manager_leak_detection"] is False


def test_firefox_is_never_offered_the_chance_to_save_a_password():
    prefs = (
        Grid("http://grid.invalid:4444")
        ._options(build("firefox"))
        .to_capabilities()["moz:firefoxOptions"]["prefs"]
    )
    assert prefs["signon.rememberSignons"] is False


@pytest.mark.parametrize("name", ["chrome", "firefox"])
def test_what_is_sent_is_exactly_what_was_built(name):
    """Selenium's Options add keys of their own and rebuild a vendor block
    from their own fields; what an open sends is the built set and nothing
    else (spec 2026-10-26-session-capabilities, ruling 23)."""
    built = build(
        name,
        version="9",
        config={"kubed:pool": "d"},
        raw={"x:y": 1, "goog:chromeOptions": {"args": ["--a"]}},
    )
    caps = Grid("http://grid.invalid")._options(built).to_capabilities()
    assert caps == built.send
    # A copy each time: what a later reader does to it never reaches the set.
    caps["x:y"] = 2
    assert Grid("http://grid.invalid")._options(built).to_capabilities()["x:y"] == 1


def test_firefox_no_longer_accepts_every_certificate():  # ruling 23
    caps = Grid("http://grid.invalid")._options(build("firefox")).to_capabilities()
    assert caps["acceptInsecureCerts"] is False
    assert "moz:debuggerAddress" not in caps and "pageLoadStrategy" not in caps


def test_the_inert_options_are_valid():
    """What `reconnect` builds a driver with: never sent, but Selenium reads
    its browser name to pick the connection."""
    caps = Grid("http://grid.invalid")._options().to_capabilities()
    assert caps["browserName"] == "chrome"


@pytest.mark.parametrize("name", ["chrome", "firefox"])
def test_open_sends_the_built_set(name, monkeypatch):
    """`Grid.open` hands Selenium the built set as the session's capabilities."""
    sent = {}

    class Started(Exception):
        pass

    def start_session(self, capabilities):
        sent.update(capabilities)
        raise Started

    monkeypatch.setattr(RemoteWebDriver, "start_session", start_session)
    built = build(name, version="152")
    with pytest.raises(Started):
        Grid("http://grid.invalid:4444").open(built)
    assert sent == built.send


@pytest.mark.parametrize(
    "name,partial",
    [
        ("report.pdf.crdownload", True),  # chrome, in flight
        ("report.pdf.part", True),  # firefox, in flight
        (".com.google.Chrome.AbC123", True),  # chrome's hidden scratch copy
        ("report.pdf", False),
        ("notes.part.pdf", False),  # `.part` only counts as a suffix
    ],
)
def test_a_download_in_flight_is_not_offered_to_the_caller(name, partial):
    """Each browser has its own scratch name and both get renamed on completion.

    Listing one hands the caller a half-written file that is about to be called
    something else.
    """
    assert is_partial(name) is partial


class TestVersionAndCapabilities:
    """`version` is `browser`'s twin; raw `capabilities` has no client layer
    (spec 2026-10-26-session-capabilities, rulings 10, 13 and 19)."""

    def test_version_comes_from_the_client_and_latest_is_kept(self):
        assert settings_module.from_client({"version": "152"}, {})["version"] == "152"
        assert settings_module.from_client({}, {"sf-version": " 9 "})["version"] == "9"
        assert "version" not in settings_module.from_client({"version": "  "}, {})
        resolved = settings_module.resolve(
            {"version": "Latest"}, previous={"version": "152"}
        )
        assert resolved["version"] == "latest"

    def test_capabilities_have_no_client_layer_and_an_empty_object_clears(self):
        said = settings_module.from_client(
            {"capabilities": "{}"}, {"x-capabilities": "{}"}
        )
        assert "capabilities" not in said
        resolved = settings_module.resolve(
            {"capabilities": {}}, previous={"capabilities": {"a:b": 1}}
        )
        assert resolved["capabilities"] == {}
        kept = settings_module.resolve({}, previous={"capabilities": {"a:b": 1}})
        assert kept["capabilities"] == {"a:b": 1}

    def test_capabilities_as_a_json_string_are_read_and_anything_else_refused(self):
        resolved = settings_module.resolve({"capabilities": '{"a:b": 1}'})
        assert resolved["capabilities"] == {"a:b": 1}
        for bad in ("[1]", "nope", 5, ["a"]):
            with pytest.raises(ValueError, match="capabilities must be an object"):
                settings_module.resolve({"capabilities": bad})

    def test_the_config_version_is_the_floor(self):
        assert settings_module.from_settings(SessionSettings(version="152")) == {
            "version": "152"
        }
        # The config's capabilities are their own source, never the cascade's.
        floor = settings_module.from_settings(
            SessionSettings(capabilities={"kubed:pool": "d"})
        )
        assert floor == {}

    def test_a_resolved_object_is_a_copy(self):
        given = {"a:b": {"c": 1}}
        resolved = settings_module.resolve({"capabilities": given})
        resolved["capabilities"]["a:b"]["c"] = 2
        assert given == {"a:b": {"c": 1}}


class TestTheSettingsCascade:
    """`browser` rides the same cascade as the window size, deliberately.

    What comes out of `resolve` is what gets stored against the workspace, and the
    stored settings are what a refresh replays — so a browser kept beside the
    cascade rather than in it would be dropped on every refresh.
    """

    def test_the_config_default_is_read(self):
        assert settings_module.from_settings(SessionSettings(browser="firefox")) == {
            "browser": "firefox"
        }

    # `BROWSER` not being read, and an unusable `SESSION_BROWSER` refusing the
    # boot rather than being ignored, are the config load's concerns now — see
    # test_config_load.py.

    def test_a_client_default_comes_from_the_url_or_a_header(self):
        assert settings_module.from_client({"browser": "firefox"}, {}) == {
            "browser": "firefox"
        }
        assert settings_module.from_client({}, {"sf-browser": "firefox"}) == {
            "browser": "firefox"
        }

    def test_the_header_beats_the_query_parameter(self):
        resolved = settings_module.from_client(
            {"browser": "chrome"}, {"sf-browser": "firefox"}
        )
        assert resolved == {"browser": "firefox"}

    def test_an_unusable_client_default_is_ignored_rather_than_fatal(self):
        """Lenient, like every other client default (`_as_client_browser`): a
        typo in a client's URL or header must not stop a browser opening. Both
        the header and the query parameter are unusable here, so nothing in
        the result names a browser at all."""
        assert (
            settings_module.from_client(
                {"browser": "safari"}, {"sf-browser": "nonsense"}
            )
            == {}
        )

    def test_an_explicit_argument_beats_both(self):
        resolved = settings_module.resolve(
            {"browser": "chrome"}, defaults={"browser": "firefox"}
        )
        assert resolved["browser"] == "chrome"

    def test_an_explicit_bad_browser_is_fatal_even_though_a_default_is_not(self):
        """The asymmetry is the point: a default is a preference and dropping a
        bad one costs nothing, while an explicit argument is this caller naming
        a browser for this session."""
        with pytest.raises(ValueError):
            settings_module.resolve({"browser": "safari"}, defaults={})

    def test_nothing_anywhere_leaves_the_browser_unset(self):
        """Unset, not "chrome" — the cascade only reports what was actually set,
        and `open_session` is where the default is applied."""
        assert "browser" not in settings_module.resolve({}, defaults={})


class TestASessionInheritsItsOwnLastValues:
    """A caller that names nothing after its browser went means "carry on".

    That is a stronger signal than any default and a weaker one than an argument
    it just typed, which is where `previous` sits in the cascade.
    """

    def test_the_previous_browser_beats_the_server_default(self):
        resolved = settings_module.resolve(
            {}, defaults={"browser": "chrome"}, previous={"browser": "firefox"}
        )
        assert resolved["browser"] == "firefox"

    def test_an_explicit_argument_still_beats_the_previous_one(self):
        resolved = settings_module.resolve(
            {"browser": "chrome"}, defaults={}, previous={"browser": "firefox"}
        )
        assert resolved["browser"] == "chrome"

    def test_the_window_size_is_inherited_too(self):
        resolved = settings_module.resolve(
            {}, defaults={}, previous={"width": 1400, "height": 900}
        )
        assert resolved["width"] == 1400
        assert resolved["height"] == 900

    def test_nothing_previous_changes_nothing(self):
        assert settings_module.resolve({}, defaults={}, previous=None) == {}
        assert settings_module.resolve({}, defaults={}, previous={}) == {}

    def test_junk_in_a_stored_record_cannot_smuggle_in_a_setting(self):
        """The record is written by this server, but it round-trips through the
        store as JSON — so an unknown key is dropped rather than passed to
        open_session, where it would be a TypeError."""
        resolved = settings_module.resolve({}, defaults={}, previous={"nonsense": 1})
        assert resolved == {}


def test_ending_a_browser_the_grid_no_longer_has_is_success():
    """A 404 from the Grid means the session is gone, which is the state `quit`
    was asked to produce.

    It matters because the moment a caller is most likely to end an already-gone
    browser is a cleanup after a failure — exactly when a second error helps
    least. A Grid that cannot be reached still raises: it has not told us the
    browser is gone, so reporting success would be a guess.
    """
    from unittest.mock import Mock, patch

    gone = Mock(status_code=404)
    with patch(
        "kubed.selenium_flow.core.browser.requests.Session.delete", return_value=gone
    ):
        Grid("http://grid.invalid:4444").quit("already-gone")
    gone.raise_for_status.assert_not_called()


async def test_a_rejected_browser_does_not_cost_you_the_one_you_have(
    server, monkeypatch
):
    """`open_session` ends the browser you hold before opening the next, which
    is what makes switching a single call. The validation has to come first.

    It used to come second, so a typo in `browser=` quit a working browser and
    then failed — the caller lost its page, its cookies and the form it had
    filled in, for a misspelling. A rejected argument must cost nothing.
    """
    from .conftest import NAMED, calling_as

    open_session = (await server.mcp.get_tool("open_session")).fn
    ended = []
    calling_as(monkeypatch, NAMED)
    monkeypatch.setattr(server.workspaces, "end_browser", lambda *a: ended.append(a))

    with pytest.raises(ValueError, match="safari"):
        open_session(browser="safari")
    assert ended == [], "the browser was ended before the argument was checked"


def test_each_value_says_which_layer_it_came_from():
    s = sourced(
        {"width": 800},
        defaults={"browser": "chrome", "height": 900},
        client={"script_timeout": 5},
        previous={"page_load_timeout": 30},
    )
    assert s.set_by == {
        "browser": "config",
        "height": "config",
        "script_timeout": "client",
        "page_load_timeout": "caller",
        "width": "caller",
    }


def test_a_config_version_is_dropped_by_an_explicit_other_browser():  # ruling 2
    s = sourced({"browser": "firefox"}, defaults={"version": "152"})
    assert "version" not in s.settings and s.version_from is None


def test_a_client_version_is_dropped_by_a_client_browser_other_than_configs():
    s = sourced(
        {},
        defaults={"browser": "chrome"},
        client={"browser": "firefox", "version": "9"},
    )
    assert s.settings["version"] == "9"  # same layer: stands
    s = sourced(
        {},
        defaults={"browser": "chrome", "version": "152"},
        client={"browser": "firefox"},
    )
    assert "version" not in s.settings


@pytest.mark.parametrize(
    ("given", "defaults", "version", "version_from"),
    [
        pytest.param(
            {"browser": "chrome"},
            {"browser": "chrome", "version": "152"},
            "152",
            "config",
            id="the-same-browser-keeps-the-version",
        ),
        pytest.param(
            {"browser": "firefox", "version": "140"},
            {"version": "152"},
            "140",
            "call",
            id="a-version-in-the-same-call-stands",
        ),
    ],
)
def test_the_version_follows_the_browser(given, defaults, version, version_from):
    s = sourced(given, defaults=defaults)
    assert s.settings["version"] == version and s.version_from == version_from


def test_a_remembered_version_says_so():
    s = sourced({}, previous={"browser": "chrome", "version": "152"})
    assert s.version_from == "remembered"


def test_a_version_passed_alone_pins_the_browser_in_effect():  # ruling 12
    s = sourced({"version": "152"}, defaults={})
    assert s.settings["browser"] == "chrome" and s.set_by["browser"] == "caller"
    s = sourced({"version": "152"}, client={"browser": "firefox"})
    assert s.settings["browser"] == "firefox" and s.set_by["browser"] == "caller"


def test_latest_pins_nothing():
    s = sourced({"version": "latest"}, defaults={})
    assert "browser" not in s.settings


def test_a_pinned_version_does_not_follow_a_later_config_browser():  # Review Focus 5
    first = sourced({"version": "152"}, defaults={})
    kept = {k: v for k, v in first.settings.items() if first.set_by[k] == "caller"}
    s = sourced({}, defaults={"browser": "firefox"}, previous=kept)
    assert s.settings == {"browser": "chrome", "version": "152"}


def test_resolve_is_sourceds_settings():
    assert resolve({"width": 1}, defaults={"browser": "firefox"}) == {
        "browser": "firefox",
        "width": 1,
    }


def test_version_from_a_stored_source():
    assert [version_from({"version": s}) for s in ("config", "client", "caller")] == [
        "config",
        "client",
        "remembered",
    ]
    assert version_from({}) is None
