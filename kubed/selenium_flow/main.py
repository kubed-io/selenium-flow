"""Entry point: `selenium-flow` is a `kubed.mcp.Cli`, whose build is the server
this package builds."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence

from kubed.mcp import (
    Cli,
    Command,
    Component,
    LoadedConfig,
    QuickMCP,
    Refused,
    TelemetrySettings,
)
from kubed.mcp.cli import Invocation
from kubed.mcp.plugins import PluginError
from kubed.mcp.store import StoreUnavailable

from . import config
from .components import GridComponent, WorkspaceStoreComponent
from .config import SECTIONS
from .mcp import waiting
from .names import DISTRIBUTION
from .server import SeleniumQuickMCP, create_app
from .urls import without_userinfo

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


def configure_logging(
    level: str,
    format: str = logging.BASIC_FORMAT,
    levels: Iterable[str] = (),
) -> None:
    """The root handler at ``level``, writing ``format`` (`logging.format`),
    with Selenium's wire loggers held at the higher of INFO and the root's
    level, but for one named in ``levels`` (`logging.levels`), which kubed-mcp
    has already set to the level named there. Under the `Cli` the root is
    already set up, with `logging.format` and `logging.levels`, before the build
    calls this, so `basicConfig` does nothing and the format is the `Cli`'s.

    FastMCP's logger is kubed-mcp's, and left alone here: its setup takes off
    the Rich handlers FastMCP puts there at import, has it propagate and leaves
    its level to the root's or to `logging.levels`. FastMCP logs every tool's
    arguments at DEBUG (scripts, typed text, upload content), on a logger
    kubed-mcp holds at INFO, so DEBUG never opens it.
    """
    logging.basicConfig(level=level, format=format)
    # The root's level, not ``level``: basicConfig does nothing when the root
    # already has a handler.
    floor = max(logging.INFO, logging.getLogger().getEffectiveLevel())
    named = set(levels)
    for name in WIRE_LOGGERS:
        if name not in named:
            logging.getLogger(name).setLevel(floor)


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


def build(loaded: LoadedConfig, components: Sequence[Component]) -> QuickMCP:
    """The server built from ``loaded`` and bound to ``components``, after its
    boot line: what `serve` runs."""
    logs = loaded.config.logging
    configure_logging(logs.level, logs.format, logs.levels)
    try:
        server = create_app(loaded=loaded, components=components)
    except PluginError as exc:
        # A plugin/ folder kubed-mcp refuses: missing package data, a broken
        # manifest. Restarted until fixed beats started on something misread.
        raise Refused(str(exc)) from None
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
    # Every transport but stdio listens on an address: sse and
    # streamable-http are HTTP too.
    listening = settings.server
    if (
        not server.auth_token
        and settings.transport != "stdio"
        and not _loopback(listening.host)
    ):
        log.warning(
            "AUTH_TOKEN is not set: anyone who can reach %s:%s can drive every browser",
            listening.host,
            listening.port,
        )
    return server.mcp


def _store_unavailable(exc: BaseException) -> StoreUnavailable | None:
    """``exc``, or the first in its exception groups depth first, if it is a
    `StoreUnavailable`."""
    if isinstance(exc, StoreUnavailable):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for each in exc.exceptions:
            found = _store_unavailable(each)
            if found is not None:
                return found
    return None


def _serve(inv: Invocation) -> None:
    """Run the server `build` made, through `SeleniumMCP.run`: it mounts `/mcp`
    under the route prefix and adds the access log's templates and the route
    spans, which `QuickMCP.run` alone would not."""
    if not isinstance(inv.mcp, SeleniumQuickMCP):
        raise TypeError("serve runs the SeleniumQuickMCP build() returned")
    try:
        inv.mcp.selenium.run()
    except Exception as exc:
        # kubed-mcp pings the store as the lifespan enters: on HTTP FastMCP runs
        # it before uvicorn starts, so it comes out bare; on stdio, inside an
        # exception group. Its message names the host and port and no credential.
        found = _store_unavailable(exc)
        if found is None:
            raise
        raise Refused(str(found)) from None


def _check(inv: Invocation) -> None:
    """Refuse what the build refuses, then print the boot line. It builds
    nothing, so the data folder is neither read nor moved."""
    assert inv.loaded is not None
    problem = config.refusal(inv.loaded.config, inv.environ)
    if problem:
        raise config.ConfigError(problem)
    # kubed-mcp masks a URL's userinfo, not a proxy's: cut as `serve`'s line is.
    print(config.without_config_userinfo(inv.loaded._loaded.boot_line))


def cli(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    """The `selenium-flow` command: a `Cli` composed for this call, with
    components of its own. Nothing at module level here keeps them or the
    server they are bound to, and no two calls share either. The tasks component
    takes no server, so it is not bound: `build` is handed only `bound`."""
    bound = (WorkspaceStoreComponent(), GridComponent())
    return Cli(
        "selenium-flow",
        build=lambda loaded: build(loaded, bound),
        sections=SECTIONS,
        components=(*bound, waiting.tasks_component()),
        commands={
            "serve": Command(_serve, "build", "run the server (the default)"),
            "check": Command(
                _check,
                "load",
                "load and check the config, print its boot line and exit",
            ),
        },
        distribution=DISTRIBUTION,
    )(argv, environ)
