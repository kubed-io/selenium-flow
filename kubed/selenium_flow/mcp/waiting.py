"""A tool that waits: as an MCP task where the client can, as a capped blocking
call with progress where it cannot.

- `waited` runs the tool's body, ``work(cap)``, an awaitable that answers by
  itself at ``cap`` seconds ("call again") or, with ``cap`` None, only when it
  is done. In a background task the cap is off: nothing times out a client
  polling a task.
- A progress notification goes at once and every 15 s (kubed-mcp's
  `heartbeat`). On a blocking call it keeps the client's idle clock from
  running out; in a task it is the ``statusMessage`` a ``tasks/get`` reads.
- The worker has no request, so `clients.Carry` captures the workspace at
  submission.

A task tool must be ``async``: FastMCP refuses ``task=`` on a sync function.

The tasks themselves are kubed-mcp's `TasksComponent`, which `server.py` hands
the controls' release as ``before_drain``, and `Tasks` its settings.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import TypeVar

from kubed.mcp import Field, config
from kubed.mcp.protocol import TaskConfig
from kubed.mcp.tasks import TasksSettings, heartbeat
from pydantic import SecretStr

T = TypeVar("T")

# The client polls a task, nothing is pushed, and FastMCP's default is 5 s.
TASK = TaskConfig(mode="optional", poll_interval=timedelta(seconds=1))


@config("tasks")
class Tasks(TasksSettings):
    """kubed-mcp's ``tasks`` section with this server's two defaults.

    Docket stays in memory: the URL would follow ``store.url``, which this server
    does not set. A task still starts at once, because the worker's blocking read
    wakes on the write; the check interval is how often an idle worker turns, and
    how late a task scheduled for later can start. Nothing here schedules one.
    """

    url: SecretStr | None = Field(
        SecretStr("memory://"),
        doc="The tasks' engine, memory:// or redis://; memory:// when unset.",
        env="TASKS_URL",
        arg="--tasks-url",
    )
    check_interval: float = Field(
        1.0,
        gt=0,
        doc="Seconds: the worker's minimum check interval and scheduling resolution.",
        env="TASKS_CHECK_INTERVAL",
        arg="--tasks-check-interval",
    )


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
    async with heartbeat(ctx, message=message, total=limit):
        return await work(limit)
