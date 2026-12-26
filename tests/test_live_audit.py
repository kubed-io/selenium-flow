import logging

import pytest
from kubed.mcp.auth import Principal

from kubed.selenium_flow.live.audit import (
    clean,
    duration,
    failed,
    left,
    opened,
    refused,
    session_label,
    shown,
    switched,
    viewer_of,
)
from kubed.selenium_flow.principal import TOKEN, ours

pytestmark = pytest.mark.unit


def test_the_session_is_named_by_its_start_time():
    assert session_label(1_793_109_731.0) == "session started 2026-10-27T14:02:11Z"
    assert session_label(1_793_109_731.9) == "session started 2026-10-27T14:02:11Z"
    assert session_label(0) == "an unknown session"


@pytest.mark.parametrize(
    "seconds, said", [(45, "45s"), (724, "12m04s"), (3720, "1h02m")]
)
def test_durations(seconds, said):
    assert duration(seconds) == said


def test_who_the_viewer_is():
    """Compared as `oidc:<name>`, shown as the plain name."""
    assert viewer_of(None) == "open" and viewer_of(TOKEN) == "admin"
    drk = viewer_of(Principal("oidc", subject="s1", username="drk"))
    assert drk == "oidc:drk" and shown(drk) == "drk"
    assert shown(viewer_of(Principal("oidc", subject="s1"))) == "s1"
    assert shown("admin") == "admin" and shown("open") == "open"
    assert (
        shown(viewer_of(Principal("oidc", "s1", "dr\nk" + "x" * 80)))
        == ("dr?k" + "x" * 80)[:59]
    )


@pytest.mark.parametrize("name", ["admin", "open", "oidc"])
def test_no_oidc_username_reads_as_the_admin_or_an_open_server(name):
    person = Principal("oidc", subject="s1", username=name)
    assert viewer_of(person) not in (viewer_of(TOKEN), viewer_of(None), "oidc")


def test_clean_turns_control_characters_into_question_marks():
    assert clean("a\x00b\x1b[31mc\x7f") == "a?b?[31mc?"


def test_the_three_lines(caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        opened("oidc:drk", "w1", "session started 2026-10-27T14:02:11Z", "watch")
        left(
            "oidc:drk",
            "w1",
            "session started 2026-10-27T14:02:11Z",
            724,
            "watch",
            "nobody was watching",
        )
    assert caplog.messages == [
        "live: drk opened the live view of w1 (session started 2026-10-27T14:02:11Z) in watch",
        "live: drk left the live view of w1 (session started 2026-10-27T14:02:11Z) after 12m04s in watch: nobody was watching",
    ]


def test_failed_names_the_type_and_nothing_else(caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        failed("w1", ConnectionError("http://grid/?sig=abc"))
    assert caplog.messages == ["live: the live view of w1 failed: ConnectionError"]


def test_a_switch_and_a_refusal(caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.live"):
        switched("oidc:drk", "w1", "an unknown session", "control")
        refused(None, "w1", "the browser ended")
        refused("oidc:drk", "w1", "the link expired")
    assert caplog.messages == [
        "live: drk switched to control in w1 (an unknown session)",
        "live: refused someone the live view of w1: the browser ended",
        "live: refused drk the live view of w1: the link expired",
    ]
    assert [r.levelno for r in caplog.records] == [
        logging.INFO,
        logging.WARNING,
        logging.WARNING,
    ]


def test_a_sub_of_default_is_not_a_person_named_default():
    assert viewer_of(ours(Principal("oidc", "default"))) != viewer_of(
        Principal("oidc", "s1", "default")
    )
