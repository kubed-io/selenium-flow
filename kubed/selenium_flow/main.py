"""Entry point: the config, loaded from file, env and args, into a running server."""

from __future__ import annotations

import logging
import weakref

from kubed.mcp import (
    Cli,
    Command,
    LoadedConfig,
    QuickMCP,
    Refused,
    TelemetrySettings,
)
from kubed.mcp.cli import Invocation
from kubed.mcp.plugins import PluginError

from . import config
from .health import GridHealth
from .server import SeleniumMCP, create_app
from .urls import without_userinfo
from .workspace.store import StoreUnavailable

log = logging.getLogger(__name__)


def _secrets_summary(catalogue) -> str:
    """"off", or how many directories and how many config entries feed it."""
    if catalogue is None:
        return "off"
    dirs = len(catalogue.sources)
    entries = len(catalogue.config.entries) if catalogue.config else 0
    return f"{dirs} dir{'s' if dirs != 1 else ''}, {entries} from config"


# Selenium logs every BiDi frame and command body at DEBUG, and site data's
# frames carry cookie values, which are never logged.
WIRE_LOGGERS = (
    "selenium.webdriver.remote.websocket_connection",
    "selenium.webdriver.remote.remote_connection",
)


def configure_logging(level: str) -> None:
    """The root handler at ``level``, with FastMCP's and Selenium's wire
    loggers held at the higher of INFO and the root's level.

    FastMCP configures its own logger at import: Rich handlers on stderr and no
    propagation. In a pod there is no TTY, so Rich wraps at 80 columns, and Loki
    stores each physical line as its own entry; ``QuickMCP.run()`` drops those
    handlers and has it propagate, on either transport. It logs every tool's
    arguments at DEBUG (scripts, typed text, upload content), so DEBUG never
    opens it, while WARNING still quiets it.
    """
    logging.basicConfig(level=level)
    # The root's level, not ``level``: basicConfig does nothing when the root
    # already has a handler.
    floor = max(logging.INFO, logging.getLogger().getEffectiveLevel())
    for name in WIRE_LOGGERS:
        logging.getLogger(name).setLevel(floor)
    logging.getLogger("fastmcp").setLevel(floor)


def _telemetry_summary(telemetry: TelemetrySettings) -> str:
    """The signals on, never the address: it may carry basic-auth userinfo."""
    on = []
    profiles = telemetry.profiles and telemetry.profiles.get_secret_value().strip()
    if profiles and (telemetry.profile_cpu or telemetry.profile_memory):
        on.append("profiles")
    if telemetry.otel:
        on.append("otel")
    return ", ".join(on) or "off"


def _loopback(host: str) -> bool:
    return host in ("localhost", "::1", "127.0.0.1")


# The probes' Grid part. One instance for the process: the `Cli` composes the
# config with it, and the server built from that config binds the Grid to it.
HEALTH = GridHealth()

# The `SeleniumMCP` each `QuickMCP` that `build` returned belongs to: the
# commands need the server, which the `Cli` knows only as its `QuickMCP`.
_SERVERS: weakref.WeakKeyDictionary[QuickMCP, SeleniumMCP] = weakref.WeakKeyDictionary()


def _announce(server: SeleniumMCP) -> None:
    """The boot line and the warnings a config can earn, logged once the server
    is built and before it runs."""
    settings = server.settings
    log.info(
        "config=%s grid=%s auth=%s oidc=%s workspaces=%s skill=%s flows=%s secrets=%s "
        "recordings=%s telemetry=%s",
        config.config_file(server.sources) or "none",
        without_userinfo(settings.grid.url),
        "on" if server.auth_token else "off",
        settings.oidc.issuer or "off",
        server.workspaces.kind,
        ", ".join(server.plugin.skills) or "none",
        server.flows.kind if server.flows else "off",
        _secrets_summary(server.secrets),
        "on" if server.collector else "off",
        _telemetry_summary(settings.telemetry),
    )
    if settings.oidc.issuer and not settings.oidc.roles:
        log.warning(
            "oidc.roles is empty: any token from %s for %s gets in",
            settings.oidc.issuer,
            settings.oidc.audience,
        )
    serving = settings.serving
    if (
        not server.auth_token
        and serving.transport == "http"
        and not _loopback(serving.host)
    ):
        log.warning(
            "AUTH_TOKEN is not set: anyone who can reach %s:%s can drive every browser",
            serving.host,
            serving.port,
        )


def build(loaded: LoadedConfig) -> QuickMCP:
    """The server for a loaded config, announced.

    Restarted until fixed beats started on something misread: a store or a
    plugin/ folder the server refuses is a `Refused`, which `Cli` prints as one
    line and exits 1 on. (A `ConfigError` is `Cli`'s own, exit 2.)
    """
    # Once the config loads and before the rest is built, so the build's own
    # lines reach the log.
    configure_logging(loaded.config.logging.level)
    try:
        server = create_app(loaded=loaded, health=HEALTH)
    except (StoreUnavailable, PluginError) as exc:
        raise Refused(str(exc)) from None
    _SERVERS[server.mcp] = server
    _announce(server)
    return server.mcp


def _serve(invocation: Invocation) -> None:
    """`serve`: `SeleniumMCP.run`, which gives the HTTP app its path and middleware."""
    assert invocation.mcp is not None
    _SERVERS[invocation.mcp].run()


def _check(invocation: Invocation) -> None:
    """`check`: the boot line, with the userinfo of its URLs cut out as the log's
    is (the built-in prints it whole)."""
    assert invocation.loaded is not None
    print(config.without_config_userinfo(invocation.loaded._loaded.boot_line))


cli = Cli(
    "selenium-flow",
    build=build,
    sections=config.SECTIONS,
    components=[HEALTH],
    commands={
        "serve": Command(_serve, "build", "run the server (the default)"),
        "check": Command(
            _check, "load", "load the config, print its boot line and exit"
        ),
    },
)
