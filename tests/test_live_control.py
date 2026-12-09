"""Control is requested while the agent's call runs and granted once it ends
(spec 2026-10-27-live-control, rulings 1, 13, 14, 23-25)."""

import asyncio

import pytest

from kubed.selenium_flow.faults import BidiUnavailable, Controlled
from kubed.selenium_flow.live.control import Controls, Gate, Waited, said

from .fakes import Clock

pytestmark = pytest.mark.unit

T = 1_793_113_931.0  # 15:12 UTC
HELD = "{who} has control of this browser since {at} UTC."
REQUESTED = "{who} asked for control of this browser at {at} UTC."
ADDRESS = "workspace://current/control"


class Behind:
    """`locks.behind`, whose answer the test flips; ``marked`` is every mark."""

    def __init__(self):
        self.value = True
        self.marked = []

    def __call__(self, grid_id):
        self.marked.append(grid_id)
        return lambda: self.value


class FakeTunnel:
    def __init__(self, who="oidc:drk", workspace="w1", grid_id="g1"):
        self.who = who
        self.workspace = workspace
        self.grid_id = grid_id
        self.granted = False

    async def grant(self):
        self.granted = True


@pytest.fixture
def passed():
    return Behind()


@pytest.fixture
def clock():
    return Clock(T)


@pytest.fixture
async def controls(passed, clock):
    made = Controls(behind=passed, clock=clock, poll=0.01)
    yield made
    made.stop()


@pytest.fixture
def t1():
    return FakeTunnel("oidc:drk")


@pytest.fixture
def t2():
    return FakeTunnel("oidc:kim")


