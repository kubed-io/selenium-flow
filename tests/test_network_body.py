"""`network_body`: one response body, fetched from the browser that made the
request and only from it."""

import base64

import pytest

from kubed.selenium_flow import errors
from kubed.selenium_flow.capture import MASK
from kubed.selenium_flow.capture.store import Capture
from kubed.selenium_flow.core.actions import BODY_CAP, Actions, cut_body, cut_names
from kubed.selenium_flow.faults import NotFound
from kubed.selenium_flow.redaction import Forms

from .capture_events import done, nav_started, req
from .fakes import FakeChannel, FakeGrid
from .site_data_fakes import channels_for

pytestmark = pytest.mark.unit


class Fed:
    def __init__(self, capture, channel):
        self.capture, self.channel = capture, channel


@pytest.fixture
def fed():
    capture, channel = Capture(), FakeChannel()
    capture.attached("ws", "s1", "chrome", "top-1", again=False)
    for method, params in (
        nav_started("https://a.test/"),
        req("r1", "https://a.test/api", initiator="fetch"),
        done("r1", 500, mime="application/json"),
    ):
        capture.ingest("ws", "s1", method, params)
    return Fed(capture, channel)


@pytest.fixture
def actions(fed):
    actions = Actions(FakeGrid())
    actions.capture = fed.capture
    actions.channels = channels_for(fed.channel)
    return actions


def body_of(value, kind="string"):
    return {"bytes": {"type": kind, "value": value}}


def test_text_comes_back_whole_under_the_cap(actions, fed):
    fed.channel.bodies["r1"] = body_of('{"error":"insert failed"}')
    assert actions.network_body("s1", "1.1") == {
        "id": "1.1",
        "uri": "workspace://network/1.1",
        "mime": "application/json",
        "size": 25,
        "binary": False,
        "text": '{"error":"insert failed"}',
        "truncated": False,
    }
    assert fed.channel.params("network.getData") == {
        "dataType": "response",
        "request": "r1",
    }


def test_text_over_100_kb_comes_back_whole_for_the_scrub_to_cut(actions, fed):
    """The action never cuts: `Workspaces` scrubs the whole body, then cuts it
    (`cut_body`), so no cut ends partway into a value."""
    fed.channel.bodies["r1"] = body_of("é" * 60_000)  # 120 000 bytes
    got = actions.network_body("s1", "1.1")
    assert got["truncated"] is False and got["text"] == "é" * 60_000
    assert got["size"] == 120_000


def test_cut_body_cuts_on_a_character_and_marks_it():
    got = cut_body({"text": "é" * 60_000, "truncated": False, "size": 120_000})
    assert got["text"] == "é" * 50_000 and got["truncated"] is True
    assert len(got["text"].encode()) <= BODY_CAP and got["size"] == 120_000


def test_cut_body_leaves_a_short_or_binary_body_alone():
    assert cut_body({"text": "ok", "truncated": False}) == {
        "text": "ok",
        "truncated": False,
    }
    assert cut_body({"text": None, "truncated": False}) == {
        "text": None,
        "truncated": False,
    }
    assert cut_body("not a dict") == "not a dict"
    assert cut_body({}) == {}


def test_cut_names_cuts_a_long_name_and_marks_it():
    got = cut_names(
        {"elements": [{"name": "n" * 81}, {"name": "n" * 80}, {"role": "x"}, 7]}
    )
    assert got["elements"] == [
        {"name": "n" * 80 + "…"},
        {"name": "n" * 80},
        {"role": "x"},
        7,
    ]
    assert cut_names({"elements": None}) == {"elements": None}
    assert cut_names(None) is None


def test_binary_returns_its_type_and_size_only(actions, fed):
    fed.channel.bodies["r1"] = body_of(
        base64.b64encode(b"\x89PNG" * 10).decode(), "base64"
    )
    got = actions.network_body("s1", "1.1")
    assert got["binary"] is True and got["text"] is None and got["size"] == 40


