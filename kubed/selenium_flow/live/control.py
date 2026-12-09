"""Who has control of which browser: requested, held, handed back.

A person clicking Control requests it. Control is granted once the calls that
queued on the session's lock before the request have had their turn, and once
the pages the person reaches are followed or could not be, so every request is
answered ``requested`` first, even with no call running. From the request on,
a call that would change the browser is refused with `faults.Controlled`,
naming who and since when, and reads keep answering. The last viewer to leave
Control, or to withdraw a request, hands the browser back.

One episode per workspace, run on the event loop. The one thing read off it is
the gate: a dict from Grid id to a frozen `Gate`, replaced whole and never
mutated, so a worker thread's `refusal` is one dict read. The grant's turn is a
mark in the lock's queue that the loop polls; no thread waits on the lock for it.

`holder` is what the context's ``control`` says, read from any thread like the
gate, and `changed` what a ``?wait=`` read of it waits on: the next change of
that value, the grant and the release included.

`await_control` is the agent's side: it waits for the episode to end and answers
with what the person did, read through `Workspaces.handed_back`.

Process memory, like the tunnels: a restart forgets every episode.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import time
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Literal

import anyio

from ..core.capabilities import UNDER_CONTROL
from ..faults import Controlled
from .audit import duration, shown

PERSON = "a person"
ANONYMOUS = ("admin", "open", "oidc")
# The only caller of a `paste` is the admin's paste route, after its own
# `controlling` check: the person in control is never refused.
PASTE = "paste"

HELD = "{who} has control of this browser since {at} UTC."
REQUESTED = "{who} asked for control of this browser at {at} UTC."
# What an MCP refusal adds (`mcp.control.Notices`), and how long its address
# waits: the HTTP surface's sentence ends at the time.
WAIT_FOR = "Read {address} for the hand-back."
REFUSAL_WAIT = "60s"
# The notice on a result while a person asks or holds: the call was let finish.
NOTICE_HELD = HELD + " Read {address}."
NOTICE_REQUESTED = (
    "{who} asked for control of this browser at {at} UTC; it is theirs once this "
    "call ends. Read {address}."
)
# After a hand-back's sentence, when the person held the browser and it is
# still there.
LOOK = "Look at the page before carrying on."

# What `await_control` answers, its progress line, and the clauses of the
# hand-back's sentence.
STILL = "still in {who}'s control; call again."
NOBODY = "nobody has control of this browser: carry on."
ENDED = "the browser ended while {who} had control: call open_session."
BACK = "{who} handed back at {at} UTC after {held}; {pages}"
WITHDRAWN = (
    "{who} withdrew the request for control at {at} UTC before it was granted: "
    "nothing changed."
)
REACHED = "visited lists the {n} they reached, oldest first."
REACHED_SOME = "visited lists the last {n} of the {total} pages they reached."
REACHED_NONE = "they reached no other page."
UNFOLLOWED = "the pages they reached could not be followed."
WAITING = "waiting for {who} to hand back control"
STOPPING = "the server is stopping: call await_control again once it is back."

ANSWERS = frozenset(name for name, says in UNDER_CONTROL.items() if says == "answers")


def names(who: Iterable[str]) -> list[str]:
    """Who, as a sentence names them, once each: `admin`, `open` and a nameless
    OIDC viewer are "a person", any other by its plain name (`audit.shown`)."""
    return list(
        dict.fromkeys(PERSON if name in ANONYMOUS else shown(name) for name in who)
    )


def said(who: Iterable[str]) -> str:
    return " and ".join(names(who))


def _hhmm(at: float) -> str:
    return time.strftime("%H:%M", time.gmtime(at))


def _iso(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def _holding(gate: Gate) -> dict:
    """The ``control`` value a gate says: the person, asking or holding."""
    return {
        "holder": "person",
        "state": gate.state,
        "who": names(gate.who),
        "since": _iso(gate.since),
    }


@dataclass(frozen=True)
class Gate:
    """What a worker thread reads: replaced whole, never mutated."""

    workspace: str
    who: tuple[str, ...]  # the viewers asking or holding now, in order
    since: float  # when this state began: the request, or the grant
    state: Literal["requested", "held"]


@dataclass(eq=False)
class Episode:
    workspace: str
    grid_id: str  # never logged
    who: list[str]  # everyone who asked during the episode, in order, once
    since: float  # requested
    state: Literal["requested", "held", "released"]
    granted: float | None = None
    until: float | None = None
    ended: bool = False  # the browser ended under it
    followed: bool = False  # the grant's attach held: the pages were listened for
    # The pages the person reached, oldest first, as `Pages.listed` gives them
    # (``{"url", "title"?}``, URLs as heard), and how many earlier ones went;
    # taken at the release.
    pages: list[dict] = field(default_factory=list, repr=False)
    dropped: int = 0
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    # The tunnels asking or holding now, and the grant's poll while requested.
    tunnels: list = field(default_factory=list, repr=False)
    pending: asyncio.Task | None = field(default=None, repr=False)


@dataclass(eq=False)
class Change:
    """The next change of one session's ``control`` value, and how many reads
    wait for it; set and dropped at the change, dropped by its last waiter."""

    event: asyncio.Event = field(default_factory=asyncio.Event)
    waiting: int = 0


@dataclass(frozen=True)
class Waited:
    kind: Literal["handed_back", "still", "nobody"]
    episode: Episode | None


def _running_task() -> asyncio.Task | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # no loop running: nothing of ours is either
        return None


class Controls:
    """The episodes, and the gate every host reads before it drives a browser.

    ``behind(grid_id)`` marks the session's lock queue and returns whether the
    calls before the mark have had their turn (`workspace.locks.behind`).
    ``monitor`` (`Monitor.attach_here` and `release`) and ``pages``
    (`live.pages.Pages`) follow the pages the person reaches; without them the
    grant lands unfollowed.
    """

    def __init__(
        self,
        *,
        behind: Callable[[str], Callable[[], bool]],
        monitor=None,
        pages=None,
        clock: Callable[[], float] = time.time,
        poll: float = 0.1,
    ):
        self._behind = behind
        self._monitor = monitor
        self._pages = pages
        self._clock = clock
        self._poll = poll
        self._episodes: dict[str, Episode] = {}  # workspace -> requested or held
        self._unsaid: dict[str, Episode] = {}  # workspace -> its last hand-back
        self._gates: dict[str, Gate] = {}  # Grid id -> read from any thread
        self._changes: dict[str, Change] = {}  # workspace -> its next change
        # From `stop` to the next `start`: a waiter let go answers at once,
        # never reading a page behind a call's turn on the lock.
        self.stopped = False

    # ---- the person's side, on the loop ---------------------------------------

    def ask(self, tunnel) -> Literal["control", "requested"]:
        """Start or join the workspace's episode; what the viewer is told now."""
        episode = self._episodes.get(tunnel.workspace)
        if episode is not None and episode.grid_id != tunnel.grid_id:
            # The workspace holds another browser now: the old one ended.
            self._release(episode, ended=True)
            episode = None
        if episode is None:
            # A new episode forgets an unsaid hand-back.
            self._unsaid.pop(tunnel.workspace, None)
            episode = Episode(
                tunnel.workspace,
                tunnel.grid_id,
                who=[tunnel.who],
                since=self._clock(),
                state="requested",
            )
            episode.tunnels.append(tunnel)
            self._episodes[tunnel.workspace] = episode
            self._shut(episode)
            # The grant is a task even when no call is running: it waits for
            # the pages to be followed, and the viewer hears "requested" first.
            episode.pending = asyncio.get_running_loop().create_task(
                self._turn(episode, self._behind(tunnel.grid_id))
            )
            return "requested"
        if tunnel not in episode.tunnels:
            episode.tunnels.append(tunnel)
            if tunnel.who not in episode.who:
                episode.who.append(tunnel.who)
            self._shut(episode)
        return "control" if episode.state == "held" else "requested"

    def withdraw(self, tunnel) -> None:
        """The viewer went to Watch, or its tunnel ended. The last one hands back."""
        episode = self._episodes.get(tunnel.workspace)
        if episode is None or tunnel not in episode.tunnels:
            return
        episode.tunnels.remove(tunnel)
        if episode.tunnels:
            self._shut(episode)
        else:
            self._release(episode)

    def ended(self, grid_id: str) -> None:
        """`session.ended`: the browser went from under the episode."""
        for episode in list(self._episodes.values()):
            if episode.grid_id == grid_id:
                self._release(episode, ended=True)

    def start(self) -> None:
        """The server is serving again, after a `stop`."""
        self.stopped = False

    def stop(self) -> None:
        """The server is stopping: every pending grant goes, every waiter returns
        with its episode, and nothing is left to be said to a later call."""
        self.stopped = True
        for episode in list(self._episodes.values()):
            self._release(episode)
        self._unsaid.clear()

    # ---- the grant -------------------------------------------------------------

    async def _turn(self, episode: Episode, passed: Callable[[], bool]) -> None:
        """Poll the mark from the loop, then grant; cancelled by the release."""
        try:
            while not passed():
                await asyncio.sleep(self._poll)
            await self._grant(episode)
        finally:
            if episode.pending is _running_task():
                episode.pending = None

    async def _grant(self, episode: Episode) -> None:
        """Follow the pages, then hold and tell every requesting viewer. A page
        the person reaches must not be missed, so the grant waits for the
        attach, up to the monitor's ``ATTACH_TIMEOUT``; one that fails grants
        all the same, unfollowed."""
        if episode.state != "requested":
            return
        episode.followed = await self._follow(episode)
        if episode.state != "requested":  # released meanwhile
            return
        self._hold(episode)
        for tunnel in list(episode.tunnels):
            if episode.state != "held":  # released while an earlier one was told
                return
            try:
                await tunnel.grant()
            except Exception:  # noqa: BLE001 - one viewer's failure is its own
                # A `Tunnel` ends itself on a failure it did not expect.
                continue

    async def _follow(self, episode: Episode) -> bool:
        """Owe the monitor ``control`` for this browser, its pages listed from
        now; whether the connection is held. Cancelled by the release."""
        if self._monitor is None or self._pages is None:
            return False
        self._pages.follow(episode.grid_id)
        try:
            await self._monitor.attach_here(
                episode.workspace, episode.grid_id, "control"
            )
        except Exception:  # noqa: BLE001 - BidiUnavailable: granted unfollowed
            return False
        return True

    def _hold(self, episode: Episode) -> None:
        episode.state = "held"
        episode.granted = self._clock()
        self._shut(episode)

    # ---- the release -------------------------------------------------------------

    def _release(self, episode: Episode, *, ended: bool = False) -> None:
        if episode.state == "released":
            return
        pending, episode.pending = episode.pending, None
        if pending is not None and pending is not _running_task():
            pending.cancel()
        episode.state = "released"
        episode.until = self._clock()
        episode.ended = ended
        episode.tunnels.clear()
        # Never awaits: called from withdraw, ended and stop. An attach still
        # under way went with the pending grant, cancelled above.
        if self._monitor is not None:
            self._monitor.release(episode.grid_id, "control")
        if self._pages is not None:
            episode.pages, episode.dropped = self._pages.listed(episode.grid_id)
            self._pages.stop(episode.grid_id)
        if self._episodes.get(episode.workspace) is episode:
            del self._episodes[episode.workspace]
        gate = self._gates.get(episode.grid_id)
        if gate is not None and gate.workspace == episode.workspace:
            self._gates.pop(episode.grid_id, None)
        self._unsaid[episode.workspace] = episode
        episode.done.set()
        self._changed(episode.workspace)

    def _shut(self, episode: Episode) -> None:
        """Replace the episode's gate whole with what it is now."""
        state = "held" if episode.state == "held" else "requested"
        since = episode.granted if state == "held" else episode.since
        who = tuple(dict.fromkeys(t.who for t in episode.tunnels))
        gate = Gate(episode.workspace, who, since, state)
        before = self._gates.get(episode.grid_id)
        self._gates[episode.grid_id] = gate
        if before is None or _holding(before) != _holding(gate):
            self._changed(episode.workspace)

    def _changed(self, workspace: str) -> None:
        """The workspace's ``control`` value changed: every read waiting on it
        answers."""
        change = self._changes.pop(workspace, None)
        if change is not None:
            change.event.set()

    # ---- what the callers hear ----------------------------------------------------

    def refusal(self, session_id: str, tool: str) -> Controlled | None:
        """The refusal for ``tool`` on this browser, or None. From any thread."""
        gate = self._gates.get(session_id)
        if gate is None or tool == PASTE or tool in ANSWERS:
            return None
        sentence = HELD if gate.state == "held" else REQUESTED
        return Controlled(
            sentence.format(who=said(gate.who), at=_hhmm(gate.since)),
            key=gate.workspace,
        )

    def holder(self, key: str) -> dict:
        """Who holds the session ``key``'s browser now, as the context's
        ``control`` says it: ``{"holder": "agent"}``, or the person with the
        state, who and since when. From any thread: the episode, then its
        gate, each one dict read, as `refusal` reads the gate."""
        episode = self._episodes.get(key)
        gate = None if episode is None else self._gates.get(episode.grid_id)
        if gate is None or gate.workspace != key:
            return {"holder": "agent"}
        return _holding(gate)

    def changed(self, key: str) -> Coroutine[None, None, None] | None:
        """What a ``?wait=`` read of the session ``key``'s control waits on:
        None while nobody holds or asks for it, so the read answers at once;
        else a coroutine that returns at the next change of the value, the
        grant and the release included. On the loop.

        The coroutine is the reader's, and cancelling it changes nothing of
        the person's: it waits on an event of its own, dropped by its last
        waiter, never on the episode."""
        if key not in self._episodes:
            return None
        return self._next_change(key)

    async def _next_change(self, key: str) -> None:
        change = self._changes.get(key)
        if change is None:
            change = self._changes[key] = Change()
        change.waiting += 1
        try:
            await change.event.wait()
        finally:
            change.waiting -= 1
            if not change.waiting and self._changes.get(key) is change:
                del self._changes[key]

    def controlling(self, workspace: str, who: str) -> bool:
        """Whether ``who`` holds Control of the workspace now: never while requested."""
        episode = self._episodes.get(workspace)
        return (
            episode is not None
            and episode.state == "held"
            and any(t.who == who for t in episode.tunnels)
        )

    def quiet(self) -> bool:
        """Whether no session is held, requested or has a hand-back unsaid: a
        result then has nothing to carry, and need not look up its session."""
        return not self._episodes and not self._unsaid

    def notice(self, key: str, address: str) -> dict | None:
        """What the agent's result says while a person asks for or holds the
        session ``key``'s browser, naming ``address`` to read; None otherwise.
        Said every time, so it never spends anything: a hand-back is
        `unsaid`'s."""
        episode = self._episodes.get(key)
        gate = None if episode is None else self._gates.get(episode.grid_id)
        if gate is None:
            return None
        sentence = NOTICE_HELD if gate.state == "held" else NOTICE_REQUESTED
        return {
            "state": gate.state,
            "who": names(gate.who),
            "since": _iso(gate.since),
            "hint": sentence.format(
                who=said(gate.who), at=_hhmm(gate.since), address=address
            ),
        }

    def unsaid(self, key: str) -> Episode | None:
        """The session ``key``'s hand-back nobody has been told yet, taken:
        the next result says it (`back_notice`), and `put_back` returns it
        when that result is never sent."""
        return self._unsaid.pop(key, None)

    def waiting(self, workspace: str) -> str:
        """The progress line of a wait for this workspace's hand-back. Reads
        the episode only: never says, so never spends, a hand-back."""
        episode = self._episodes.get(workspace)
        who = said(episode.who) if episode is not None else PERSON
        return WAITING.format(who=who)

    async def wait(self, workspace: str, timeout: float | None) -> Waited:
        """Until the workspace's episode ends, up to ``timeout`` (None: no cap).

        With none under way, at once: the unsaid hand-back, which this says, or
        nobody. Cancelled, it changes nothing: the episode and its event are
        the person's, not the waiter's.
        """
        episode = self._episodes.get(workspace)
        if episode is None:
            back = self._unsaid.pop(workspace, None)
            if back is None:
                return Waited("nobody", None)
            return Waited("handed_back", back)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await episode.done.wait()
        if not episode.done.is_set():
            return Waited("still", episode)
        if self._unsaid.get(workspace) is episode:
            del self._unsaid[workspace]
        return Waited("handed_back", episode)

    def put_back(self, workspace: str, episode: Episode) -> None:
        """Make a hand-back `wait` spent unsaid again, for a waiter that never
        answered; not once the workspace has moved on or the server stops."""
        if self.stopped or workspace in self._episodes or workspace in self._unsaid:
            return
        self._unsaid[workspace] = episode


