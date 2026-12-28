"""The MCP server: `create_app` builds it as a `QuickMCP`, which loads the config.

Only wiring. The behaviour is in ``core/actions.py``, the two surfaces in
``mcp/tools.py`` and ``routes.py``, so a new capability needs no change here.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from kubed.mcp import Component, LoadedConfig, QuickMCP
from kubed.mcp import auth as mcp_auth
from starlette.middleware import Middleware

from . import capture as capture_module
from . import routes, secrets, temp_secrets
from .bidi import Channels
from .capture.store import Capture
from .components import GridComponent, WorkspaceStoreComponent
from .config import (
    SECTIONS,
    ConfigError,
    config_file,
    describe,
    leaves,
    recording_dir,
    refusal,
    without_config_userinfo,
)
from .core import pointer, tabs
from .core.actions import Actions
from .core.browser import SHOWN_TIMEOUT, Grid
from .flows import api as flowapi
from .flows import store as flowstore
from .http import access_log, admin, files
from .http import auth as http_auth
from .http.access_log import RouteTemplates
from .http.admin import page as admin_page
from .http.slashes import RelativeSlashRedirects
from .http.tracing import RouteSpans
from .live import pages as pages_module
from .live.control import Controls
from .live.pages import Pages
from .live.tunnels import Tunnels
from .mcp import (
    apps,
    clients,
    completions,
    control,
    failures,
    instructions,
    libraries,
    resources,
    scrubbed,
    show,
    skill,
    tools,
)
from .monitor.events import LocalBus
from .monitor.monitor import Monitor
from .names import DISTRIBUTION, SERVER_NAME
from .principal import ADMIN_SUBJECT, NO_SUBJECT
from .recordings import collector as recording_collector
from .recordings import mounts
from .telemetry import Telemetry
from .workspace import config as workspace_config
from .workspace import locks
from .workspace import settings as workspace_settings
from .workspace import store as store_module
from .workspace.keepers import (
    ConfigKeeper,
    FilesKeeper,
    FlowsKeeper,
    Keepers,
    TempKeeper,
)
from .workspace.sessions import DEFAULT, key_of
from .workspace.store import WORKSPACE_NAMESPACE, WorkspaceStore
from .workspace.workspaces import Workspaces, acting

log = logging.getLogger(__name__)


class _BootLineWithoutUserinfo(logging.Filter):
    """kubed-mcp's `config:` boot line, its URLs' userinfo cut out.

    kubed-mcp logs every leaf not at its default on `kubed.mcp.config` as the
    lifespan enters. Since 0.10.2 it masks a URL's userinfo there, but not a W3C
    proxy's scheme-less `user:pass@host:port` in `session.capabilities`, nor
    `socksPassword`. So this stays, and strips both as the Settings tab does; on a
    URL kubed-mcp already masked, it cuts the `***@`.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
            if text.startswith("config: "):
                record.msg, record.args = without_config_userinfo(text), ()
        except Exception:  # noqa: BLE001 - a log line must never fail the boot
            pass
        return True


# Selenium logs every BiDi frame and command body at DEBUG, and site data's
# frames carry cookie values, which are never logged.
WIRE_LOGGERS = (
    "selenium.webdriver.remote.websocket_connection",
    "selenium.webdriver.remote.remote_connection",
)

# One instance, so a second server adds nothing: `Logger.addFilter`, under
# `Logs.filter`, skips a filter already there.
BOOT_LINE_FILTER = _BootLineWithoutUserinfo()


class SeleniumQuickMCP(QuickMCP):
    """The `QuickMCP` a `SeleniumMCP` serves through.

    It carries the server as `selenium`, so the `Cli`'s `serve`, handed only the
    `QuickMCP`, runs it.
    """

    selenium: SeleniumMCP