def test_an_unknown_id_is_400(actions, fed):
    with pytest.raises(ValueError, match="workspace://network lists them"):
        actions.network_body("s1", "9.9")
    assert errors.status_for(ValueError()) == 400
    assert fed.channel.log == []


@pytest.mark.parametrize("bad", ["", "x" * 65, 7, None])
def test_an_id_that_is_not_a_short_string_is_400(actions, fed, bad):
    with pytest.raises(ValueError, match=r"workspace://network"):
        actions.network_body("s1", bad)
    assert fed.channel.log == []


def test_without_capture_there_is_nothing_to_find(fed):
    actions = Actions(FakeGrid())
    actions.channels = channels_for(fed.channel)
    with pytest.raises(ValueError, match="workspace://network lists them"):
        actions.network_body("s1", "1.1")


def test_a_body_from_an_ended_browser_is_404(actions, fed):
    fed.capture.attached(
        "ws", "s2", "chrome", "top-1", again=False
    )  # the reopened browser
    with pytest.raises(NotFound, match=r"request 1\.1 has ended") as raised:
        actions.network_body("s2", "1.1")
    assert errors.status_for(raised.value) == 404
    assert "s1" not in str(raised.value)
    assert fed.channel.log == []  # nothing asked of any browser


def test_a_body_the_browser_dropped_is_404(actions, fed):
    with pytest.raises(NotFound, match="no longer holds"):
        actions.network_body("s1", "1.1")  # FakeChannel: no such network data


@pytest.mark.parametrize(
    ("code", "says"),
    [
        ("unavailable network data", "did not keep this body"),
        ("no such network collector", "no longer collectable"),
    ],
)
def test_the_other_known_browser_answers_are_404_in_our_words(actions, fed, code, says):
    fed.channel.bodies["r1"] = code
    with pytest.raises(NotFound, match=says) as raised:
        actions.network_body("s1", "1.1")
    assert errors.status_for(raised.value) == 404
    assert "/tmp/x" not in str(raised.value)


def test_an_unrecognised_browser_error_never_carries_its_text(actions, fed):
    fed.channel.bodies["r1"] = "unknown error"
    with pytest.raises(RuntimeError) as raised:
        actions.network_body("s1", "1.1")
    assert "/tmp/x" not in str(raised.value) and raised.value.__cause__ is None


# ---- masked like every other capture surface (final review I2) -----------------


def test_a_bound_secret_echoed_in_a_body_comes_back_masked(actions, fed):
    fed.capture.secret("ws", ["hunter2", "hunter%32"])
    sent = '{"echo":"hunter2","form":"pw=hunter%32"}'
    fed.channel.bodies["r1"] = body_of(sent)
    got = actions.network_body("s1", "1.1")
    assert got["text"] == f'{{"echo":"{MASK}","form":"pw={MASK}"}}'
    assert got["size"] == len(sent) and got["truncated"] is False


def test_a_secret_past_the_body_cap_is_masked_whole(actions, fed):
    """The whole body is masked, its end too: the cut comes after."""
    fed.capture.secret("ws", ["hunter2"])
    sent = "x" * (BODY_CAP - 3) + "hunter2" + "y" * 10 + "hunter2"
    fed.channel.bodies["r1"] = body_of(sent)
    got = actions.network_body("s1", "1.1")
    assert got["text"] == "x" * (BODY_CAP - 3) + MASK + "y" * 10 + MASK
    assert got["size"] == len(sent)


def test_a_value_masked_into_a_longer_marker_is_not_cut_off(actions, fed):
    """A marker is longer than its value: the masked text is not cut back to
    the body's own length."""
    fed.capture.secret("ws", Forms.of("pw12", ("a", "pw")))
    fed.channel.bodies["r1"] = body_of("a pw12")
    assert actions.network_body("s1", "1.1")["text"] == "a [secret:a/pw]"


