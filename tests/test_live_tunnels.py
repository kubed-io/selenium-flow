import time

import pytest

from kubed.selenium_flow.live.control import NOTICE_HELD, Controls
from kubed.selenium_flow.live.tunnel import BROWSER_ENDED, NOBODY
from kubed.selenium_flow.live.tunnels import Tunnels
from kubed.selenium_flow.monitor.events import SessionEnded

from .fakes import Clock, held

pytestmark = pytest.mark.unit

T = 1_793_109_731.0  # 14:02 UTC


def at_once(_grid_id):
    """`locks.behind` with no call running: the mark has passed."""
    return lambda: True


def registry(clock=lambda: T):
    return Tunnels(Controls(behind=at_once, clock=clock))


ADDRESS = "workspace://current/control"


def hint(tunnels, workspace):
    """The sentence an agent's result would carry while a person asks or
    holds, or None."""
    notice = tunnels.controls.notice(workspace, ADDRESS)
    return None if notice is None else notice["hint"]


def held_sentence(who, at):
    return NOTICE_HELD.format(who=who, at=at, address=ADDRESS)


def back_at(tunnels, workspace):
    """When the unsaid hand-back was, taken, as HH:MM UTC; None for none."""
    back = tunnels.controls.unsaid(workspace)
    return None if back is None else time.strftime("%H:%M", time.gmtime(back.until))


def watch(tunnel):
    tunnel.mode = "watch"
    tunnel.on_mode()


def test_a_workspace_is_controlled_while_any_viewer_is_in_control():
    tunnels = registry()
    held(tunnels, "w1", "drk", "control")
    held(tunnels, "w1", "admin", "control")
    said = held_sentence("drk and a person", "14:02")
    assert hint(tunnels, "w1") == said
    assert hint(tunnels, "w1") == said
    assert hint(tunnels, "w2") is None
    assert tunnels.controls.controlling(
        "w1", "drk"
    ) and not tunnels.controls.controlling("w1", "kim")
    assert tunnels.controls.refusal("g1", "navigate") is not None


def test_admin_and_open_read_as_a_person_once():
    tunnels = registry()
    held(tunnels, "w1", "admin", "control")
    held(tunnels, "w1", "open", "control")
    assert hint(tunnels, "w1") == held_sentence("a person", "14:02")


def test_handed_back_is_said_once_after_the_last_controller_goes():
    clock = Clock(T)
    tunnels = registry(clock)
    back = held(tunnels, "w1", "drk", "control")
    gone = held(tunnels, "w1", "kim", "control")
    clock.now = T + 120
    watch(back)
    assert hint(tunnels, "w1").startswith("kim has control")
    assert not tunnels.controls.controlling("w1", "drk")
    clock.now = T + 180
    tunnels.discard("g1", gone)
    assert not tunnels.controls.controlling("w1", "kim")
    assert hint(tunnels, "w1") is None
    assert back_at(tunnels, "w1") == "14:05"
    assert back_at(tunnels, "w1") is None


def test_a_dropped_controller_is_a_release():
    tunnels = registry()
    a = held(tunnels, "w1", "drk", "control")
    a.end(NOBODY)
    tunnels.discard("g1", a)
    assert tunnels.open("g1") == 0
    assert back_at(tunnels, "w1") == "14:02"
    assert tunnels.controls.refusal("g1", "navigate") is None


def test_a_tunnel_ending_hands_back_before_it_is_discarded():
    tunnels = registry()
    a = held(tunnels, "w1", "drk", "control")
    a.on_end()
    assert back_at(tunnels, "w1") == "14:02"


def test_a_new_take_forgets_an_unsaid_hand_back():
    clock = Clock(T)
    tunnels = registry(clock)
    a = held(tunnels, "w1", "drk", "control")
    tunnels.discard("g1", a)
    clock.now = T + 600
    held(tunnels, "w1", "kim", "control")
    assert hint(tunnels, "w1") == held_sentence("kim", "14:12")
    assert back_at(tunnels, "w1") is None


def test_a_watcher_is_no_controller():
    tunnels = registry()
    a = held(tunnels, "w1", "drk", "watch")
    assert hint(tunnels, "w1") is None
    assert not tunnels.controls.controlling("w1", "drk")
    tunnels.discard("g1", a)
    assert hint(tunnels, "w1") is None and back_at(tunnels, "w1") is None


def test_a_fresh_registry_knows_no_controller():
    tunnels = registry()
    assert hint(tunnels, "w1") is None and not tunnels.controls.controlling("w1", "drk")
    assert tunnels.open("g1") == 0


def test_ended_and_stop_reach_the_right_tunnels():
    tunnels = registry()
    a = held(tunnels, "w1", "drk", "control", "g1")
    b = held(tunnels, "w2", "kim", "watch", "g2")
    assert tunnels.open("g1") == 1
    tunnels.ended(SessionEnded("w1", "g1", "ended", 0.0))
    assert a._ending == BROWSER_ENDED and b._ending is None
    assert tunnels.controls.refusal("g1", "navigate") is None  # released, ended
    assert tunnels.controls.unsaid("w1").ended
    tunnels.stop()
    assert b._ending.code == 1001