async def until(check, timeout=1.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


# ---- asking and the grant ------------------------------------------------------


async def test_with_no_call_running_control_is_granted_at_once(controls, passed, t1):
    # Requested first, even then: the grant waits for the pages to be followed
    # (ruling 27), and lands without waiting for any call.
    assert controls.ask(t1) == "requested"
    await until(lambda: t1.granted)
    refused = controls.refusal("g1", "navigate")
    assert isinstance(refused, Controlled)
    assert str(refused) == HELD.format(who="drk", at="15:12")
    assert passed.marked == ["g1"]
    assert controls.controlling("w1", "oidc:drk")


async def test_with_a_call_running_control_is_requested_then_granted(
    controls, passed, clock, t1
):
    passed.value = False
    assert controls.ask(t1) == "requested"
    assert "asked for control" in str(controls.refusal("g1", "interact"))
    assert not controls.controlling("w1", "oidc:drk")
    await asyncio.sleep(0.05)
    assert not t1.granted
    clock.now = T + 60
    passed.value = True
    await until(lambda: t1.granted)
    assert str(controls.refusal("g1", "interact")) == HELD.format(who="drk", at="15:13")
    assert controls.controlling("w1", "oidc:drk")
    assert passed.marked == ["g1"]  # one mark per episode


async def test_reads_and_paste_are_never_refused(controls, t1):
    controls.ask(t1)
    for tool in ("extract", "outline", "screenshot", "print", "network_body", "paste"):
        assert controls.refusal("g1", tool) is None, tool
    assert controls.refusal("g1", "a_tool_nobody_declared") is not None
    assert controls.refusal("g2", "navigate") is None  # another browser


async def test_leaving_while_requested_ends_the_episode(controls, passed, t1):  # ruling 23
    passed.value = False
    controls.ask(t1)
    controls.withdraw(t1)
    assert controls.refusal("g1", "navigate") is None
    assert controls.unsaid("w1").granted is None
    passed.value = True
    await asyncio.sleep(0.05)
    assert not t1.granted  # the pending grant went with it


async def test_control_is_held_while_any_viewer_holds_it(controls, t1, t2):
    controls.ask(t1)
    controls.ask(t2)
    await until(lambda: t1.granted and t2.granted)
    assert str(controls.refusal("g1", "navigate")).startswith("drk and kim has control")
    controls.withdraw(t1)
    assert str(controls.refusal("g1", "navigate")).startswith("kim has control")
    assert not controls.controlling("w1", "oidc:drk") and controls.controlling("w1", "oidc:kim")
    controls.withdraw(t2)
    assert controls.refusal("g1", "navigate") is None
    assert not controls.controlling("w1", "oidc:kim")


async def test_a_second_viewer_joins_the_episode_in_its_state(controls, passed, t1, t2):
    passed.value = False
    assert controls.ask(t1) == "requested"
    assert controls.ask(t2) == "requested"
    assert controls.ask(t1) == "requested"  # asking again changes nothing
    passed.value = True
    await until(lambda: t1.granted and t2.granted)
    third = FakeTunnel("oidc:lee")
    assert controls.ask(third) == "control"
    assert not third.granted  # told by its answer, not by a grant
    assert passed.marked == ["g1"]


async def test_the_browser_ending_releases_with_ended(controls, t1):
    controls.ask(t1)
    controls.ended("g2")  # another browser: nothing
    assert controls.refusal("g1", "navigate") is not None
    controls.ended("g1")
    assert controls.refusal("g1", "navigate") is None
    waited = await controls.wait("w1", 1)
    assert waited.kind == "handed_back" and waited.episode.ended
    assert waited.episode.state == "released" and waited.episode.done.is_set()


async def test_the_browser_ending_cancels_a_pending_grant(controls, passed, t1):
    passed.value = False
    controls.ask(t1)
    controls.ended("g1")
    passed.value = True
    await asyncio.sleep(0.05)
    assert not t1.granted and controls.refusal("g1", "navigate") is None


async def test_a_new_browser_in_the_workspace_starts_a_new_episode(controls, t1):
    controls.ask(t1)
    other = FakeTunnel("oidc:kim", grid_id="g2")
    assert controls.ask(other) == "requested"
    assert controls.refusal("g1", "navigate") is None
    await until(lambda: other.granted)
    assert str(controls.refusal("g2", "navigate")).startswith("kim has control")


async def test_stop_cancels_a_pending_grant_and_sets_every_event(controls, passed, t1):
    held = FakeTunnel("oidc:kim", workspace="w2", grid_id="g2")
    controls.ask(held)  # w2 held once its grant runs
    await until(lambda: held.granted)
    passed.value = False
    controls.ask(t1)  # w1 waits for a call
    waiters = [
        asyncio.create_task(controls.wait("w1", None)),
        asyncio.create_task(controls.wait("w2", None)),
    ]
    await asyncio.sleep(0.02)
    controls.stop()
    async with asyncio.timeout(1):
        results = await asyncio.gather(*waiters)
    assert [w.kind for w in results] == ["handed_back", "handed_back"]
    passed.value = True
    await asyncio.sleep(0.05)
    assert not t1.granted
    assert controls.refusal("g1", "navigate") is None
    assert controls.refusal("g2", "navigate") is None
    assert controls.unsaid("w1") is None and controls.unsaid("w2") is None


async def test_a_grant_that_fails_for_one_tunnel_still_grants_the_others(
    controls, passed, t1, t2
):
    class Broken(FakeTunnel):
        async def grant(self):
            raise RuntimeError("boom")

    passed.value = False
    controls.ask(Broken("lee"))
    controls.ask(t2)
    passed.value = True
    await until(lambda: t2.granted)
    assert controls.controlling("w1", "oidc:kim")


# ---- the words -----------------------------------------------------------------


async def test_the_refusal_says_who_and_when():
    controls = Controls(behind=Behind(), clock=Clock(T))
    admin = FakeTunnel("admin")
    controls.ask(admin)
    await until(lambda: admin.granted)
    refusal = controls.refusal("g1", "navigate")
    assert str(refusal) == "a person has control of this browser since 15:12 UTC."


async def test_the_refusal_carries_the_session_it_refused(controls):
    controls.ask(FakeTunnel("oidc:drk", workspace="w1/tester", grid_id="g2"))
    refused = controls.refusal("g2", "navigate")
    assert refused.key == "w1/tester"
    assert controls.refusal("g1", "navigate") is None


async def test_the_requested_refusal_says_who_and_when(controls, passed):
    passed.value = False
    controls.ask(FakeTunnel("oidc:alex"))
    assert str(controls.refusal("g1", "navigate")) == REQUESTED.format(
        who="alex", at="15:12"
    )


def test_said_names_people():
    assert said(["admin"]) == "a person"
    assert said(["admin", "open"]) == "a person"
    assert said(["oidc:drk", "admin", "oidc:drk", "open", "oidc:kim"]) == (
        "drk and a person and kim"
    )
    assert said(["oidc"]) == "a person", "an OIDC viewer with no name"


async def test_an_oidc_user_named_admin_never_holds_the_token_holders_control():
    from kubed.selenium_flow.live.audit import viewer_of
    from kubed.selenium_flow.principal import ADMIN, Principal

    controls = Controls(behind=Behind(), clock=Clock(T))
    holder = FakeTunnel(viewer_of(ADMIN))
    controls.ask(holder)
    await until(lambda: holder.granted)
    impostor = viewer_of(Principal("oidc", subject="s9", username="admin"))
    assert controls.controlling("w1", viewer_of(ADMIN))
    assert not controls.controlling("w1", impostor)


async def test_the_agent_reads_an_oidc_viewer_by_its_plain_name(controls, t1):
    controls.ask(t1)
    await until(lambda: t1.granted)
    assert str(controls.refusal("g1", "navigate")).startswith(
        "drk has control of this browser"
    )
    assert controls.notice("w1", ADDRESS)["who"] == ["drk"]


def test_a_gate_is_a_frozen_snapshot():
    gate = Gate("w1", ("drk",), T, "held")
    with pytest.raises(AttributeError):
        gate.state = "requested"


async def test_the_gate_is_read_from_a_worker_thread(controls, t1):
    controls.ask(t1)
    refused = await asyncio.to_thread(controls.refusal, "g1", "navigate")
    assert isinstance(refused, Controlled)


# ---- the notice ----------------------------------------------------------------


async def test_the_notice_while_requested(controls, passed):
    passed.value = False
    controls.ask(FakeTunnel("oidc:alex"))
    assert controls.notice("w1", ADDRESS) == {
        "state": "requested",
        "who": ["alex"],
        "since": "2026-10-27T15:12:11Z",
        "hint": (
            "alex asked for control of this browser at 15:12 UTC; it is theirs "
            "once this call ends. Read workspace://current/control."
        ),
    }
    assert controls.notice("w1", ADDRESS)["state"] == "requested"  # said every time


async def test_the_notice_while_held(controls, t1):
    controls.ask(t1)
    await until(lambda: t1.granted)
    notice = controls.notice("w1", "session://tester/control")
    assert notice["state"] == "held" and notice["who"] == ["drk"]
    assert notice["hint"] == (
        "drk has control of this browser since 15:12 UTC. "
        "Read session://tester/control."
    )


async def test_the_hand_back_is_taken_once_and_never_a_notice(controls, clock, t1):
    controls.ask(t1)
    clock.now = T + 180
    controls.withdraw(t1)
    assert controls.notice("w1", ADDRESS) is None
    back = controls.unsaid("w1")
    assert back.who == ["oidc:drk"] and back.until == T + 180
    assert controls.unsaid("w1") is None
    assert controls.unsaid("w2") is None


async def test_a_hand_back_put_back_is_taken_again(controls, t1):
    controls.ask(t1)
    controls.withdraw(t1)
    back = controls.unsaid("w1")
    controls.put_back("w1", back)
    assert controls.unsaid("w1") is back


async def test_a_new_episode_forgets_an_unsaid_hand_back(controls, t1, t2):
    controls.ask(t1)
    controls.withdraw(t1)
    controls.ask(t2)
    await until(lambda: t2.granted)
    assert controls.notice("w1", ADDRESS)["state"] == "held"
    controls.withdraw(t2)
    assert controls.unsaid("w1").who == ["oidc:kim"]
    assert controls.unsaid("w1") is None


async def test_a_fresh_controls_knows_nothing(controls):
    assert controls.notice("w1", ADDRESS) is None and controls.unsaid("w1") is None
    assert controls.refusal("g1", "navigate") is None
    assert not controls.controlling("w1", "oidc:drk")


# ---- waiting -------------------------------------------------------------------


async def test_waiting_with_nobody_in_control_returns_at_once(controls):
    assert await controls.wait("w1", 1) == Waited("nobody", None)


async def test_waiting_returns_an_unsaid_hand_back_once(controls, t1):
    controls.ask(t1)
    controls.withdraw(t1)
    first = await controls.wait("w1", 1)
    assert first.kind == "handed_back" and first.episode.who == ["oidc:drk"]
    assert controls.unsaid("w1") is None  # said by the wait
    assert (await controls.wait("w1", 1)).kind == "nobody"


async def test_waiting_returns_at_the_hand_back(controls, t1):
    controls.ask(t1)
    waiter = asyncio.create_task(controls.wait("w1", None))
    await asyncio.sleep(0.02)
    assert not waiter.done()
    controls.withdraw(t1)
    async with asyncio.timeout(1):
        waited = await waiter
    assert waited.kind == "handed_back" and waited.episode.state == "released"
    assert not waited.episode.ended
    assert controls.unsaid("w1") is None  # the wait said it


async def test_waiting_answers_still_at_its_timeout(controls, t1):
    controls.ask(t1)
    waited = await controls.wait("w1", 0.05)
    assert waited.kind == "still" and waited.episode.state == "held"
    assert controls.refusal("g1", "navigate") is not None


async def test_a_cancelled_wait_leaves_the_episode_holding(controls, t1):  # Review Focus 5
    controls.ask(t1)
    waiter = asyncio.create_task(controls.wait("w1", None))
    await asyncio.sleep(0.02)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert controls.refusal("g1", "navigate") is not None
    assert controls.controlling("w1", "oidc:drk")
    again = asyncio.create_task(controls.wait("w1", None))
    await asyncio.sleep(0.02)
    controls.withdraw(t1)
    async with asyncio.timeout(1):
        assert (await again).kind == "handed_back"


async def test_a_release_during_the_grant_tells_no_further_viewer(controls, passed):
    class Releasing(FakeTunnel):
        async def grant(self):
            self.granted = True
            controls.stop()

    passed.value = False
    first, second = Releasing("oidc:drk"), FakeTunnel("oidc:kim")
    controls.ask(first)
    controls.ask(second)
    passed.value = True
    await until(lambda: first.granted)
    await asyncio.sleep(0.02)
    assert not second.granted
    assert controls.refusal("g1", "navigate") is None


# ---- the pages: the grant waits for them to be followed (ruling 27) -------------


class FakeMonitor:
    """`Monitor.attach_here` and `release`; ``gate`` holds the attach open."""

    def __init__(self):
        self.attached, self.released = [], []
        self.gate: asyncio.Event | None = None
        self.fail = False

    async def attach_here(self, workspace, session_id, reason, *, browser=""):
        self.attached.append((workspace, session_id, reason))
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise BidiUnavailable("the BiDi channel did not answer")

    def release(self, session_id, reason):
        self.released.append((session_id, reason))


class FakePages:
    def __init__(self):
        self.followed, self.stopped = [], []

    def follow(self, grid_id):
        self.followed.append(grid_id)

    def listed(self, grid_id):
        return [{"url": "https://a.example/", "title": "A"}], 3

    def stop(self, grid_id):
        self.stopped.append(grid_id)
        return [{"url": "https://a.example/", "title": "A"}]


@pytest.fixture
def monitor():
    return FakeMonitor()


@pytest.fixture
def pages():
    return FakePages()


@pytest.fixture
async def followed(passed, clock, monitor, pages):
    made = Controls(behind=passed, monitor=monitor, pages=pages, clock=clock, poll=0.01)
    yield made
    made.stop()


async def test_the_grant_waits_for_the_pages_to_be_followed(followed, monitor, pages, t1):
    monitor.gate = asyncio.Event()
    assert followed.ask(t1) == "requested"
    await until(lambda: monitor.attached)
    assert pages.followed == ["g1"] and monitor.attached == [("w1", "g1", "control")]
    await asyncio.sleep(0.03)
    assert not t1.granted and not followed.controlling("w1", "oidc:drk")
    assert "asked for control" in str(followed.refusal("g1", "navigate"))
    monitor.gate.set()
    await until(lambda: t1.granted)
    episode = followed._episodes["w1"]
    assert episode.followed and episode.state == "held"
    assert followed.controlling("w1", "oidc:drk")


async def test_bidi_unavailable_still_grants_with_followed_false(followed, monitor, t1):
    monitor.fail = True
    followed.ask(t1)
    await until(lambda: t1.granted)
    episode = followed._episodes["w1"]
    assert episode.state == "held" and episode.followed is False


async def test_with_no_monitor_the_grant_lands_unfollowed(controls, t1):
    controls.ask(t1)
    await until(lambda: t1.granted)
    assert controls._episodes["w1"].followed is False


async def test_the_release_lets_control_go_and_keeps_the_pages(followed, monitor, pages, t1):
    followed.ask(t1)
    await until(lambda: t1.granted)
    episode = followed._episodes["w1"]
    followed.withdraw(t1)
    assert monitor.released == [("g1", "control")] and pages.stopped == ["g1"]
    assert episode.pages == [{"url": "https://a.example/", "title": "A"}]
    assert episode.dropped == 3


async def test_a_release_while_the_attach_is_under_way_cancels_it(followed, monitor, pages, t1):
    monitor.gate = asyncio.Event()  # never set: the attach hangs
    followed.ask(t1)
    await until(lambda: monitor.attached)
    episode = followed._episodes["w1"]
    task = episode.pending
    followed.withdraw(t1)
    async with asyncio.timeout(1):
        await asyncio.wait({task})
    assert task.cancelled() and episode.pending is None
    assert monitor.released == [("g1", "control")] and pages.stopped == ["g1"]
    assert not t1.granted


@pytest.mark.parametrize("how", ["withdraw", "ended", "stop"])
async def test_every_release_cancels_the_pending_grant(controls, passed, t1, how):
    passed.value = False
    controls.ask(t1)
    episode = controls._episodes["w1"]
    task = episode.pending
    assert task is not None
    await asyncio.sleep(0.02)  # polling the mark
    {"withdraw": lambda: controls.withdraw(t1), "ended": lambda: controls.ended("g1"),
     "stop": controls.stop}[how]()
    async with asyncio.timeout(1):
        await asyncio.wait({task})
    assert task.cancelled() and episode.pending is None
    passed.value = True
    await asyncio.sleep(0.03)
    assert not t1.granted
