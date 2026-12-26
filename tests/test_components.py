"""What this server starts with kubed-mcp: the workspace store binds kubed-mcp's
Redis client at start and moves the old records there."""

import pytest
from kubed.mcp import load_config
from kubed.mcp.redis import Redis

from kubed.selenium_flow.components import GridComponent, WorkspaceStoreComponent
from kubed.selenium_flow.config import SECTIONS, ConfigError
from kubed.selenium_flow.server import SeleniumMCP, SeleniumQuickMCP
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


async def test_start_binds_the_temp_secrets_to_the_same_redis(monkeypatch):
    fake = FakeRedis()
    server = SeleniumMCP({**GRID, "store": {"engine": "redis"}})
    assert not server.temp_secrets.bound

    class Shared:
        def sync_client(self):
            return fake

    async def resolve(key):
        return Shared()

    monkeypatch.setattr(server.mcp, "resolve", resolve)
    component = WorkspaceStoreComponent(server)
    component.register(server.mcp, None)
    await component.start(None)
    assert server.temp_secrets.client is fake


async def test_start_keeps_an_injected_client(monkeypatch):
    fake = FakeRedis()
    server = SeleniumMCP({**GRID}, store=RedisStore(fake))
    monkeypatch.setattr(server.mcp, "resolve", pytest.fail)
    component = WorkspaceStoreComponent(server)
    component.register(server.mcp, None)
    await component.start(None)
    assert server.store.client is fake


async def test_start_binds_the_temp_secrets_to_an_injected_stores_client(monkeypatch):
    fake = FakeRedis()
    server = SeleniumMCP({**GRID, "store": {"engine": "redis"}}, store=RedisStore(fake))
    assert not server.temp_secrets.bound
    monkeypatch.setattr(server.mcp, "resolve", pytest.fail)
    component = WorkspaceStoreComponent(server)
    component.register(server.mcp, None)
    await component.start(None)
    assert server.temp_secrets.client is fake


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


def loaded_with(components, argv=("--grid-url", "http://grid.invalid:4444")):
    return load_config(
        sections=SECTIONS, components=components, argv=list(argv), environ={}
    )


def test_a_server_built_from_loaded_takes_its_config_and_binds_its_components():
    components = (WorkspaceStoreComponent(), GridComponent())
    loaded = loaded_with(components)
    server = SeleniumMCP(loaded=loaded, components=components)
    assert server.mcp.config is loaded.config
    assert components[0]._bound() is server
    assert components[1].health(None).workspaces == "memory"


@pytest.mark.parametrize("how", ["loaded", "config"])
def test_the_quickmcp_carries_the_server_it_serves(how):
    server = (
        SeleniumMCP(loaded=loaded_with(()), components=())
        if how == "loaded"
        else SeleniumMCP({"grid": {"url": "http://grid.invalid:4444"}})
    )
    assert isinstance(server.mcp, SeleniumQuickMCP) and server.mcp.selenium is server


@pytest.mark.parametrize("other", [{"config": {}}, {"argv": []}, {"environ": {}}])
def test_loaded_beside_config_argv_or_environ_is_a_type_error(other):
    with pytest.raises(TypeError):
        SeleniumMCP(loaded=loaded_with(()), **other)


async def test_an_unbound_component_says_so():
    with pytest.raises(
        RuntimeError, match=r"^grid is bound to its server before serving$"
    ):
        GridComponent().health(None)
    with pytest.raises(
        RuntimeError, match=r"^grid is bound to its server before serving$"
    ):
        await GridComponent().ready(None)
    with pytest.raises(
        RuntimeError, match=r"^workspaces is bound to its server before serving$"
    ):
        await WorkspaceStoreComponent().start(None)


def test_a_server_built_from_loaded_refuses_a_retired_variable_in_the_process(
    monkeypatch,
):
    monkeypatch.setenv("REDIS_URL", "redis://r.example.com")
    with pytest.raises(ConfigError, match=r"\(env REDIS_URL\)"):
        SeleniumMCP(loaded=loaded_with(()), components=())
