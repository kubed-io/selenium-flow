"""The sections registered with kubed-mcp: server's names and defaults, the root's
keys, and kubed-mcp's own sections beside this server's."""

import re

import kubed.mcp
import pytest
from kubed.mcp import Source

from kubed.selenium_flow.config import SECTION_CLASSES, ServerSettings

from .conftest import configured, loaded

pytestmark = pytest.mark.unit


def test_the_server_section_keeps_this_server_s_defaults():
    cfg = configured()
    server = cfg.server
    assert isinstance(server, ServerSettings)
    assert (cfg.transport, server.host, server.port, cfg.logging.level) == (
        "stdio",
        "0.0.0.0",
        8000,
        "INFO",
    )
    assert (server.route_prefix, server.public_base_url) == ("/", None)


def test_server_keeps_its_names():
    cfg, sources = loaded(
        ["--port", "9000"],
        {"HOST": "127.0.0.1", "TRANSPORT": "stdio", "LOG_LEVEL": "debug"},
    )
    assert (cfg.transport, cfg.server.host, cfg.server.port, cfg.logging.level) == (
        "stdio",
        "127.0.0.1",
        9000,
        "DEBUG",
    )
    assert sources["server.port"] == Source("arg", "--port")
    assert sources["server.host"] == Source("env", "HOST")


@pytest.mark.parametrize("transport", ["http", "sse", "streamable-http", "stdio"])
def test_every_transport_kubed_mcp_serves_loads(transport):
    cfg, sources = loaded(environ={"TRANSPORT": transport})
    assert cfg.transport == transport
    assert sources["transport"] == Source("env", "TRANSPORT")


@pytest.mark.parametrize(
    "environ, where",
    [
        ({"TRANSPORT": "ws"}, "transport (env TRANSPORT)"),
        ({"PORT": "0"}, "server.port (env PORT)"),
    ],
)
def test_server_refuses_what_this_server_does_not_offer(environ, where):
    with pytest.raises(ValueError, match=re.escape(where)):
        loaded(environ=environ)


@pytest.mark.parametrize(
    "key", ["host", "port", "log_level", "route_prefix", "public_base_url"]
)
def test_a_top_level_server_key_in_the_file_is_refused_naming_it(tmp_path, key):
    path = tmp_path / "c.yaml"
    path.write_text(f"{key}: x\n")
    with pytest.raises(
        ValueError,
        match=re.escape(f"{key} (file {path}): Extra inputs are not permitted"),
    ):
        loaded(["--config-file", str(path)])


def test_the_transport_is_read_at_the_top_of_the_file(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("transport: http\n")
    cfg, sources = loaded(["--config-file", str(path)])
    assert cfg.transport == "http"
    assert sources["transport"] == Source("file", str(path))


def test_the_mount_and_the_public_base_keep_their_names_under_server():
    cfg, sources = loaded(
        environ={
            "ROUTE_PREFIX": "/flow",
            "LINK_TTL": "120",
            "PUBLIC_BASE_URL": "https://flow.example.com",
        }
    )
    assert (cfg.server.route_prefix, cfg.link_ttl, cfg.server.public_base_url) == (
        "/flow",
        120,
        "https://flow.example.com",
    )
    assert sources["server.route_prefix"] == Source("env", "ROUTE_PREFIX")
    assert sources["link_ttl"] == Source("env", "LINK_TTL")


def test_every_section_is_registered_under_its_key():
    cfg = configured()
    assert list(SECTION_CLASSES) == [
        "server",
        "auth",
        "oidc",
        "grid",
        "workspace",
        "store",
        "redis",
        "session",
        "data",
        "recording",
        "capture",
        "live",
        "secrets",
        "mcp",
        "security",
        "logging",
        "telemetry",
        "delivery",
    ]
    for key, cls in SECTION_CLASSES.items():
        assert isinstance(getattr(cfg, key), cls), key
    assert SECTION_CLASSES["store"] is kubed.mcp.StoreSettings
    assert SECTION_CLASSES["redis"] is kubed.mcp.RedisSettings
    assert issubclass(SECTION_CLASSES["logging"], kubed.mcp.LoggingSettings)
    assert (
        SECTION_CLASSES["logging"].model_fields["format"].default
        == "%(levelname)s:%(name)s:%(message)s"
    )
    assert SECTION_CLASSES["telemetry"] is kubed.mcp.TelemetrySettings
    assert SECTION_CLASSES["delivery"] is kubed.mcp.DeliverySettings
