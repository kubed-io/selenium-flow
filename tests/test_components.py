"""What this server starts with kubed-mcp: the workspace store binds kubed-mcp's
Redis client at start and moves the old records there."""

import pytest
from kubed.mcp.redis import Redis

from kubed.selenium_flow.components import WorkspaceStoreComponent
from kubed.selenium_flow.server import SeleniumMCP
from kubed.selenium_flow.workspace.store import RedisStore

from .fakes import FakeRedis, old, raw

pytestmark = pytest.mark.unit

GRID = {"grid": {"url": "http://grid.invalid:4444"}}


async def test_start_binds_the_shared_redis_and_moves_old_records(monkeypatch):
    fake = FakeRedis()
    old(fake, "shop")
    server = SeleniumMCP({**GRID, "store": {"engine": "redis"}})
    assert server.store.kind == "redis" and not server.store.bound

    class Shared:
        def sync_client(self):
            return fake

    async def resolve(key):
        assert key is Redis
        return Shared()

    monkeypatch.setattr(server.mcp, "resolve", resolve)
    component = WorkspaceStoreComponent(server)
    component.register(server.mcp, None)
    await component.start(None)
    assert server.store.client is fake
    assert raw(fake, "shop")["sessions"] == ["default", "tester", "sub-b"]


async def test_start_keeps_an_injected_client(monkeypatch):
    fake = FakeRedis()
    server = SeleniumMCP({**GRID}, store=RedisStore(fake))
    monkeypatch.setattr(server.mcp, "resolve", pytest.fail)
    component = WorkspaceStoreComponent(server)
    component.register(server.mcp, None)
    await component.start(None)
    assert server.store.client is fake


def test_the_store_prefix_is_kubed_mcps_with_the_workspace_namespace():
    assert (
        SeleniumMCP({**GRID, "store": {"engine": "redis"}}).store.prefix
        == "selenium-flow:workspace:"
    )
    assert (
        SeleniumMCP({**GRID, "store": {"engine": "redis", "prefix": "sf"}}).store.prefix
        == "sf:workspace:"
    )
    assert SeleniumMCP({**GRID}).store.kind == "memory"