# ---- answered from the row when asking would cost the connection (I4) ----------


def kept(fed, rid, mime, size, n):
    """One more kept request on the page, ``1.<n>``."""
    for method, params in (
        req(rid, f"https://a.test/{rid}", initiator="fetch"),
        done(rid, 200, mime=mime, body_size=size),
    ):
        fed.capture.ingest("ws", "s1", method, params)
    return f"1.{n}"


@pytest.mark.parametrize(
    "mime", ["image/png", "application/octet-stream", "font/woff2", "video/mp4"]
)
def test_a_binary_body_is_answered_from_the_row_without_asking(actions, fed, mime):
    id = kept(fed, "r2", mime, 8300, 2)
    assert actions.network_body("s1", id) == {
        "id": id,
        "uri": f"workspace://network/{id}",
        "mime": mime,
        "size": 8300,
        "binary": True,
        "text": None,
        "truncated": False,
    }
    assert fed.channel.log == []


def test_a_text_body_over_8_mb_is_refused_before_asking(actions, fed):
    id = kept(fed, "r2", "application/json", 9_000_000, 2)
    with pytest.raises(ValueError, match="too large to fetch") as raised:
        actions.network_body("s1", id)
    assert errors.status_for(raised.value) == 400
    assert fed.channel.log == []


@pytest.mark.parametrize(
    "mime",
    [
        "text/html; charset=utf-8",
        "application/json",
        "application/problem+json",
        "application/xml",
        "image/svg+xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "application/ecmascript",
        "application/x-ecmascript",
        "application/x-www-form-urlencoded",
        "",
    ],
)
def test_text_and_unknown_types_are_asked_of_the_browser(actions, fed, mime):
    id = kept(fed, "r2", mime, 8_000_000, 2)
    fed.channel.bodies["r2"] = body_of("ok")
    assert actions.network_body("s1", id)["text"] == "ok"


# ---- escaped echoes (PR review I2) ---------------------------------------------

# Quote, ampersand, slash, angle bracket, apostrophe and a non-ASCII letter:
# every escape a JSON or HTML echo of it can take.
TRICKY = "p\"w&/<'é"


def escaped_echoes(value):
    import html
    import json

    plain = json.dumps(value)[1:-1]
    unicode = json.dumps(value, ensure_ascii=False)[1:-1]
    return [
        plain,  # \" and é
        unicode,  # \" and é
        plain.replace("/", "\\/"),  # PHP's json_encode escapes the slash
        unicode.replace("/", "\\/"),
        html.escape(value),  # &quot; &amp; &lt; &#x27;
        html.escape(value, quote=False),
        html.escape(value).replace("&#x27;", "&#39;"),
    ]


@pytest.fixture
def tricky_bound(fed):
    from kubed.selenium_flow import binding

    fed.capture.secret("ws", binding.forms_of({"text": TRICKY}, {"text": ("s", "k")}))
    return escaped_echoes(TRICKY)


def test_a_secret_echoed_json_or_html_escaped_in_a_body_is_masked(
    actions, fed, tricky_bound
):
    fed.channel.bodies["r1"] = body_of("|".join(tricky_bound))
    got = actions.network_body("s1", "1.1")
    assert got["text"] == "|".join(["[secret:s/k]"] * len(tricky_bound))


async def test_a_secret_echoed_escaped_in_the_console_and_its_tail_is_masked(
    fed, tricky_bound
):
    from .capture_events import log

    tail = fed.capture.tail("ws", "console")
    for echo in tricky_bound:
        fed.capture.ingest("ws", "s1", *log(f"saw {echo}"))
    rows = [await tail.next() for _ in tricky_bound]
    tail.close()
    assert [row["text"] for row in rows] == ["saw [secret:s/k]"] * len(tricky_bound)
    kept = [entry["text"] for entry in fed.capture.console("ws")["entries"]]
    assert kept == ["saw [secret:s/k]"] * len(tricky_bound)


