"""What this server starts with kubed-mcp, and what it reports on kubed-mcp's
probes.

Each component is bound to the server and reads it only when called: at
start, or when a probe asks. They are built before any server exists when the
`Cli` composes them, and bound to it once it is built.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

from kubed.mcp import Component, Readiness
from kubed.mcp.redis import Redis
from pydantic import BaseModel

from . import faults, urls
from .core.browser import SHOWN_TIMEOUT
from .workspace.store import RedisStore

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

    from .server import SeleniumMCP


class WorkspaceStoreComponent(Component):
    """Binds kubed-mcp's Redis client into the workspace store and into the temp
    secrets' store (the same client), then moves the records kept in the shape
    before WS-81, before the first call."""

    name = "workspaces"

    def __init__(self, server: SeleniumMCP | None = None) -> None:
        self._server = server
        self._mcp: QuickMCP | None = None

    def bind(self, server: SeleniumMCP) -> None:
        self._server = server

    def _bound(self) -> SeleniumMCP:
        if self._server is None:
            raise RuntimeError(f"{self.name} is bound to its server before serving")
        return self._server

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        super().register(mcp, section)
        self._mcp = mcp

    async def start(self, section: BaseModel | None) -> None:
        server = self._bound()
        store = server.store
        temp = server.temp_secrets
        wants_redis = (isinstance(store, RedisStore) and not store.bound) or (
            temp.engine == "redis" and not temp.bound
        )
        shared = None
        if wants_redis and self._mcp is None:
            raise RuntimeError(
                "the workspace store component started before it was registered"
            )
        # An injected store keeps its client: a test's fake must never be
        # swapped for a real Redis.
        if isinstance(store, RedisStore) and not store.bound:
            shared = await self._mcp.resolve(Redis)
            store.bind(shared.sync_client())
        if temp.engine == "redis" and not temp.bound:
            # The temp secrets share the workspace store's client (design 1).
            if isinstance(store, RedisStore) and store.bound:
                temp.bind(store.client)
            else:
                if shared is None:
                    shared = await self._mcp.resolve(Redis)
                temp.bind(shared.sync_client())
        await asyncio.to_thread(server.workspaces.migrate_all)


class GridHealth(BaseModel):
    """What `/health` says of the Grid: its address without credentials, and
    where workspaces are kept."""

    grid: str
    workspaces: Literal["memory", "redis"]


def _serving(status: dict) -> bool:
    """Whether a `GET /status` payload shows a Grid that can serve a browser,
    one it already runs included.

    `value.ready` alone is too narrow: the Grid says false whenever it has no
    room for a new browser, while it still answers for those it runs.
    """
    value = status["value"]
    if value.get("ready"):
        return True
    for node in value.get("nodes") or ():
        availability = node.get("availability", "UP")
        if availability == "UP":
            return True
        # A draining node refuses new browsers and keeps its own until they end.
        if availability == "DRAINING" and any(
            slot.get("session") for slot in node.get("slots") or ()
        ):
            return True
    return False


class GridComponent(Component):
    """The Grid on kubed-mcp's probes: `/ready` fails while it cannot serve a
    browser, and `/health` names it."""

    name = "grid"
    health_model = GridHealth

    def __init__(self, server: SeleniumMCP | None = None) -> None:
        self._server = server

    def bind(self, server: SeleniumMCP) -> None:
        self._server = server

    def _bound(self) -> SeleniumMCP:
        if self._server is None:
            raise RuntimeError(f"{self.name} is bound to its server before serving")
        return self._server

    def health(self, section: BaseModel | None) -> GridHealth:
        server = self._bound()
        return GridHealth(
            grid=urls.public_url(server.actions.grid.url),
            workspaces=server.workspaces.kind,
        )

    async def ready(self, section: BaseModel | None) -> Readiness:
        # Read when called: a test swaps the Grid after the server is built.
        grid = self._bound().actions.grid

        def ask() -> tuple[bool, int]:
            # Briefly and once, as the telemetry gauge asks: kubed-mcp stops
            # waiting at its health built-in's 5 s, and a worker left behind on a
            # hung Grid would hold a thread for the default 30 s and its retry.
            # `session_count` takes no timeout and keeps the Grid's default.
            status = grid.status(timeout=SHOWN_TIMEOUT, retry=False)
            return _serving(status), grid.session_count()

        try:
            # In a thread: a Grid that has gone away blocks these synchronous
            # calls until they time out, and on the loop every request would
            # stall with them.
            serving, running = await asyncio.to_thread(ask)
        except Exception as exc:  # noqa: BLE001 - a probe answers, never raises
            return Readiness(
                status="failed", detail=urls.scrub(faults.message(exc), grid.url)
            )
        if not serving:
            return Readiness(status="failed", detail="the Grid has no node up")
        return Readiness(
            status="ok",
            detail=f"{running} browser{'s' if running != 1 else ''} on the Grid",
        )
