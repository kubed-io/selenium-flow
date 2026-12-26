"""The collector: files each owed recording into its workspace as it finishes.

The queue is the notes on disk (``workspaces/<name>/recordings/.pending/
<gridId>.json``), written when a recorded browser opens. The engine is one
task per process, which runs only while a recording is owed and ends when none
is. The notes survive a restart, so ``start`` picks up where the last process
left off.

It wakes on a change in the inbox (``watchfiles``: events, or polling on a
network filesystem) and on a timer, and each time sweeps:

- an ``.mp4`` whose path below the inbox holds an owed Grid id and ends in
  ``mfro`` is moved into the workspace's recordings, and its note deleted,
  once it has also sat unchanged for ``settle`` seconds (rclone checks an
  upload after writing it, and uploads one that vanished again);
- one with no ``mfro`` is moved as it is once it has been quiet for a minute
  and the browser is gone (a live recording writes a keyframe at least every
  ~17 s, so this never files one early);
- an owed browser not yet known to have ended is looked for, so a file that
  never comes has a deadline to miss.

A note marked ``discard`` is a recorded browser no workspace holds. Every
recorded browser is noted the moment it exists, and noted again without the
mark once its workspace holds it, so one whose open failed or lost a race to
bind keeps it. Its file is found the same way and deleted, and a deadline it
misses is no one's loss. The timer is a tick, or ``settle`` when that is
shorter.

Whether a session is gone is the monitor's to say (`monitor/`). Every owed
session is watched for ``"recording"`` (when it is expected, and at ``start``
for each note still owed and not ended) and released once its note is gone
from disk. The monitor reads the Grid's status, never the browser, and
announces an end as ``session.ended``, which the server hands to ``ended``.

It owns no browser and takes no session lock. ``expect`` and ``ended`` are
called from worker threads. ``expect`` writes its note in the caller's thread;
``ended`` hands the change to the loop, and the loop writes every note it
changes in a worker thread, never on itself: ``DATA_DIR`` can be NFS, and a
write that stalls on the loop stalls every request. Writes and deletes of
notes take one lock, so a note filed meanwhile is never written back.

A note leaves the queue only once it is gone from disk. Filing a recording (or
giving up on one at its deadline) first rewrites its note to say so
(``filed``, ``dropped``), then deletes it. A delete that fails leaves the
recording owed but done: every sweep retries the delete and nothing else, so
it is never matched, filed or timed out again, and a restart that finds the
note reads the same mark. A filing, once its move has begun, runs to its mark
and delete as one task that ``stop`` waits for, so a graceful shutdown
mid-copy leaves nothing half done. A hard crash between the move and the mark,
or the mark's write failing as well as the delete, leaves an unmarked note,
which the next process can file again.

The notes are read at ``start`` and again each tick until every workspace's
are read (`_load`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import math
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

import anyio
from watchfiles import awatch

from ..names import RECORDINGS_DIR, InvalidName, valid_grid_id
from ..workspace import sessions
from . import mp4

log = logging.getLogger(__name__)

# A transport that writes a temporary name and renames it is still copying.
PARTIAL_SUFFIXES = (".partial", ".part", ".tmp")


def name_for(opened_ms: int) -> str:
    """``rec-YYYYMMDD-HHMM.mp4``, UTC, from when the browser opened."""
    return time.strftime("rec-%Y%m%d-%H%M.mp4", time.gmtime(opened_ms / 1000))


@dataclass
class Owed:
    workspace: str
    grid_id: str
    opened: int
    browser: str
    ended: int | None = None
    # Done, its note still on disk: the recording was filed under this name,
    # or dropped at its deadline. Only the delete is left (see the docstring).
    filed: str | None = None
    dropped: bool = False
    # No workspace holds this browser: its video is deleted, never filed.
    discard: bool = False
    # The key of the session the browser is: what the monitor knows it by. Its
    # video is still the workspace's.
    session: str = ""

    @property
    def done(self) -> bool:
        return self.filed is not None or self.dropped


# The year 3000 in milliseconds: past it, `gmtime` raises in every sweep.
LATEST_MS = 32_503_680_000_000


def _millis(value) -> int:
    """A note's timestamp as an int, or ValueError: a note is a file somebody
    could have edited, so its fields are read, not trusted. A time that is not
    finite or not between 1970 and the year 3000 is refused here, so the note
    is skipped, rather than stopping the boot (``1e999``) or every later sweep
    (``1e20``, which ``name_for`` cannot format)."""
    if isinstance(value, float) and math.isfinite(value):
        value = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("not a timestamp")
    if not 0 <= value < LATEST_MS:
        raise ValueError("not a timestamp")
    return value


def _owed_from(workspace: str, grid_id: str, note: dict) -> Owed:
    opened, ended, filed = note.get("opened"), note.get("ended"), note.get("filed")
    return Owed(
        workspace,
        grid_id,
        0 if opened is None else _millis(opened),
        str(note.get("browser") or ""),
        None if ended is None else _millis(ended),
        None if filed is None else str(filed),
        note.get("dropped") is True,
        discard=note.get("discard") is True,
        session=_session_of(workspace, note.get("session")),
    )


def _session_of(workspace: str, raw) -> str:
    """A note's session key: one of ``workspace``'s sessions' keys, else its
    ``default``'s, which a note written with none was (WS-81)."""
    if isinstance(raw, str):
        owner, name = sessions.split(raw)
        if owner == workspace and name:
            return raw
    return sessions.key_of(workspace, sessions.DEFAULT)