class SeleniumMCP:
    """A browser-automation MCP server backed by Selenium Grid.

    Every capability is an MCP tool and a JSON endpoint under ``/browser``, and
    both call the same functions.

    A browser lives on the Grid and the caller's workspace name leads back to
    it. The MCP transport session lives in this process's memory, and it holds
    what a client's `initialize` said (who it is, what it can do), so the server
    runs as one replica.
    """

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        loaded: LoadedConfig | None = None,
        components: Sequence[Component] | None = None,
        argv: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
        store: WorkspaceStore | None = None,
        pointers=None,
        telemetry: Telemetry | None = None,
    ):
        """Build the server, from a loaded config or by loading one.

        Three ways: from ``loaded``, the config the `Cli` already loaded, with
        the ``components`` it composed bound to this server; from ``argv`` and
        ``environ``, where kubed-mcp reads the file, the environment (the
        process's when ``environ`` is None) and the flags; or from ``config``
        alone, which is the whole of it and nothing else is read. ``loaded``
        stands alone.
        """
        if loaded is not None and (
            config is not None or argv is not None or environ is not None
        ):
            raise TypeError("loaded is the whole config: pass it alone")

        # These live on the server's event loop: the bus starts first, so
        # nothing is announced to a loop that is not there, and the monitor
        # before the collector, which asks it to watch what is still owed.
        # Defined before the `QuickMCP` it is handed to, it reads what is
        # built after it only when it runs.
        @asynccontextmanager
        async def lifespan(_server):
            controls, bus, monitor = self.controls, self.bus, self.monitor
            collector, tunnels, telemetry = self.collector, self.tunnels, self.telemetry
            scrubber = self.workspaces.scrubber
            controls.start()
            bus.start()
            await monitor.start()
            if collector is not None:
                await collector.start()
            try:
                yield {}
            finally:
                # The meter shuts down after this exits, and its last
                # collection must not wait on the Grid.
                if telemetry is not None:
                    telemetry.stop()
                # First, every read waiting on control is let go before
                # anything it waits on stops.
                controls.stop()
                if collector is not None:
                    await collector.stop()
                tunnels.stop()
                await monitor.stop()
                await bus.stop()
                scrubber.close()

        if loaded is not None:
            # The `Cli` loaded it and composed the components: they are bound
            # below, once this server exists.
            loading = {"loaded": loaded}
        else:
            # A server built in code reads no environment unless handed argv
            # or environ.
            loading = (
                {"config": config, "argv": list(argv or ()), "environ": environ}
                if argv is not None or environ is not None
                else {"config": config or {}}
            )
            loading["sections"] = SECTIONS
            # Handed this server before it has built what they read: each
            # reads it only when called, at start or on a probe. kubed-mcp's
            # sign-in is `/mcp`'s auth (AUTH-55).
            loading["components"] = [
                WorkspaceStoreComponent(self),
                GridComponent(self),
                mcp_auth.TokenAuth(),
                mcp_auth.OidcAuth(),
            ]
        try:
            # The name is the skill's namespace too: skill://<SERVER_NAME>/<skill>.
            self.mcp = SeleniumQuickMCP(
                SERVER_NAME,
                # kubed-mcp's `/health` reads the version off it, as `/info` does.
                distribution=DISTRIBUTION,
                **loading,
                instructions=instructions.instructions(),
                # kubed-mcp's delivery inputs in this server's spelling too:
                # Sf-Resources, Sf-Listed, Sf-Via, Sf-Resource-Prefix, Sf-Max and
                # Sf-Show, beside X-MCP-*, the Sf- name winning (DLV-16).
                header_prefix="Sf",
                lifespan=lifespan,
            )
        except ValueError as exc:
            # The config did not load: the message names each path and its
            # source, and never a value.
            raise ConfigError(str(exc)) from None
        if loaded is not None:
            for component in components or ():
                component.bind(self)
        self.mcp.selenium = self
        settings = self.settings = self.mcp.config
        # Held at INFO or the level the logger would otherwise have, if higher, for
        # every builder: under the `Cli` at once, built in code when `run()` sets
        # logging up. A logger `logging.levels` names is the operator's.
        for name in WIRE_LOGGERS:
            if name not in settings.logging.levels:
                self.mcp.logs.hold(name, "INFO")
        # On the logger, not a handler, so every builder of a server has it;
        # kubed-mcp logs the line as the lifespan enters.
        self.mcp.logs.filter("kubed.mcp.config", BOOT_LINE_FILTER)
        # Where each value came from, for the Settings tab.
        self.sources = self.mcp.config_sources
        # A default source means nothing set it, a blank value included.
        if (
            settings.store.engine == "memory"
            and self.sources["redis.host"].kind != "default"
        ):
            logging.getLogger(__name__).warning(
                "redis.host is set but store.engine is memory: workspaces are kept "
                "in this process; set STORE_ENGINE=redis to keep them in Redis"
            )
        # Checked here, where every server is built, so no config skips them,
        # and before anything is built: the flows move the data folder, and a
        # refused config must not. The retired variables are read from the
        # environment the config was loaded from: none for one given in code.
        if loaded is not None:
            environ_read = secrets.process_environ()
        elif environ is not None:
            environ_read = environ
        elif argv is not None:
            environ_read = secrets.process_environ()
        else:
            environ_read = {}
        problem = refusal(settings, environ_read)
        if problem:
            raise ConfigError(problem)
        self.grid = Grid(settings.grid.url)
        # Before the actions: the pointer store is derived from it.
        self.store = (
            store
            if store is not None
            else store_module.from_settings(
                settings.workspace,
                settings.store.engine,
                f"{self.mcp.store_prefix}:{WORKSPACE_NAMESPACE}",
                settings.session,
            )
        )
        # The pointers live on the workspace store's backend, derived from the
        # store itself: an injected Redis store beside a memory environment
        # would otherwise keep pointers process-local, and a glide on another
        # replica would start as a jump.
        self.actions = Actions(
            self.grid,
            pointers=pointers if pointers is not None else pointer.matching(self.store),
            tabs=tabs.matching(self.store),
        )
        # Applied under every open's own capabilities.
        self.actions.config_capabilities = dict(settings.session.capabilities)
        auth_token = (
            settings.auth.token.get_secret_value() if settings.auth.token else None
        )
        self.auth_token = auth_token
        # Where this whole server is mounted: "" for root.
        self.prefix = routes.mount(settings.server.route_prefix)
        self.mcp_path = f"{self.prefix}/mcp"
        # The server's public root, or "" when unset. Links carry the mount
        # themselves, so a base that ends in it has it cut, not doubled.
        base = (settings.server.public_base_url or "").strip().rstrip("/")
        if self.prefix and base.endswith(self.prefix):
            base = base[: -len(self.prefix)]
        # Saved flows, or None when no data directory was named (the default).
        # Built before the workspaces: recordings are filed into it. A
        # recording.dir nothing collects from is passed as no inbox, so it
        # cannot hide an old workspace from the move the boot asks for.
        self.flows = flowstore.from_settings(
            settings.data,
            recording_dir(settings) if settings.recording.enabled else None,
        )

        # Each workspace's own config, read from its folder. Its keepers (a
        # config, saved flows, files in Files) keep a workspace: its record's
        # lifetime is asked of them (WS-94).
        self.configs = workspace_config.Configs(
            self.flows,
            admin=base + self.prefix if base else "",
            # The load read a relative `file://` against the working directory.
            denied=workspace_config.server_credentials(
                self.mcp.config_references,
                leaves(),
                cwd=Path.cwd(),
                config_file=config_file(self.sources),
            ),
        )
        self.keepers = Keepers(
            [
                ConfigKeeper(self.configs),
                *(
                    [FlowsKeeper(self.flows), FilesKeeper(self.flows)]
                    if self.flows is not None
                    else []
                ),
            ]
        )
        # Temp secrets an admin typed in: kept only in the configured store,
        # so a bad key refuses the boot here, naming its source and never its
        # content. Built before the catalogue, whose temp kinds read it.
        try:
            self.temp_secrets = temp_secrets.from_settings(
                settings.secrets.temp,
                engine=settings.store.engine,
                prefix=f"{self.mcp.store_prefix}:secrets:",
                redis_auth=bool(
                    settings.redis.password
                    and settings.redis.password.get_secret_value()
                ),
                reference=self.mcp.config_references.get("secrets.temp.key"),
            )
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        self.keepers.add(TempKeeper(self.temp_secrets))
        self.store.keepers = self.keepers
        # A store that predates `retain` follows at its next write instead.
        self.temp_secrets.retained = getattr(self.store, "retain", lambda _ws: None)
        if self.flows is not None:
            # A store that predates `retain` follows at its next write instead.
            self.flows.retained = getattr(self.store, "retain", self.flows.retained)
            self.flows.global_filter = self.configs.global_filter

        # One bus and one monitor in this process. The monitor watches the
        # Grid's status listing, holds a BiDi socket only for a reason that
        # needs its events, and keeps a browser alive for `session.keep_alive`
        # after its last call. Built before the collector and the workspaces,
        # which tell it what they open, end and owe.
        self.bus = LocalBus()
        # The monitor's two sinks, built before it: captured console and
        # network events, and the pages a person reaches in the live view.
        self.capture = Capture(ttl=settings.capture.ttl)
        self.pages = Pages()
        self.monitor = Monitor(
            self.bus,
            listing=self.grid.listing,
            socket_url=self.grid.bidi_url,
            events_for={
                "capture": capture_module.EVENTS,
                "control": pages_module.EVENTS,
            },
            collectors_for={"capture": capture_module.COLLECTOR},
            sinks={"capture": self.capture, "control": self.pages},
            ping=self.grid.ping,
            keep_alive=settings.session.keep_alive,
        )
        self.pages.connection = self.monitor.connection
        # Control is granted once the calls before the request have had their
        # turn on the session's lock (polled, never waited on) and the pages
        # the person reaches are followed.
        self.controls = Controls(
            behind=locks.behind, monitor=self.monitor, pages=self.pages
        )
        # A browser ending closes its live viewers and releases its control.
        self.tunnels = Tunnels(self.controls)
        self.bus.subscribe("session.ended", self.tunnels.ended, name="live")
        # Site data's save and restore speak BiDi, reusing the monitor's
        # connection when it holds one.
        self.actions.channels = Channels(
            self.grid.bidi_url,
            held=self.monitor.connection,
            loop=lambda: self.monitor.loop,
        )
        # A save's spare tab never reaches a caller's console or network log.
        self.actions.hide = self.capture.hidden
        self.actions.capture = self.capture
        self.actions.control = self.controls

        # The Grid films, the operator delivers to the inbox, the collector
        # files. Built before the workspaces, which tell it about every
        # recorded browser; None when recording is off.
        self.collector = None
        if settings.recording.enabled:
            inbox = Path(recording_dir(settings))
            if not inbox.is_dir() or not os.access(inbox, os.R_OK | os.W_OK | os.X_OK):
                raise ConfigError(
                    f"recording.dir {inbox} must exist and be readable and writable "
                    "by this server: filing a recording moves it out"
                )
            self.collector = recording_collector.Collector(
                self.flows,
                inbox,
                monitor=self.monitor,
                wait=settings.recording.wait,
                polling=mounts.polling(settings.recording.watch, inbox),
                poll_ms=settings.recording.poll,
                settle=settings.recording.settle,
            )
            log.info(
                "recordings: on, inbox %s, %s",
                inbox,
                "polling" if self.collector.polling else "events",
            )
            collector_ended = self.collector.ended
            self.bus.subscribe(
                "session.ended",
                lambda event: collector_ended(event.session_id),
                name="recordings",
            )

        # The catalogue of secrets an agent may bind (names, never values). It
        # always exists, inactive when nothing is configured anywhere. Built
        # after the configs, whose `secrets.entries` its workspace kind maps,
        # and before the workspaces, whose every answer is checked for the
        # secrets in scope where it ran. A save naming a global secret is
        # refused through the configs' guard, so `workspace/` never imports it.
        self.secrets = secrets.from_settings(
            settings.secrets,
            config_file(self.sources),
            self.configs,
            temp=self.temp_secrets,
            references=self.mcp.config_references,
            connections=self.mcp.connections,
        )
        self.configs.guard = self.secrets.refuse_clash

        self.workspaces = Workspaces(
            self.actions,
            store=self.store,
            defaults=workspace_settings.from_settings(settings.session),
            recordings=self.collector,
            monitor=self.monitor,
            capture=self.capture,
            channels=self.actions.channels,
            control=self.controls,
            hints=self.flows.flows_here if self.flows is not None else None,
            catalogue=self.secrets,
            configs=self.configs,
            keepers=self.keepers,
            layout=self.flows,
            tags=self.flows.tags_in_use if self.flows is not None else None,
            # Who a moved record with no owner is held by (WS-90): whoever's
            # unnamed calls reached the old default.
            unnamed=(
                ADMIN_SUBJECT
                if settings.auth.token and settings.transport != "stdio"
                else NO_SUBJECT
            ),
        )
        # An injected Telemetry is used whatever `otel` says, so the tests
        # record without kubed-mcp starting an SDK.
        self.telemetry = (
            telemetry
            if telemetry is not None
            else Telemetry()
            if settings.telemetry.otel
            else None
        )
        if self.telemetry is not None:
            grid = self.grid
            self.workspaces.calls.telemetry = self.telemetry
            self.bus.subscribe(
                "call.finished", self.telemetry.call_finished, name="metrics"
            )
            self.telemetry.grid_gauge(
                lambda: grid.status(timeout=SHOWN_TIMEOUT, retry=False)
            )
        # Capture holds a page's events until the secrets in scope there are
        # in its masker. The catalogue is active on every server while temp
        # secrets are on, so it holds on every server.
        if self.secrets.active:
            self.capture.heard = self.workspaces.capture_heard
        # A browser that ended (quit, reaped, or found gone) takes its origin
        # and its secret forms with it.
        browser_ended = self.workspaces.browser_ended
        self.bus.subscribe(
            "session.ended",
            lambda event: browser_ended(event.workspace, event.session_id),
            name="secret-scope",
        )

        # The token turns on auth for both surfaces; without one the server is
        # open. `/mcp` is kubed-mcp's sign-in, a component; the admin door also
        # admits an admin-UI JWT when `oidc.client_id` is set.
        self.admin_door = http_auth.admin_door(settings)

        # Built above, because the routes and the workspaces hold it too; the
        # tools are handed it as `Inject[Actions]`.
        self.mcp.singleton(Actions, instance=self.actions)
        tools.register(self.mcp, self.workspaces, self.secrets)

        # The skill, the prompts a person picks (a failed run's hint names
        # one) and the agents, all from the plugin folder.
        self.plugin = self.mcp.add_plugin(skill.plugin_path())

        # Everything to read is a resource. flow://, secret://, workspace://
        # and session:// are kubed-mcp libraries, so behind a gateway prefix
        # their addresses read and are written prefixed. One step-schema cache serves `flow://schema`,
        # `save_flow` and the admin's YAML editor alike.
        schemas = flowapi.Schemas(self.mcp)
        # Before anything names the workspace to act on it: a workspace whose
        # config is refused answers nothing else. Before the first library,
        # whose completion kubed-mcp answers in a middleware of its own.
        self.mcp.add_middleware(clients.Refused(self.configs))
        flow_library = self.mcp.add_library(
            libraries.FlowLibrary(self.flows, schemas, self.workspaces)
        )
        self.mcp.add_library(libraries.SecretLibrary(self.secrets))
        # One way to list and read files, for every surface that serves one:
        # the libraries' Files and downloads, `show`, keep_file and the routes.
        self.file_sources = files.FileSources(
            self.actions,
            self.workspaces,
            self.flows,
            auth_token,
            base,
            mount=self.prefix,
            ttl=settings.link_ttl,
        )
        self.mcp.add_library(
            libraries.WorkspaceLibrary(self.workspaces, self.file_sources)
        )
        self.mcp.add_library(
            libraries.SessionLibrary(self.workspaces, self.file_sources)
        )
        # A client that cannot read resources gets kubed-mcp's list_resources
        # and read_resource (DLV-6), over the same URIs; a binary file read
        # there is pointed at the listing that holds its link.
        self.mcp.binary_pointer(resources.where_linked)
        completions.register(self.mcp, self.flows)

        if not admin_page.ui_built("admin"):
            log.info(
                "The admin UI is not built, so its URL shows a placeholder: "
                "run `npm --prefix ui run build`."
            )
        apps_enabled = settings.mcp.apps and apps.available()
        app_config = apps.config_for(base) if apps_enabled else None
        app_tools = files.register(self.mcp, self.file_sources)
        # A folder reads only as its index, so `show` draws one from its data.
        kept = {
            files.ROOT_URI: files.FILES,
            files.FOLDER_URI[files.SCREENSHOTS]: files.SCREENSHOTS,
            files.FOLDER_URI[files.RECORDINGS]: files.RECORDINGS,
            files.FOLDER_URI[files.DOWNLOADS]: files.DOWNLOADS,
        }
        app_tools |= show.register(
            self.mcp,
            app_config,
            self.workspaces,
            folders={
                flowapi.LIST_URI: flow_library.listing,
                **{
                    uri: functools.partial(self.file_sources.listing, which=which)
                    for uri, which in kept.items()
                },
                # A session's downloads, by name: `session://<name>/downloads`.
                files.NAMED_FOLDER: functools.partial(
                    self.file_sources.listing, which=files.DOWNLOADS
                ),
            },
        )
        # These three are called from inside an action, which cannot see the
        # caller, so they ask `clients.caller`. Wired here, where the store,
        # the token and the public base exist; the behaviour layer never holds
        # the key. `folder` has no default: a call that forgot it would land
        # in Files.
        self.actions.keep = lambda name, data, folder: files.keep_made(
            clients.caller().name,
            self.flows,
            name,
            data,
            auth_token,
            base,
            self.prefix,
            folder,
            ttl=settings.link_ttl,
        )

        # For `upload_file(file=...)`: a download is the session the call acts
        # in, or the one its URI names if the caller's subject holds it, the
        # rest the workspace's.
        def read_file(uri, workspace=None):
            caller = clients.caller()
            return files.read_file(
                self.actions,
                self.workspaces,
                self.flows,
                uri,
                workspace or caller.name,
                session=acting() or None,
                caller=caller,
            )

        self.actions.read_file = read_file
        # So one save reads every site's storage: the history of the session
        # the call acts in; outside one, the workspace's `default`, as a
        # caller with no principal reaches it (WS-82).
        self.actions.visited = lambda: self.workspaces.visited(
            acting() or key_of(clients.caller().name, DEFAULT)
        )
        # Every URL a caller names, judged by the sites lists of the workspace
        # the call acts in, as its config was when the call began (WS-102).
        self.actions.sites = lambda url: self.workspaces.judge(
            acting() or key_of(clients.caller().name, DEFAULT), url
        )
        # And what a tab list shows of a page they refuse.
        self.actions.off_sites = lambda url: self.workspaces.off_sites(
            acting() or key_of(clients.caller().name, DEFAULT), url
        )
        # And every page a result reads (WS-104).
        self.actions.readable = lambda url: self.workspaces.unread(
            acting() or key_of(clients.caller().name, DEFAULT), url
        )
        self.actions.bounded = lambda: (
            self.workspaces.sites_rule(
                acting() or key_of(clients.caller().name, DEFAULT)
            ).bounds
        )
        self.apps = (
            apps.register(self.mcp, self.actions, auth_token, base)
            if apps_enabled
            else set()
        )
        app_tools |= self.apps
        # Registered with no store too, so a caller is told flows are off
        # rather than finding the tools absent.
        flowapi.register(
            self.mcp,
            self.flows,
            self.workspaces,
            self.actions,
            auth_token,
            prefix=self.prefix,
            secrets_catalogue=self.secrets,
            schemas=schemas,
        )
        secrets.register(
            self.mcp,
            self.secrets,
            auth_token,
            prefix=self.prefix,
            configs=self.configs,
        )
        self.mcp.add_middleware(apps.HideApps(app_tools, apps_enabled))
        self.mcp.instructions(instructions.for_delivery)
        self.mcp.describe_resource_tools(list_resources=instructions.LIST_RESOURCES)
        # The first added is outermost, so a failed call's notice follows the
        # sentence `Explained` has already written.
        self.mcp.add_middleware(control.Notices(self.controls, self.workspaces))
        failures.install(self.mcp)
        # Inside `failures`, so a read that cannot be scrubbed answers the
        # fixed sentence and `Explained` passes it on as it is.
        scrubbed.install(self.mcp, self.workspaces)
        routes.register(
            self.mcp,
            self.actions,
            self.workspaces,
            auth_token,
            self.prefix,
            catalogue=self.secrets,
        )

        # Always on: the signed file route is the only way an image reaches
        # somewhere that cannot send a token.
        broadcast = admin.register(
            self.mcp,
            self.actions,
            auth_token,
            console_url=settings.grid.console_url,
            prefix=self.prefix,
            workspaces=self.workspaces,
            flow_store=self.flows,
            schemas=schemas,
            catalogue=self.secrets,
            temp=self.temp_secrets,
            settings_payload=lambda: describe(self.settings, self.sources),
            link_ttl=settings.link_ttl,
            frame_ancestors=settings.security.frame_ancestors,
            door=self.admin_door,
            oidc_page=admin_page.sign_in(settings.oidc),
            capture=self.capture,
            live=settings.live,
            tunnels=self.tunnels,
            monitor=self.monitor,
        )
        # A finished call marks the list for the next tick. Open admin pages
        # refresh at once on a filed recording, an opened or an ended session.
        if self.collector is not None:
            self.collector.on_filed = broadcast.poke
        self.bus.subscribe(
            ("session.opened", "session.ended"),
            lambda _event: broadcast.poke(),
            name="admin",
        )
        self.bus.subscribe(
            "call.finished", lambda _event: broadcast.mark(), name="admin-calls"
        )

    def run(self) -> None:
        """Serve as the settings say, blocking until the process is stopped.

        `QuickMCP.run` reads the transport off the config's top and the host
        and port off `server`, and uses the path and the middleware only over
        HTTP.
        """
        middleware = http_middleware()
        if self.settings.transport != "stdio":
            # The access log names each request by its route template, never
            # by its path; the route spans use the same templates.
            templates = access_log.quiet(
                self.mcp.server.http_app(path=self.mcp_path), self.mcp.logs
            )
            middleware = http_middleware(
                self.telemetry, templates=templates, prefix=self.prefix
            )
        self.mcp.run(path=self.mcp_path, middleware=middleware)