# ---- await_control ---------------------------------------------------------------


def handed(episode: Episode) -> dict:
    """What a released episode tells `Workspaces.handed_back`: plain values, so
    the workspace layer never holds the episode. The pages are as heard."""
    since = episode.granted if episode.granted is not None else episode.since
    until = episode.until if episode.until is not None else since
    held = 0 if episode.granted is None else int(max(until - episode.granted, 0))
    return {
        "control": {
            "who": names(episode.who),
            "since": _iso(since),
            "until": _iso(until),
            "held_for": held,
        },
        "ended": episode.ended,
        "followed": episode.followed,
        "pages": [dict(page) for page in episode.pages],
        "dropped": episode.dropped,
    }


# What a hand-back's notice carries of `Workspaces.handed_back`'s summary,
# beside who, when and the sentence.
SUMMARY_KEYS = (
    "visited", "dropped", "page", "outline", "page_error", "tab", "opened",
    "closed", "reopened", "site_data", "main", "main_moved",
)


def back_notice(episode: Episode, summary: dict) -> dict:
    """The notice of the first MCP result after a hand-back: who and when
    (`handed`'s), whether the browser ended, what ``summary``
    (`Workspaces.handed_back`'s) read, and the sentence, which ends `LOOK`
    when the person held the browser and it is still there."""
    told = handed(episode)["control"]
    ended = bool(summary.get("ended"))
    hint = _message(episode, summary)
    if episode.granted is not None and not ended:
        hint = f"{hint} {LOOK}"
    return {
        "state": "handed_back",
        **told,
        "ended": ended,
        **{key: summary[key] for key in SUMMARY_KEYS if key in summary},
        "hint": hint,
    }


