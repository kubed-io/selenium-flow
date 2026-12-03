"""The Grid, as a component of the probes kubed-mcp serves.

``/health``, ``/started`` and ``/ready`` are kubed-mcp's, and a server that serves
one of its own refuses to start. What is this server's to say is whether the Grid
answers: ``ready()`` asks it, ``health()`` reports what is known without asking.
"""

from __future__ import annotations

from typing import Any

from kubed.mcp import Component, Readiness
from starlette.concurrency import run_in_threadpool

from . import urls


class GridHealth(Component):
    """Reports the Grid on ``/ready``, and the workspace store on ``/health``.

    The Grid is built after the config loads, which is after the server that
    takes this component, so ``bind`` hands it over once it exists.
    """

    name = "grid"

    def __init__(self) -> None:
        self.grid = None
        self.workspaces = None

    def bind(self, grid, workspaces) -> None:
        self.grid, self.workspaces = grid, workspaces

    def health(self, section) -> dict[str, Any] | None:
        """No I/O: a liveness probe that failed on a Grid outage would restart
        every replica for another service's fault."""
        if self.grid is None:
            return None
        return {
            "url": urls.public_url(self.grid.url),
            "workspaces": self.workspaces.kind if self.workspaces else None,
        }

    async def ready(self, section) -> Readiness:
        """Can a call be served now? A Grid that is down or not ready is
        ``failed``, which takes the pod out of the Service and leaves it running.

        ``detail`` is served without auth, so it is a fixed sentence: never the
        exception's text, which may quote a URL with credentials.
        """
        if self.grid is None:
            return Readiness(status="failed", detail="the Grid is not set up")
        grid = self.grid
        try:
            # In a thread: a Grid that has gone away blocks these synchronous
            # calls until they time out, and on the loop `/health` would stall too.
            status = await run_in_threadpool(grid.status)
            ready = bool(status["value"]["ready"])
            running = await run_in_threadpool(grid.session_count) if ready else None
        except Exception:  # noqa: BLE001 - the probe must never raise
            return Readiness(status="failed", detail="the Grid does not answer")
        if not ready:
            return Readiness(status="failed", detail="the Grid is not ready")
        return Readiness(status="ok", detail=f"{running} browsers")