class Collector:
    def __init__(
        self,
        store,
        inbox,
        *,
        wait: int,
        polling: bool,
        poll_ms: int,
        on_filed=None,
        monitor=None,
        clock=time.time,
        tick: float = 30.0,
        idle_after: float = 60.0,
        settle: float = 10.0,
    ):
        self.store = store
        self.inbox = Path(inbox)
        # `monitor.Monitor` (`watch`, `release`); None watches nothing.
        self.monitor = monitor
        self.wait = wait
        self.polling = polling
        self.poll_ms = poll_ms
        self.on_filed = on_filed
        self.clock = clock
        self.tick = tick
        self.idle_after = idle_after
        self.settle = settle
        self.owed: dict[str, Owed] = {}
        # path -> (size, mtime, first seen at that size and mtime)
        self._quiet: dict[str, tuple[int, float, float]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._stop: anyio.Event | None = None
        self._retry: asyncio.TimerHandle | None = None
        self._failing = False
        # Nested directories the last walk could not read (see _inbox_files).
        self._blind = False
        self._blind_logged = False
        self._fault_logged = False
        # Set by `stop`: a recording expected during shutdown starts no task;
        # its note is on disk, so the next process files it.
        self._stopping = False
        # Every note write or delete made from the loop, in order (`_save`).
        self._notes_lock = asyncio.Lock()
        self._saves: set[asyncio.Task] = set()
        # The notes on disk have not been read yet (`_load`).
        self._unread = False
        self._unread_logged = False
        # Inbox paths already logged as naming more than one owed Grid id.
        self._ambiguous: set[str] = set()
        # Grid ids whose note this process has said it cannot remove.
        self._undeleted: set[str] = set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---- from worker threads ----------------------------------------------

    def expect(
        self,
        workspace: str,
        grid_id: str,
        browser: str,
        *,
        discard: bool = False,
        session: str = "",
    ) -> None:
        """A recorded browser opened: note it on disk, then tell the loop.
        ``discard``: no workspace holds it (yet); its video is deleted, never
        filed. Expected again for the same browser, the second replaces the
        first (`_add`), which is how a provisional discard becomes ordinary.
        ``session`` is the key of the session the browser is: the monitor is
        told the browser by it. One not in ``workspace`` is its default's.

        Both calls come from one thread in that order, and `_post` keeps it:
        ``call_soon_threadsafe`` runs callbacks first in, first out."""
        valid_grid_id(grid_id)
        owed = Owed(
            workspace,
            grid_id,
            int(self.clock() * 1000),
            browser,
            discard=discard,
            session=_session_of(workspace, session),
        )
        try:
            self.store.write_note(workspace, grid_id, self._note(owed))
        except Exception:
            if not discard:
                # A provisional note already owed must not delete the video of
                # a browser its workspace holds: kept in memory, written again.
                self._post(lambda: self._add(owed, replacing_only=True))
            raise
        self._watch(owed)
        self._post(lambda: self._add(owed))

    def ended(self, grid_id: str) -> None:
        """A session ended (the monitor's ``session.ended``, any cause).
        Ignored unless it is owed."""
        self._post(lambda: self._mark_ended(grid_id))

    def _watch(self, owed: Owed) -> None:
        """Ask the monitor to say when this session ends."""
        if self.monitor is not None:
            self.monitor.watch(
                owed.grid_id,
                owed.session or owed.workspace,
                "recording",
                browser=owed.browser,
            )

    def _post(self, fn) -> None:
        loop = self._loop
        if loop is None:
            # Not started: no task to wake and no thread to cross, and `start`
            # re-reads the notes anyway. Safe only because the server's
            # lifespan starts the collector before any request is served.
            fn()
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            fn()
            return
        # A loop closed under a late caller refuses: the note is the queue,
        # and the next process reads it.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(fn)

    # ---- on the loop ------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        # A lock waited on binds to its loop; a restarted server has a new one.
        self._notes_lock = asyncio.Lock()
        self._unread = True
        await self._load()
        if self._busy:
            self._ensure()

    @property
    def _busy(self) -> bool:
        """The task has work: a recording owed, or the notes still to read."""
        return bool(self.owed) or self._unread

    async def _load(self) -> None:
        """Read the notes into ``owed``. Never raises a storage fault: one
        note NFS cannot read must not stop the boot. A workspace that could not
        be read keeps ``_unread`` set, so the task reads again next tick; the
        rest are owed now. Logged once a streak, by workspace and the error's
        type alone (a path names a Grid id).

        Under the notes lock from the read to the merge: a sweep's `_forget`
        waits, so this can never add back a note it deleted meanwhile."""
        failed: dict[str, str] = {}

        def fault(workspace: str, exc: OSError) -> None:
            failed.setdefault(workspace, type(exc).__name__)

        async with self._notes_lock:
            try:
                notes = await anyio.to_thread.run_sync(
                    functools.partial(self.store.notes, on_error=fault)
                )
            except OSError as exc:  # the data directory itself
                notes, failed = [], {"": type(exc).__name__}
            loaded = 0
            for workspace, grid_id, note in notes:
                try:
                    owed = _owed_from(workspace, grid_id, note)
                except ValueError:
                    log.warning(
                        "recordings: ignoring an unreadable note in workspace %s",
                        workspace,
                    )
                    continue
                # One already in memory (expected meanwhile, or read by an
                # earlier partial load) is the newer: keep it, since a `_save`
                # or a sweep may hold that object.
                if self.owed.setdefault(grid_id, owed) is owed:
                    loaded += 1
                    if not owed.done and owed.ended is None:
                        self._watch(owed)
        if loaded:
            log.info("recordings: %d owed from before the restart", loaded)
        self._unread = bool(failed)
        if failed and not self._unread_logged:
            self._unread_logged = True
            where = ", ".join(sorted(k for k in failed if k)) or "the data directory"
            log.warning(
                "recordings: notes cannot be read for %s (%s); retrying every %ss",
                where,
                ", ".join(sorted(set(failed.values()))),
                self.tick,
            )
        elif not failed and self._unread_logged:
            self._unread_logged = False
            log.info("recordings: the notes can be read again")

    async def stop(self) -> None:
        self._stopping = True
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        if self._stop is not None:
            self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        # A note change still being written lands before the process goes.
        for save in list(self._saves):
            with contextlib.suppress(Exception):
                await save

    def _add(self, owed: Owed, *, replacing_only: bool = False) -> None:
        """Owe ``owed``. One already owed for that browser is replaced: it
        keeps the first's times (its ``opened`` names the video), and its note
        is written again here, through `_save`, so a write of the first that
        the loop had under way cannot land after the caller's own and put the
        old mark back. ``replacing_only``: there is nothing to add otherwise."""
        previous = self.owed.get(owed.grid_id)
        if previous is None and replacing_only:
            return
        self.owed[owed.grid_id] = owed
        if previous is not None:
            owed.opened, owed.ended = previous.opened, previous.ended
            self._rewrite(owed)
        self._ensure()

    def _mark_ended(self, grid_id: str) -> None:
        """``ended``'s half on the loop (or, before `start`, inline)."""
        owed = self.owed.get(grid_id)
        if owed is None or owed.ended is not None or owed.done:
            return
        owed.ended = int(self.clock() * 1000)
        self._rewrite(owed)

    def _rewrite(self, owed: Owed) -> None:
        """Write ``owed``'s note again, from the loop in a task `stop` waits
        for (or, before `start`, inline: the caller's own thread)."""
        if self._loop is None:
            self._write(owed)
            return
        save = self._loop.create_task(self._save(owed))
        self._saves.add(save)
        save.add_done_callback(self._saves.discard)

    async def _save(self, owed: Owed) -> None:
        """Write ``owed``'s note as it is now, in a worker thread. Skipped once
        it is done: its note is marked, or gone and must stay gone."""
        async with self._notes_lock:
            if self.owed.get(owed.grid_id) is not owed or owed.done:
                return
            await anyio.to_thread.run_sync(self._write, owed)

    async def _forget(self, owed: Owed, filed: str | None = None) -> None:
        """Stop owing ``owed``, filed as ``filed`` or (None) dropped.

        The note is marked done first, then deleted, and only a delete that
        worked takes it out of ``owed``. One that failed leaves it owed and
        done, so the next sweep calls this again and retries the delete alone
        (the mark is already on disk). Under the notes lock throughout, so a
        `_save` waiting for it finds the recording done or gone and writes
        nothing back."""
        async with self._notes_lock:
            if self.owed.get(owed.grid_id) is not owed:
                return
            if not owed.done:
                owed.filed, owed.dropped = filed, filed is None
                # Best effort: if it fails too, only a restart can mistake the
                # note for an owed one (the module docstring).
                await anyio.to_thread.run_sync(self._write, owed)
            try:
                await anyio.to_thread.run_sync(
                    self.store.delete_note, owed.workspace, owed.grid_id
                )
            except OSError as exc:
                # Once a recording a process, whether this one marked it or
                # found it marked: not persisted, so a restart says it again.
                if owed.grid_id not in self._undeleted:
                    self._undeleted.add(owed.grid_id)
                    log.warning(
                        "recordings: a note for %s could not be removed (%s); "
                        "retrying every %ss",
                        owed.workspace,
                        type(exc).__name__,
                        self.tick,
                    )
                return
            self._undeleted.discard(owed.grid_id)
            if self.owed.get(owed.grid_id) is owed:  # else expected again meanwhile
                del self.owed[owed.grid_id]
                if self.monitor is not None:
                    self.monitor.release(owed.grid_id, "recording")

    def _ensure(self) -> None:
        loop = self._loop
        if loop is None or self._stopping:
            return
        try:
            on_loop = asyncio.get_running_loop() is loop
        except RuntimeError:
            on_loop = False
        if not on_loop:
            # Only the loop starts the task; `_post` brings every caller here.
            return
        if self._retry is not None:
            # A retry still pending is superseded by this start.
            self._retry.cancel()
            self._retry = None
        if not self.running:
            self._task = loop.create_task(self._run())

    async def _run(self) -> None:
        try:
            while self._busy:
                self._stop = anyio.Event()
                await self._swept()
                if not self._busy:
                    break
                async for _changes in awatch(
                    self.inbox,
                    stop_event=self._stop,
                    force_polling=self.polling,
                    poll_delay_ms=self.poll_ms,
                    yield_on_timeout=True,
                    rust_timeout=max(1, int(self._look * 1000)),
                    watch_filter=None,
                    recursive=True,
                ):
                    await self._swept()
                    if not self._busy:
                        self._stop.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the notes keep the queue; retried
            if not self._failing:
                # Once per streak, and no traceback: a path in one names a
                # Grid id, which the operator's log never shows.
                workspaces = sorted({o.workspace for o in self.owed.values()})
                log.warning(
                    "recordings: a sweep failed (%s) with %s; retrying every %ss",
                    type(exc).__name__,
                    f"recordings owed for {', '.join(workspaces)}"
                    if workspaces
                    else "notes not yet read",
                    self.tick,
                )
            self._failing = True
            if not self._stopping and self._loop is not None:
                self._retry = self._loop.call_later(self.tick, self._ensure)
        finally:
            if self._task is asyncio.current_task():
                self._task = None

    @property
    def _look(self) -> float:
        """Seconds the watch waits for a change before sweeping anyway: a
        tick, or ``settle`` when shorter, so a finished file in an inbox gone
        quiet is filed once it has settled rather than a tick later."""
        return min(self.tick, self.settle) if self.settle > 0 else self.tick

    async def _swept(self) -> None:
        if self._unread:
            await self._load()
        await self.sweep()
        if self._failing:
            self._failing = False
            log.info("recordings: sweeping again")

    async def sweep(self) -> None:
        """One look: file what is finished, look for the rest, drop the late."""
        files = await anyio.to_thread.run_sync(self._inbox_files)
        now = self.clock()
        present = {str(path) for path, _size, _mtime in files}
        self._quiet = {k: v for k, v in self._quiet.items() if k in present}
        # The ids as they are now, taken on the loop: the thread reads this
        # snapshot, never `owed`, which an expect can change meanwhile.
        matches, complete = await anyio.to_thread.run_sync(
            self._index, files, frozenset(self.owed)
        )
        for grid_id, owed in list(self.owed.items()):
            if self.owed.get(grid_id) is not owed:
                continue  # filed or dropped while this sweep awaited
            if owed.done:
                await self._forget(owed)  # its note is all that is left
                continue
            # None for one expected after the snapshot too: matched next sweep.
            match = matches.get(grid_id)
            quiet = 0.0
            if match is not None:
                path, size, mtime = match
                done = complete.get(str(path))
                if done is None:
                    continue  # its read faulted: tried again next sweep
                quiet = self._quiet_for(path, size, mtime, now)
                if done:
                    if quiet >= self.settle:
                        await self._file(owed, path)
                    continue
            idle = quiet >= self.idle_after
            if match is not None:
                if idle and owed.ended is not None:
                    if not owed.discard:
                        log.info(
                            "recordings: %s/%s ends without a trailer; filed as it is",
                            owed.workspace,
                            name_for(owed.opened),
                        )
                    await self._file(owed, match[0])
                continue
            if (
                owed.ended is not None
                and not self._blind
                and now * 1000 - owed.ended >= self.wait * 1000
            ):
                await self._forget(owed)
                if owed.discard:
                    log.debug(
                        "recordings: no video came to discard for %s", owed.workspace
                    )
                    continue
                log.warning(
                    "recording for workspace %s (opened %s UTC) never reached "
                    "RECORDING_DIR; see the README's Recording section",
                    owed.workspace,
                    time.strftime("%H:%M", time.gmtime(owed.opened / 1000)),
                )

    async def _file(self, owed: Owed, path: Path) -> None:
        """File ``path`` for ``owed``: the move, the mark and the delete as one
        task, shielded and held in ``_saves``. Cancelling the sweep (``stop``)
        does not stop a move already copying in its thread, so without this the
        recording would be filed and its note left unmarked."""
        filing = asyncio.get_running_loop().create_task(self._filing(owed, path))
        self._saves.add(filing)
        filing.add_done_callback(self._saves.discard)
        await asyncio.shield(filing)

    async def _filing(self, owed: Owed, path: Path) -> None:
        if self.owed.get(owed.grid_id) is not owed:
            return  # replaced while the sweep awaited: the next one decides
        if owed.discard:
            await self._discarding(owed, path)
            return
        try:
            entry = await anyio.to_thread.run_sync(
                self.store.move_in,
                owed.workspace,
                path,
                name_for(owed.opened),
                RECORDINGS_DIR,
            )
        except (OSError, InvalidName) as exc:
            # The inbox name carries the Grid id; the operator's log never does.
            log.warning(
                "recordings: could not file %s/%s: %s",
                owed.workspace,
                name_for(owed.opened),
                type(exc).__name__,
            )
            return
        await self._forget(owed, entry["name"])
        self._quiet.pop(str(path), None)
        log.info("recordings: filed %s/%s", owed.workspace, entry["name"])
        if self.on_filed is not None:
            self.on_filed()

    async def _discarding(self, owed: Owed, path: Path) -> None:
        """Delete ``path`` instead of filing it: no workspace holds its browser."""
        try:
            await anyio.to_thread.run_sync(path.unlink)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning(
                "recordings: could not discard a video for %s: %s",
                owed.workspace,
                type(exc).__name__,
            )
            return
        await self._forget(owed)
        self._quiet.pop(str(path), None)
        log.info(
            "recordings: discarded a video for %s: no workspace holds its browser",
            owed.workspace,
        )

    def _quiet_for(self, path: Path, size: int, mtime: float, now: float) -> float:
        """How long ``path`` has kept this size and mtime, as of ``now``."""
        key = str(path)
        seen = self._quiet.get(key)
        if seen is None or seen[0] != size or seen[1] != mtime:
            self._quiet[key] = (size, mtime, now)
            return 0.0
        return now - seen[2]

    def _ids_in(self, path: Path, owed: frozenset[str]) -> list[str]:
        """The ids of ``owed`` in ``path`` below the inbox, folders and file name
        alike (the recorder's per-session subfolder mode keeps the id only in
        the folder). Empty for a file that is not an ``.mp4``. A path holding
        more than one owed id is ambiguous: it matches none, and is logged once
        without the ids.

        Every slice of the path as long as some owed id is looked up in the
        set: ``g in below`` for each id, at a cost that grows with the path
        and not with the ids owed."""
        if path.suffix.lower() != ".mp4":
            return []
        try:
            below = path.relative_to(self.inbox).as_posix()
        except ValueError:
            below = path.name
        ids = sorted(
            {
                below[i : i + n]
                for n in {len(g) for g in owed}
                for i in range(len(below) - n + 1)
            }
            & owed
        )
        if len(ids) > 1:
            if below not in self._ambiguous:
                self._ambiguous.add(below)
                log.warning(
                    "recordings: a file in the inbox names more than one owed "
                    "Grid id; it is skipped"
                )
            return []
        self._ambiguous.discard(below)
        return ids

    def _index(
        self, files, owed: frozenset[str]
    ) -> tuple[dict[str, tuple[Path, int, float]], dict[str, bool]]:
        """One pass over ``files``: each owed id's file (the first, in walk
        order, naming that id alone), and whether each file naming one owed id
        ends in a trailer. A file whose read faulted is left out of the second,
        and the sweep goes blind so no note is dropped meanwhile. In a worker
        thread."""
        matches: dict[str, tuple[Path, int, float]] = {}
        out: dict[str, bool] = {}
        faults = []
        for entry in files:
            path = entry[0]
            ids = self._ids_in(path, owed)
            if not ids:
                continue
            matches.setdefault(ids[0], entry)
            try:
                out[str(path)] = mp4.is_complete(path)
            except OSError as exc:
                faults.append(exc)
        if faults:
            self._blind = True
            if not self._fault_logged:
                self._fault_logged = True
                log.warning(
                    "recordings: %d recording(s) cannot be read (%s); they will "
                    "be tried again and nothing owed is dropped while that lasts",
                    len(faults),
                    type(faults[0]).__name__,
                )
        else:
            self._fault_logged = False
        return matches, out

    def _inbox_files(self) -> list[tuple[Path, int, float]]:
        """Every candidate in the inbox with its size and mtime. In a worker
        thread: on a network filesystem a stat can hang."""
        # os.walk swallows a directory it cannot read, which scans as empty and
        # lets an owed recording age past `wait` and be dropped. The inbox root
        # unreadable raises, so _run logs it once per streak and retries with
        # every expectation kept. A nested one is skipped, so one bad subfolder
        # cannot starve every other recording, but while any subtree is
        # unreadable, sweep() drops no late note: the file could be in there.
        unreadable = []

        def onerror(exc: OSError) -> None:
            if Path(exc.filename or "") == self.inbox:
                raise exc
            unreadable.append(exc)

        found = []
        walk = os.walk(self.inbox, onerror=onerror, followlinks=False)
        for root, dirs, names in walk:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in names:
                if name.startswith(".") or name.endswith(PARTIAL_SUFFIXES):
                    continue
                path = Path(root) / name
                try:
                    # lstat: a link is never a recording, whatever it names.
                    info = os.lstat(path)
                except FileNotFoundError:
                    continue  # gone mid-scan: simply gone
                except OSError as exc:
                    unreadable.append(exc)  # present but unseen: blind
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                found.append((path, info.st_size, info.st_mtime))
        self._blind = bool(unreadable)
        if not unreadable:
            self._blind_logged = False
        elif not self._blind_logged:
            self._blind_logged = True
            # Once per streak; no path, which can name a Grid id.
            log.warning(
                "recordings: %d inbox folder(s) cannot be read (%s); recordings "
                "owed will not be dropped while that lasts",
                len(unreadable),
                type(unreadable[0]).__name__,
            )
        return found

    def _note(self, owed: Owed) -> dict:
        note = {"opened": owed.opened, "ended": owed.ended, "browser": owed.browser}
        if owed.filed is not None:
            note["filed"] = owed.filed
        if owed.dropped:
            note["dropped"] = True
        if owed.discard:
            note["discard"] = True
        if owed.session:
            note["session"] = owed.session
        return note

    def _write(self, owed: Owed) -> None:
        try:
            self.store.write_note(owed.workspace, owed.grid_id, self._note(owed))
        except OSError as exc:
            log.warning(
                "recordings: could not update a note for %s: %s",
                owed.workspace,
                type(exc).__name__,
            )