def _still(episode: Episode) -> dict:
    """At the cap: who has it and since when, and call again."""
    held = episode.state == "held" and episode.granted is not None
    return {
        "handed_back": False,
        "ended": False,
        "control": {
            "who": names(episode.who),
            "since": _iso(episode.granted if held else episode.since),
            "state": "held" if held else "requested",
        },
        "message": STILL.format(who=said(episode.who)),
    }


def _stopping(episode: Episode | None) -> dict:
    """The server is stopping: nothing is read, so a stop is never held behind
    a call's turn on the browser. Control is forgotten with the process; the
    agent calls again once it is back."""
    control = None
    if episode is not None:
        since = episode.granted if episode.granted is not None else episode.since
        control = {"who": names(episode.who), "since": _iso(since)}
    return {
        "handed_back": False,
        "ended": False,
        "control": control,
        "message": STOPPING,
    }


def _reached(episode: Episode, summary: dict) -> str:
    if not episode.followed:
        return UNFOLLOWED
    count = len(summary.get("visited") or ())
    if not count:
        return REACHED_NONE
    if episode.dropped:
        return REACHED_SOME.format(n=count, total=count + episode.dropped)
    return REACHED.format(n="1 page" if count == 1 else f"{count} pages")


def _message(episode: Episode | None, summary: dict) -> str:
    if episode is None:
        return NOBODY
    who = said(episode.who)
    if summary.get("ended"):
        return ENDED.format(who=who)
    until = episode.until if episode.until is not None else episode.since
    if episode.granted is None:
        return WITHDRAWN.format(who=who, at=_hhmm(until))
    return BACK.format(
        who=who,
        at=_hhmm(until),
        held=duration(max(until - episode.granted, 0)),
        pages=_reached(episode, summary),
    )


