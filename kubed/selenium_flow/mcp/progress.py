"""Reporting a long flow run while it runs, as MCP progress notifications.

A client that put a `progressToken` on a call gets `notifications/progress`
while it runs; one that did not gets nothing. They keep the call alive (Claude
Code aborts an HTTP tool call that sends nothing for five minutes, and any
notification resets that clock) and let a client draw a bar. The model never
sees them.

The ticker reports when the step changes and on a heartbeat inside a step,
since one step can outlast the idle window. It samples: steps that start and
finish between two looks are folded into the next report.
"""

from __future__ import annotations

import threading
import time

import anyio
from kubed.mcp.tasks import heartbeat

# Well inside the shortest idle window any client is known to use; the same
# 15 s as kubed-mcp's `heartbeat` default.
HEARTBEAT = 15.0

# How often the ticker looks for a new step.
LOOK = 0.5

# Seconds into a step at which its sliver of the bar is half full. Progress has
# to rise with every notification, and a step's length is unknown, so the
# fraction approaches the next step without ever reaching it.
HALF = 30.0


class Watch:
    """Where a run is. Written by the worker thread, read by the ticker."""

    def __init__(self, total: int = 0):
        self.total = total
        self.number = 0
        self.summary = ""
        self.started = time.monotonic()
        self.stop = threading.Event()

    def step(self, entry: dict, total: int) -> None:
        """`flows.run`'s ``before_step``."""
        self.total = total
        self.summary = entry.get("summary") or str(entry.get("tool") or "")
        self.started = time.monotonic()
        # Last, so the ticker never sees a new number beside the old summary.
        self.number = int(entry.get("n") or 0)

    def progress(self, now: float) -> tuple[float, str]:
        """The bar's position and the line beside it, at ``now``."""
        if not self.number:
            return 0.0, "starting"
        elapsed = max(now - self.started, 0.0)
        fraction = elapsed / (elapsed + HALF)
        message = f"step {self.number}/{self.total}: {self.summary}"
        if elapsed >= HEARTBEAT:
            message += f" ({_duration(elapsed)})"
        return self.number - 1 + fraction, message


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}m{seconds:02d}s" if minutes else f"{seconds}s"


class _Totalled:
    """``ctx`` with the flow's total on every report.

    `heartbeat` fixes ``total`` when it starts, and a flow's is known only at
    its first step, so the total is read from ``watch`` at each report.
    """

    def __init__(self, ctx, watch: Watch):
        self._ctx = ctx
        self._watch = watch

    async def report_progress(self, progress, total=None, message=None):
        await self._ctx.report_progress(progress, self._watch.total or None, message)

    def __getattr__(self, name):
        return getattr(self._ctx, name)


async def _tick(ctx, watch: Watch) -> None:
    # Read before the heartbeat's first report, so a step that starts while it
    # is in flight differs from `reported` at the next look.
    reported = watch.number
    async with heartbeat(
        _Totalled(ctx, watch),
        every=HEARTBEAT,
        message=lambda: watch.progress(time.monotonic())[1],
        progress=lambda: watch.progress(time.monotonic())[0],
    ) as beat:
        while True:
            await anyio.sleep(LOOK)
            if watch.number != reported:
                reported = watch.number
                await beat.now()


async def reporting(ctx, work, watch: Watch):
    """Run ``work()`` in a thread, reporting ``watch`` to ``ctx`` until it ends.

    The thread is abandoned on cancellation, not waited for, so the cancelled
    coroutine can set ``watch.stop`` at once; the run stops at its next step or
    poll, and `flows.run` reports why.

    With no ``ctx`` (a call from outside a request) nothing is reported, and
    cancellation still stops the run.
    """
    failure = None
    try:
        async with anyio.create_task_group() as group:
            if ctx is not None:
                group.start_soon(_tick, ctx, watch)
            try:
                result = await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
            except Exception as exc:  # noqa: BLE001 - re-raised below, unwrapped
                # Raised outside the group, or the caller gets an
                # ExceptionGroup `errors` cannot read. Cancellation is not an
                # Exception and still propagates.
                failure = exc
            finally:
                group.cancel_scope.cancel()
    finally:
        watch.stop.set()
    if failure is not None:
        raise failure
    return result