def create_app(
    config: Mapping[str, Any] | None = None,
    *,
    loaded: LoadedConfig | None = None,
    components: Sequence[Component] | None = None,
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    store: WorkspaceStore | None = None,
    pointers=None,
    telemetry: Telemetry | None = None,
) -> SeleniumMCP:
    """The server for ``config``, or for what ``argv`` and ``environ`` say: its
    `mcp` is the `QuickMCP` that serves it."""
    return SeleniumMCP(
        config,
        loaded=loaded,
        components=components,
        argv=argv,
        environ=environ,
        store=store,
        pointers=pointers,
        telemetry=telemetry,
    )


def http_middleware(
    telemetry: Telemetry | None = None,
    *,
    templates: RouteTemplates | None = None,
    prefix: str = "",
) -> list[Middleware]:
    """The ASGI middleware the HTTP app is served with.

    `RelativeSlashRedirects` alone, or with ``telemetry`` the `RouteSpans`
    first, so they see every answer, redirects included. ``templates`` is the
    access log's filter, which the spans ask per request; ``prefix`` is the
    route prefix whose probes and ``/mcp`` get no span.
    """
    if telemetry is None:
        return [Middleware(RelativeSlashRedirects)]
    if templates is None:
        raise ValueError("route spans need the access log's RouteTemplates")
    return [
        Middleware(
            RouteSpans,
            tracer=telemetry.tracer,
            templates=templates,
            prefix=prefix,
        ),
        Middleware(RelativeSlashRedirects),
    ]
