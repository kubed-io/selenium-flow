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

Docket is kubed-mcp's `TasksComponent`, pinned to memory (`MemoryTasks`): a
Redis Docket would redeliver a dead worker's task and keep the request snapshot
at rest. Its worker waits for the tasks it runs when it stops, so
`release_waiters` runs before it drains and lets the server's waiters go, or
the stop would hang.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import TypeVar

from kubed.mcp import Inject, QuickMCP, StoreSettings
from kubed.mcp.protocol import TaskConfig
from kubed.mcp.tasks import TasksComponent, heartbeat
from pydantic import BaseModel

from ..live.control import Controls
from . import progress

T = TypeVar("T")

# The client polls a task, nothing is pushed, and FastMCP's default is 5 s.
TASK = TaskConfig(mode="optional", poll_interval=timedelta(seconds=1))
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
    reported. Cancelled, the work is cancelled with it. The reports are
    kubed-mcp's `heartbeat`: one at once, then every `progress.HEARTBEAT`; a
    failed one is logged once, by its type, and never fails the work.
    """
    background = ctx is not None and ctx.is_background_task
    limit = None if background else cap
    async with heartbeat(ctx, every=progress.HEARTBEAT, message=message, total=limit):
        return await work(limit)