# ---- fetched on a connection of its own (PR review I3) -------------------------


def test_a_body_is_fetched_on_a_private_connection(actions, fed):
    """A compressed body decodes past what its row says, and one frame past
    the connection's limit closes it: never the one capture holds."""
    fed.channel.bodies["r1"] = body_of("ok")
    actions.network_body("s1", "1.1")
    assert actions.channels.opened == [True]


def test_a_body_too_large_for_its_frame_is_400_and_capture_keeps_its_connection(
    browser_in_thread, fed, monkeypatch
):
    from kubed.selenium_flow.bidi import Channels
    from kubed.selenium_flow.bidi import connection as connection_module

    from . import bidi_fakes

    url, portal, loop = browser_in_thread
    held = portal.call(bidi_fakes._opened, url)
    monkeypatch.setattr(
        connection_module, "MAX_MESSAGE", 4096
    )  # what the next socket takes
    bidi_fakes._running.bodies["r1"] = body_of("x" * 10_000)
    actions = Actions(FakeGrid())
    actions.capture = fed.capture
    actions.channels = Channels(lambda _s: url, held=lambda _s: held, loop=lambda: loop)
    with pytest.raises(ValueError) as raised:
        actions.network_body("s1", "1.1")
    assert errors.status_for(raised.value) == 400
    # Firefox fans every event to every socket, so the frame may not have been
    # the body's: the refusal says what is known and no more.
    assert (
        "the browser sent a message too large to read while fetching this body"
        in str(raised.value)
    )
    assert "workspace://network/1.1" in str(raised.value)
    assert held.is_open
    # The body's own connection subscribes to nothing.
    assert "session.subscribe" not in bidi_fakes.browser_methods()
    portal.call(held.close)


# ---- a credential header echoed by the page (spotless 2) -------------------------


def echoing(fed, rid, n, headers):
    """Request ``1.<n>``, sent with ``headers``, whose page echoes them."""
    for method, params in (
        req(rid, f"https://a.test/anything/{rid}", initiator="fetch", headers=headers),
        done(rid, 200, mime="application/json"),
    ):
        fed.capture.ingest("ws", "s1", method, params)
    return f"1.{n}"


def test_an_echoed_bearer_comes_back_masked_in_the_body(actions, fed):
    rid = echoing(fed, "r2", 2, [("Authorization", "Bearer abcdefgh12345")])
    fed.channel.bodies["r2"] = body_of(
        '{"headers": {"Authorization": "Bearer abcdefgh12345"}}'
    )
    got = actions.network_body("s1", rid)
    assert got["text"] == f'{{"headers": {{"Authorization": "{MASK}"}}}}'


def test_an_echoed_cookie_comes_back_masked_in_the_body_the_console_and_the_tail(
    actions, fed
):
    from .capture_events import log

    rid = echoing(
        fed, "r2", 2, [("Cookie", "sid=COOKIE-VALUE-0123; pref=preference-9-abcdef")]
    )
    fed.channel.bodies["r2"] = body_of(
        '{"cookies": {"sid": "COOKIE-VALUE-0123", "pref": "preference-9-abcdef"}}'
    )
    got = actions.network_body("s1", rid)
    assert "COOKIE-VALUE" not in got["text"] and "preference-9" not in got["text"]
    tail = fed.capture.tail("ws", "console")
    fed.capture.ingest("ws", "s1", *log("cookie is preference-9-abcdef"))
    assert tail._queue.get_nowait()["text"] == f"cookie is {MASK}"
    tail.close()
    assert fed.capture.console("ws")["entries"][-1]["text"] == f"cookie is {MASK}"


def test_a_short_credential_does_not_mask_the_body(actions, fed):
    rid = echoing(fed, "r2", 2, [("Cookie", "n=1")])
    fed.channel.bodies["r2"] = body_of('{"count": 1, "n": "1"}')
    assert actions.network_body("s1", rid)["text"] == '{"count": 1, "n": "1"}'