async def await_control(
    controls: Controls,
    workspaces,
    name: str,
    *,
    cap: float | None,
    surface: str = "mcp",
    own: str | None = None,
) -> dict:
    """`await_control`'s one body, for both surfaces. ``own`` is the caller's
    own session (`Workspaces.own`), which the summary's pointers name ``name``
    from.

    Waits for the workspace's episode to end, up to ``cap`` (None: until it
    does, as a background task). With nobody in control it answers at once,
    with the unsaid hand-back if there is one, which this says.
    The summary is read by ``workspaces.handed_back`` (`Workspaces`, duck-typed)
    in a worker thread: it reaches the Grid, and never reopens a browser. Let
    go by the server stopping, it reads nothing and says so.
    """
    waited = await controls.wait(name, cap)
    episode = waited.episode
    if controls.stopped:
        return _stopping(episode)
    if waited.kind == "still":
        return _still(episode)
    told = None if episode is None else handed(episode)
    try:
        summary = await anyio.to_thread.run_sync(
            functools.partial(
                workspaces.handed_back, name, told, surface=surface, own=own
            )
        )
    except asyncio.CancelledError:
        # A task is marked cancelled a moment before its coroutine is, so a
        # hand-back can wake a wait nobody will read: the next call says it.
        if waited.kind == "handed_back":
            controls.put_back(name, episode)
        raise
    summary["message"] = _message(episode, summary)
    return summary
