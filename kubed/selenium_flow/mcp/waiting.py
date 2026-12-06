"""A tool that waits: as an MCP task where the client can, as a capped blocking
call with progress where it cannot.

- `waited` runs the tool's body, ``work(cap)``, an awaitable that answers by
  itself at ``cap`` seconds ("call again") or, with ``cap`` None, only when it
  is done. In a background task the cap is off: nothing times out a client
  polling a task.
- A progress notification goes at once and every `progress.HEARTBEAT`. On a
  blocking call it keeps the client's idle clock from running out; in a task it
  is the ``statusMessage`` a ``tasks/get`` reads.
- The worker has no request, so `clients.Carry` captures the workspace at
  submission.

A task tool must be ``async``: FastMCP refuses ``task=`` on a sync function.

Docket stays in memory, named in code so a stray ``FASTMCP_DOCKET_URL`` cannot
move it, and its poll interval and scheduler tick are pinned the same way. Its
worker waits for the tasks it runs when it stops, so `Tasks` lets the server's
waiters go first, or the stop would hang.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TypeVar

import anyio
from kubed.mcp import Inject, QuickMCP, StoreSettings
from kubed.mcp.protocol import TaskConfig, TasksExtension
from kubed.mcp.tasks import TasksComponent
from pydantic import BaseModel

from ..faults import Traceback
from ..live.control import Controls
from . import progress

log = logging.getLogger(__name__)

T = TypeVar("T")

# The client polls a task, nothing is pushed, and FastMCP's default is 5 s.
TASK = TaskConfig(mode="optional", poll_interval=timedelta(seconds=1))
MEMORY = "memory://"
# The worker's poll (FastMCP's default 50 ms) and its scheduler tick (docket's
# 250 ms). A task still starts at once because the worker's blocking read wakes
# on the write, so this sets how often an idle worker turns, and how late a task
# scheduled for later can start. Nothing here schedules one.
CHECK = timedelta(seconds=1)
# The worker's poll (FastMCP's default is 50 ms) and its scheduler tick
# (Docket's is 250 ms), in seconds. Both are the idle server's CPU (#219, #227).
# A task still starts at once, because the worker's blocking read wakes on the
# write.
CHECK_INTERVAL: float = 1.0


class MemoryTasks(TasksComponent):
    """kubed-mcp's `TasksComponent` with Docket pinned to memory, whatever the store."""

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        # kubed-mcp 0.10: `TasksComponent.register` reads the store's engine from
        # `mcp._provided`. The canary: test_docket_stays_in_memory_under_a_redis_store.
        provided = mcp._provided
        store = provided[StoreSettings]
        provided[StoreSettings] = store.model_copy(update={"engine": "memory"})
        try:
            super().register(mcp, section)
        finally:
            provided[StoreSettings] = store


async def release_waiters(controls: Inject[Controls]) -> None:
    """Lets every waiter go, before Docket's worker waits for them to finish."""
    controls.stop()


def tasks_component() -> MemoryTasks:
    return MemoryTasks(check_interval=CHECK_INTERVAL, before_drain=[release_waiters])


class Tasks(TasksExtension):
    """FastMCP's tasks extension, Docket in memory, with ``first`` run before
    its worker stops.

    FastMCP enters the server's own lifespan first and the extensions' after
    it, so it leaves them in the reverse order: Docket's worker stops, waiting
    for every task it runs, before the server's lifespan has let anything go.
    ``first`` is that letting go (`Controls.stop`), moved in front.
    """

    def __init__(self, *, first: Callable[[], None]):
        super().__init__(url=MEMORY, minimum_check_interval=CHECK)
        self._first = first

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None, None]:
        async with super().lifespan():
            _tick(self.server)
            try:
                yield
            finally:
                self._first()


def _tick(server) -> None:
    """Sets the running worker's scheduler tick to `CHECK`.

    FastMCP's settings have no field for docket's ``scheduling_resolution``, so
    it is set on the live worker, which reads it on every tick. The worker is
    ``server._worker``, where FastMCP's own ``CurrentWorker()`` looks first;
    that dependency itself is not in the `kubed.mcp` facade (PROT-41). Without
    a worker or the attribute, the scheduler keeps docket's default: a warning,
    never a failed start.
    """
    worker = getattr(server, "_worker", None)
    if worker is None:
        why = "FastMCP started no worker"
    elif not hasattr(worker, "scheduling_resolution"):
        why = "the worker has no scheduling_resolution"
    else:
        worker.scheduling_resolution = CHECK
        return
    log.warning("docket's scheduler keeps its default tick: %s", why)


async def _beat(ctx, cap: float | None, message: Callable[[], str]) -> None:
    started = time.monotonic()
    last = -1.0
    while True:
        # Strictly rising, as the protocol requires.
        value = max(time.monotonic() - started, last + 1e-6)
        try:
            await ctx.report_progress(value, cap, message())
        except Exception as exc:  # noqa: BLE001 - a lost notification is not a failed wait
            log.debug("progress notification not sent:\n%s", Traceback(exc))
        last = value
        await anyio.sleep(progress.HEARTBEAT)


async def waited(
    ctx,
    work: Callable[[float | None], Awaitable[T]],
    *,
    cap: float,
    message: Callable[[], str],
) -> T:
    """``await work(cap)``, reporting ``message()`` until it answers.

    ``cap`` is None in a background task (``ctx.is_background_task``), else as
    given. With no ``ctx`` - a call from outside a request - nothing is
    reported. Cancelled, the work is cancelled with it.
    """
    background = ctx is not None and ctx.is_background_task
    limit = None if background else cap
    failure: BaseException | None = None
    result = None
    async with anyio.create_task_group() as group:
        if ctx is not None:
            group.start_soon(_beat, ctx, limit, message)
        try:
            result = await work(limit)
        except Exception as exc:  # noqa: BLE001 - re-raised below, unwrapped
            # Raised outside the group, or the caller gets an ExceptionGroup.
            failure = exc
        finally:
            group.cancel_scope.cancel()
    if failure is not None:
        raise failure
    return result
