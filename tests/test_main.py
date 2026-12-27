"""The boot: what the `selenium-flow` command, `main.cli`, does between a
config and a listening server, and its other commands.

Run in-process. The one thing stubbed is the socket: FastMCP 4 serves through
`uvicorn.Server(config).serve()` rather than `uvicorn.run`, so that is what is
replaced, and it records where the server was told to listen. Everything
before it — the loader, the logging setup, the server's own construction — is
the real thing.
"""

import io
import json
import logging
import subprocess
import sys
from importlib.metadata import version

import pytest
import uvicorn
from _pytest.logging import LogCaptureHandler
from kubed.mcp.auth import OidcAuth, TokenAuth
from kubed.mcp.logs import LOGS

from kubed.selenium_flow import config as config_module
from kubed.selenium_flow import main as main_module
from kubed.selenium_flow import server as server_module
from kubed.selenium_flow.components import GridComponent, WorkspaceStoreComponent
from kubed.selenium_flow.http import access_log
from kubed.selenium_flow.names import DISTRIBUTION
from kubed.selenium_flow.server import WIRE_LOGGERS

from .fakes import patch_os
from .test_config_wiring import CREDENTIALED

pytestmark = pytest.mark.unit


@pytest.fixture
def listened(monkeypatch, fastmcp_logger, levels, cli_logs):
    """Boot without listening: ``listened`` is a list of (host, port) the server
    was told to serve on, empty if the boot never got that far. It also puts the
    ``fastmcp`` logger back, and the root's level, which ``QuickMCP.run()`` sets
    to ``logging.level``."""
    served = []

    async def serve(self, sockets=None):
        served.append((self.config.host, self.config.port))

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    return served


@pytest.fixture
def levels(cli_logs):
    """Put every logger level a boot may touch back where it was."""
    names = ["", *WIRE_LOGGERS]
    saved = {name: logging.getLogger(name).level for name in names}
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


@pytest.fixture
def fastmcp_logger():
    """Put the ``fastmcp`` logger's handlers, propagation and level back."""
    logger = logging.getLogger("fastmcp")
    handlers, propagate, level = list(logger.handlers), logger.propagate, logger.level
    yield logger
    logger.handlers[:] = handlers
    logger.propagate = propagate
    logger.setLevel(level)


def config(tmp_path, text=""):
    """The flags naming a config file holding ``text``, served over HTTP unless
    it names a transport: kubed-mcp's own default is stdio."""
    if not text.startswith("transport:"):
        text = "transport: http\n" + text
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return ["--config-file", str(path)]


def test_a_boot_leaves_the_fastmcp_logger_as_it_found_it(request):
    """Under random order a boot can run before the nbf refusal check in
    ``test_auth.py``, which attaches a handler to ``fastmcp``. A boot that left
    that logger propagating logged the record twice there. The child pins the
    order: a booting test, then the check."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "-q",
            "tests/test_main.py::test_oidc_without_roles_warns",
            "tests/test_auth.py::test_our_refusals_are_logged_with_the_subject[not-yet-valid]",
        ],
        cwd=request.config.rootpath,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, (done.returncode, done.stdout[-2000:])


def test_a_config_key_the_server_does_not_know_stops_the_boot(
    tmp_path, capsys, listened
):
    """Restarted until fixed beats started on something misread: the key is in
    the exit message, the exit is not a clean one, and nothing listened."""
    code = main_module.cli(config(tmp_path, "grid:\n  url: http://g:4444\nbanana: 1\n"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: ")
    assert "banana" in err
    assert listened == []


def test_the_cli_sets_logging_up_before_the_build_holds_the_wire_loggers(
    tmp_path, listened, monkeypatch
):
    """By order: the `Cli`'s setup, then the server's holds, then the rest of the build."""
    seen = []
    setup = LOGS._setup  # cli_logs' wrapper
    monkeypatch.setattr(
        LOGS, "_setup", lambda *a, **k: seen.append(("cli",)) or setup(*a, **k)
    )
    hold = LOGS.hold
    monkeypatch.setattr(
        LOGS,
        "hold",
        lambda name, *a, **k: seen.append(("hold", name)) or hold(name, *a, **k),
    )
    real = server_module.secrets.from_settings
    monkeypatch.setattr(
        server_module.secrets,
        "from_settings",
        lambda *a, **k: seen.append(("secrets",)) or real(*a, **k),
    )
    assert main_module.cli(config(tmp_path, "logging:\n  level: debug\n")) == 0
    mine = [e for e in seen if e[0] != "hold" or e[1] in WIRE_LOGGERS]
    assert mine[:4] == [
        ("cli",),
        *(("hold", name) for name in WIRE_LOGGERS),
        ("secrets",),
    ]
    assert not hasattr(main_module, "configure_logging")


def test_log_level_warning_puts_the_wire_loggers_at_warning(
    tmp_path, listened, levels, monkeypatch
):
    """The hold is a floor, never a ceiling: a quiet root keeps them quiet."""
    for name in WIRE_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.delenv("LOG_LEVELS", raising=False)
    assert main_module.cli(config(tmp_path)) == 0
    for name in WIRE_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING, name


def test_a_server_built_in_code_holds_the_wire_loggers_when_it_runs(listened, levels):
    """No `Cli`: `run()` sets logging up, and the server's holds apply then."""
    server = server_module.SeleniumMCP(
        {
            "transport": "http",
            "grid": {"url": "http://grid.invalid:4444"},
            "logging": {"level": "DEBUG"},
        }
    )
    logging.getLogger().setLevel(logging.DEBUG)
    for name in WIRE_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    server.run()
    for name in WIRE_LOGGERS:
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG), name


def test_a_hold_from_an_earlier_test_does_not_reach_a_later_boot(request):
    """A hold lasts for the process. A test that builds a server in code, then a
    boot that names a wire logger at DEBUG: the child pins that order. The first
    node builds its server in a module-scoped fixture, which sets up before any
    function-scoped fixture."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "-q",
            "tests/test_routes.py::test_every_endpoint_is_mounted",
            "tests/test_config_wiring.py::test_the_boot_line_filter_is_installed_once_and_touches_nothing_else",
            "tests/test_main.py::test_log_levels_sets_fastmcp_and_a_wire_logger_to_the_level_it_names",
        ],
        cwd=request.config.rootpath,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, (done.returncode, done.stdout[-2000:])


def test_a_load_error_exits_naming_it_and_never_the_value(
    tmp_path, capsys, listened, monkeypatch
):
    monkeypatch.setenv("PORT", "hunter2")
    monkeypatch.setenv("REDIS_PASSWORD", "hunter2")
    assert main_module.cli(config(tmp_path)) == 2
    text = capsys.readouterr().err
    assert text.startswith("selenium-flow: the config did not load:\n")
    assert "server.port (env PORT)" in text and "hunter2" not in text
    assert listened == []


def test_openapi_at_the_root_exits_in_one_line(tmp_path, capsys, listened, monkeypatch):
    monkeypatch.setenv("OPENAPI", "true")
    monkeypatch.setenv("ROUTE_PREFIX", "/")
    # A refusal is a config error under the Cli: exit 2, one line.
    assert main_module.cli(config(tmp_path)) == 2
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: server.openapi is on with no ")
    assert err.count("\n") == 1
    assert "Traceback" not in err
    assert listened == []


@pytest.mark.parametrize("raised", ["bare", "grouped"])
def test_an_unreachable_store_exits_in_one_line_not_a_traceback(
    tmp_path, capsys, listened, monkeypatch, raised
):
    """kubed-mcp pings the store as the lifespan enters. On HTTP FastMCP runs it
    before uvicorn starts, so the failure comes out of `run()` bare; on stdio it
    comes inside an exception group."""
    from kubed.mcp.store import StoreUnavailable

    reason = "the store at r.example.com:6379 can't be reached: ConnectionError"

    def run(self):
        if raised == "bare":
            raise StoreUnavailable(reason)
        raise ExceptionGroup("lifespan", [StoreUnavailable(reason)])

    monkeypatch.setattr(server_module.SeleniumMCP, "run", run)
    assert main_module.cli(config(tmp_path)) == 1
    err = capsys.readouterr().err
    assert err == f"selenium-flow: {reason}\n"
    assert "Traceback" not in err


def test_an_unknown_flag_stops_the_boot(capsys, listened):
    assert main_module.cli(["--bogus", "1"]) == 2
    assert "no item takes this flag" in capsys.readouterr().err
    assert listened == []


def test_the_transport_is_read_at_the_top_of_the_file(tmp_path, listened):
    assert main_module.cli(config(tmp_path, "transport: sse\n")) == 0
    assert listened == [("0.0.0.0", 8000)]


@pytest.mark.parametrize(
    "text, shown", [("grid:\n  url: http://g:4444\n", "path"), (None, "none")]
)
def test_the_boot_line_names_the_file_or_none(tmp_path, listened, caplog, text, shown):
    caplog.set_level(logging.INFO, logger="kubed.selenium_flow.main")
    assert (
        main_module.cli(
            config(tmp_path, text) if text is not None else ["--transport", "http"]
        )
        == 0
    )
    [line] = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("config=")
    ]
    expected = str(tmp_path / "config.yaml") if shown == "path" else "none"
    assert line.startswith(f"config={expected} ")


def booted_on_a_bare_root(argv):
    """The root handlers ``cli(argv)`` leaves on a root that had none, as in a
    fresh process, but for ``caplog``'s, which ``cli_logs`` puts back; pytest's
    own handlers go back afterwards."""
    root = logging.getLogger()
    kept = root.handlers[:]
    root.handlers.clear()
    try:
        assert main_module.cli(argv) == 0
        return [h for h in root.handlers if not isinstance(h, LogCaptureHandler)]
    finally:
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        root.handlers.extend(kept)


def test_log_format_sets_the_root_handler_s_format(tmp_path, listened, levels):
    [handler] = booted_on_a_bare_root(
        config(tmp_path, "logging:\n  format: '%(name)s|%(message)s'\n")
    )
    assert handler.formatter._fmt == "%(name)s|%(message)s"


def test_log_format_from_the_environment_sets_it_too(
    tmp_path, listened, levels, monkeypatch
):
    monkeypatch.setenv("LOG_FORMAT", "%(levelname)s %(message)s")
    [handler] = booted_on_a_bare_root(config(tmp_path))
    assert handler.formatter._fmt == "%(levelname)s %(message)s"


def test_the_default_log_line_is_level_logger_message(tmp_path, listened, levels):
    [handler] = booted_on_a_bare_root(config(tmp_path))
    record = logging.LogRecord(
        "kubed.example", logging.WARNING, __file__, 1, "hello", None, None
    )
    assert handler.format(record) == "WARNING:kubed.example:hello"


def test_selenium_wire_loggers_are_held_at_info_whatever_log_level_says(
    tmp_path, listened, levels
):
    """DEBUG there logs every BiDi frame, and site data's frames carry cookie
    values."""
    for name in WIRE_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    assert main_module.cli(config(tmp_path, "logging:\n  level: DEBUG\n")) == 0
    for name in WIRE_LOGGERS:
        assert logging.getLogger(name).level == logging.INFO, name


def test_fastmcp_logs_through_the_root_handler_at_info_or_the_root_level(
    tmp_path, listened, fastmcp_logger, levels
):
    """FastMCP's own Rich handlers would wrap every line at 80 columns, and
    LOG_LEVEL=WARNING still quiets it. The handlers go in ``QuickMCP.run()``,
    which ``cli`` reaches here."""
    logging.getLogger().setLevel(logging.WARNING)
    assert main_module.cli(config(tmp_path, "logging:\n  level: WARNING\n")) == 0
    assert fastmcp_logger.handlers == []
    assert fastmcp_logger.propagate is True
    # kubed-mcp's logging setup leaves the level to the root's.
    assert fastmcp_logger.getEffectiveLevel() == logging.WARNING


def test_fastmcp_is_never_opened_below_info_whatever_log_level_says(
    tmp_path, listened, fastmcp_logger, levels
):
    """FastMCP logs every tool's arguments at DEBUG: scripts, typed text."""
    logging.getLogger().setLevel(logging.DEBUG)
    assert main_module.cli(config(tmp_path, "logging:\n  level: DEBUG\n")) == 0
    ops = logging.getLogger("fastmcp.server.mixins.mcp_operations")
    assert not ops.isEnabledFor(logging.DEBUG)


def test_log_levels_sets_fastmcp_and_a_wire_logger_to_the_level_it_names(
    tmp_path, listened, fastmcp_logger, levels, monkeypatch
):
    """`logging.levels` is the operator's word on a logger: FastMCP's and a
    wire logger named there take its level, DEBUG included."""
    wire = "selenium.webdriver.remote.remote_connection"
    monkeypatch.setenv("LOG_LEVELS", json.dumps({"fastmcp": "ERROR", wire: "DEBUG"}))
    assert main_module.cli(config(tmp_path)) == 0
    assert fastmcp_logger.getEffectiveLevel() == logging.ERROR
    assert logging.getLogger(wire).getEffectiveLevel() == logging.DEBUG


def test_log_level_debug_opens_fastmcp_and_not_the_wire_loggers(
    tmp_path, listened, fastmcp_logger, levels, monkeypatch
):
    """FastMCP's logger follows the root; its argument logger stays held at
    INFO by kubed-mcp, and Selenium's wire loggers by this server."""
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.delenv("LOG_LEVELS", raising=False)
    assert main_module.cli(config(tmp_path)) == 0
    assert fastmcp_logger.isEnabledFor(logging.DEBUG)
    for name in WIRE_LOGGERS:
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG), name


def test_each_boot_builds_its_own_components(tmp_path, listened, monkeypatch):
    """Nothing outlives a build: a second boot is handed components of its own,
    bound to its own server, and none reaches the first."""
    built = []
    real = main_module.create_app

    def create_app(**kw):
        server = real(**kw)
        built.append((server, tuple(kw["components"])))
        return server

    monkeypatch.setattr(main_module, "create_app", create_app)
    assert main_module.cli(config(tmp_path)) == 0
    assert main_module.cli(config(tmp_path)) == 0
    [(first, mine), (second, theirs)] = built
    assert not {id(c) for c in mine} & {id(c) for c in theirs}
    assert all(c._bound() is first for c in mine)
    assert all(c._bound() is second for c in theirs)


def test_cli_composes_the_store_and_the_grid_and_no_tasks(monkeypatch):
    seen = {}

    class Recorded:
        def __init__(self, prog, **kwargs):
            seen.update(kwargs)

        def __call__(self, argv, environ):
            return 0

    monkeypatch.setattr(main_module, "Cli", Recorded)
    assert main_module.cli([]) == 0
    assert [type(c) for c in seen["components"]] == [
        WorkspaceStoreComponent,
        GridComponent,
        TokenAuth,
        OidcAuth,
    ]


def test_a_long_tool_error_is_one_line_in_the_log(tmp_path, listened, fastmcp_logger):
    """Loki stores each physical line as its own entry, so a wrapped error
    cannot be found by its text."""
    assert main_module.cli(config(tmp_path)) == 0
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        message = "Error calling tool 'x': " + "y" * 200
        logging.getLogger("fastmcp.server.server").warning(message)
    finally:
        root.removeHandler(handler)
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    assert message in lines[0]


def test_a_server_booted_without_a_token_says_auth_is_off(tmp_path, listened, caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path)) == 0
    assert "auth=off" in caplog.text
    assert "auth=on" not in caplog.text


def test_a_server_booted_with_a_token_says_auth_is_on(tmp_path, listened, caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, "auth:\n  token: s3cret\n")) == 0
    assert "auth=on" in caplog.text
    assert "s3cret" not in caplog.text, "the log line names the state, not the token"


OIDC = """auth:
  token: s3cret
oidc:
  issuer: https://auth.example.com/realms/example
  audience: https://mcp.example.com
  jwks_uri: https://auth.example.com/realms/example/certs
"""


def test_the_boot_line_says_oidc_is_off(tmp_path, listened, caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path)) == 0
    assert "oidc=off" in caplog.text


def test_the_boot_line_names_the_oidc_issuer(tmp_path, listened, caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, OIDC + "  roles: [mcp]\n")) == 0
    assert "oidc=https://auth.example.com/realms/example" in caplog.text
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_oidc_without_roles_warns(tmp_path, listened, caplog):
    """No roles: every token from the issuer for the audience gets in."""
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, OIDC)) == 0
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "oidc.roles" in warned[0]


def test_the_server_listens_where_the_config_says(tmp_path, listened):
    assert (
        main_module.cli(config(tmp_path, "server:\n  host: 127.0.0.1\n  port: 8123\n"))
        == 0
    )
    assert listened == [("127.0.0.1", 8123)]


def test_a_tokenless_server_on_a_reachable_address_warns_loudly(
    tmp_path, listened, caplog
):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert (
            main_module.cli(
                config(tmp_path, "server:\n  host: 10.1.2.3\n  port: 8123\n")
            )
            == 0
        )
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warned] == [
        "AUTH_TOKEN is not set: anyone who can reach 10.1.2.3:8123 can drive every browser"
    ]
    assert "auth=off" in caplog.text


@pytest.mark.parametrize("transport", ["http", "sse", "streamable-http"])
def test_an_open_server_is_warned_of_on_every_http_transport(
    tmp_path, listened, caplog, transport
):
    """`sse` and `streamable-http` are HTTP too: only stdio has no address."""
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert (
            main_module.cli(
                config(tmp_path, f"transport: {transport}\nserver:\n  host: 10.1.2.3\n")
            )
            == 0
        )
    assert "AUTH_TOKEN is not set" in caplog.text


@pytest.mark.parametrize("host", ["127.example.com", "127.0.0.2.nip.io"])
def test_a_host_that_only_starts_with_127_is_not_loopback(
    tmp_path, listened, caplog, host
):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, f"server:\n  host: {host}\n")) == 0
    assert [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_a_tokenless_loopback_server_does_not_warn(tmp_path, listened, caplog, host):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, f"server:\n  host: '{host}'\n")) == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_a_token_silences_the_warning(tmp_path, listened, caplog):
    with caplog.at_level(logging.INFO, logger="kubed.selenium_flow.main"):
        assert main_module.cli(config(tmp_path, "auth:\n  token: s3cret\n")) == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def access_line(path):
    """What uvicorn's access log says for a GET of ``path``, once filtered."""
    access = logging.getLogger("uvicorn.access")
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", path, "1.1", 200),
        None,
    )
    assert all(f.filter(record) for f in access.filters)
    return record.getMessage()


def test_the_access_log_drops_the_query_string_and_keeps_the_rest(tmp_path, listened):
    assert main_module.cli(config(tmp_path)) == 0
    assert main_module.cli(config(tmp_path)) == 0  # once, however often it boots
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, access_log.RouteTemplates) for f in access.filters) == 1
    line = access_line("/files/abc/x.png?workspace=s3cr3t&exp=1&sig=abc")
    assert line == '1.2.3.4:5 - "GET /files/{session_id}/{name} HTTP/1.1" 200'
    assert "workspace=" not in line and "sig=" not in line


SOCKET_LINK = "/flow/admin/workspaces/s3cr3t/live/socket?exp=1&sig=abc&by=drk"
SOCKET_ROUTE = "/flow/admin/workspaces/{key}/live/socket"
WEBSOCKET_LINES = [
    ('%s - "WebSocket %s" [accepted]', ("10.0.0.1:5000", SOCKET_LINK), "[accepted]"),
    ('%s - "WebSocket %s" 403', ("10.0.0.1:5000", SOCKET_LINK), "403"),
    ('%s - "WebSocket %s" %d', ("10.0.0.1:5000", SOCKET_LINK, 404), "404"),
]


def error_line(msg, args, logger="uvicorn.error"):
    record = logging.LogRecord(logger, logging.INFO, __file__, 1, msg, args, None)
    assert all(f.filter(record) for f in logging.getLogger(logger).filters)
    return record.getMessage()


@pytest.mark.parametrize(("msg", "args", "tail"), WEBSOCKET_LINES)
def test_uvicorn_s_websocket_line_names_the_route_not_the_link(
    tmp_path, listened, msg, args, tail
):
    """The live socket's path carries the workspace and its query a signature."""
    assert main_module.cli(config(tmp_path, "server:\n  route_prefix: /flow\n")) == 0
    line = error_line(msg, args)
    assert line == f'10.0.0.1:5000 - "WebSocket {SOCKET_ROUTE}" {tail}'
    for leak in ("?", "sig", "exp", "by=", "s3cr3t"):
        assert leak not in line


def test_no_other_uvicorn_error_record_is_altered(tmp_path, listened):
    assert main_module.cli(config(tmp_path)) == 0
    assert (
        error_line("Started server process [%d]", (7,)) == "Started server process [7]"
    )
    assert error_line("a %s b %s c %s", ("x", "/y?z=1", "w")) == "a x b /y?z=1 c w"


def test_the_one_filter_serves_both_loggers_however_often_it_boots(tmp_path, listened):
    assert main_module.cli(config(tmp_path)) == 0
    assert main_module.cli(config(tmp_path)) == 0
    mine = [
        [
            f
            for f in logging.getLogger(name).filters
            if isinstance(f, access_log.RouteTemplates)
        ]
        for name in ("uvicorn.access", "uvicorn.error")
    ]
    assert [len(m) for m in mine] == [1, 1] and mine[0][0] is mine[1][0]


def test_quiet_returns_the_filter_it_installs(tmp_path):
    from starlette.applications import Starlette

    app = Starlette()
    first = access_log.quiet(app, LOGS)
    on_access = [f for f in logging.getLogger("uvicorn.access").filters if f is first]
    assert isinstance(first, access_log.RouteTemplates) and on_access == [first]
    assert access_log.quiet(app, LOGS) is first


def test_the_filters_are_attached_through_kubed_mcp_s_logs(
    tmp_path, listened, monkeypatch
):
    attached = []
    real = LOGS.filter
    monkeypatch.setattr(
        LOGS, "filter", lambda name, f: attached.append((name, f)) or real(name, f)
    )
    assert main_module.cli(config(tmp_path)) == 0
    assert ("kubed.mcp.config", server_module.BOOT_LINE_FILTER) in attached
    found = [f for name, f in attached if isinstance(f, access_log.RouteTemplates)]
    assert {name for name, f in attached if f in found} == {
        "uvicorn.access",
        "uvicorn.error",
    }


def test_the_boot_line_filter_is_on_its_logger_once_however_often_it_boots(
    tmp_path, listened
):
    assert main_module.cli(config(tmp_path)) == 0
    assert main_module.cli(config(tmp_path)) == 0
    logger = logging.getLogger("kubed.mcp.config")
    assert logger.filters.count(server_module.BOOT_LINE_FILTER) == 1


SESSION_PATHS = [
    ("/admin/workspaces/s3cr3t/history", "/admin/workspaces/{key}/history"),
    ("/kept/s3cr3t/x.pdf", "/kept/{workspace}/{name}"),
    ("/screenshots/s3cr3t/shot.png", "/screenshots/{workspace}/{name}"),
    ("/files/s3cr3t/report.pdf", "/files/{session_id}/{name}"),
]


@pytest.mark.parametrize("prefix", ["", "/flow"])
@pytest.mark.parametrize(("path", "template"), SESSION_PATHS)
def test_the_access_log_names_the_route_never_the_workspace(
    tmp_path, listened, prefix, path, template
):
    """Copilot, review 2: a workspace name is the address of a browser anyone
    with the token can drive, and dropping the query still left it in the path. The line names the route."""
    assert (
        main_module.cli(config(tmp_path, f"server:\n  route_prefix: {prefix or '/'}\n"))
        == 0
    )
    line = access_line(f"{prefix}{path}")
    assert line == f'1.2.3.4:5 - "GET {prefix}{template} HTTP/1.1" 200'
    assert "s3cr3t" not in line


@pytest.mark.parametrize("prefix", ["", "/flow"])
def test_the_probes_are_left_out_of_the_access_log(tmp_path, listened, prefix):
    """kubed-mcp answers them at the root and drops their lines."""
    assert (
        main_module.cli(config(tmp_path, f"server:\n  route_prefix: {prefix or '/'}\n"))
        == 0
    )
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/health", "1.1", 200),
        None,
    )
    assert not all(
        f.filter(record) for f in logging.getLogger("uvicorn.access").filters
    )


def test_a_path_no_route_serves_keeps_only_its_first_segment(tmp_path, listened):
    assert main_module.cli(config(tmp_path)) == 0
    line = access_line("/kept/s3cr3t?x=1")
    assert line == '1.2.3.4:5 - "GET /kept/… HTTP/1.1" 200'
    assert access_line("/") == '1.2.3.4:5 - "GET / HTTP/1.1" 200'


def test_a_config_error_while_building_the_server_stops_the_boot(
    tmp_path, capsys, listened
):
    (tmp_path / "old" / "flows").mkdir(parents=True)
    assert main_module.cli(["--data-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: ")
    assert "move" in err and "workspaces/" in err


def test_a_missing_plugin_folder_stops_the_boot_naming_it(
    tmp_path, capsys, listened, monkeypatch
):
    from kubed.selenium_flow.mcp import skill

    missing = tmp_path / "no-plugin"
    monkeypatch.setattr(skill, "plugin_path", lambda: missing)
    assert main_module.cli(config(tmp_path)) == 1
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: ")
    assert str(missing) in err
    assert "Traceback" not in err
    assert listened == []


def test_an_unreadable_data_dir_exits_naming_it_not_a_traceback(
    tmp_path, capsys, listened, levels, monkeypatch
):
    import errno
    import os

    data = tmp_path / "data"
    data.mkdir()
    real = os.stat

    def faulty(path, *a, **k):
        if str(path) == str(data):
            raise OSError(errno.EIO, "EIO")
        return real(path, *a, **k)

    patch_os(monkeypatch, "stat", faulty)
    monkeypatch.setenv("DATA_DIR", str(data))
    assert main_module.cli(config(tmp_path)) == 2
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: ")
    assert str(data) in err and "OSError" in err
    assert listened == []


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_every_setting_and_builds_nothing(
    flag, capsys, listened, monkeypatch
):
    monkeypatch.setattr(main_module, "create_app", lambda **kw: pytest.fail("built"))
    assert main_module.cli(["--port", "1", flag]) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: selenium-flow")
    for leaf in config_module.leaves():
        assert leaf.flag in out and leaf.env in out, leaf.path
    assert listened == []


@pytest.mark.parametrize(
    ("environ", "expected"), [({}, 15), ({"GRACEFUL_TIMEOUT": "3"}, 3)]
)
def test_the_stop_timeout_reaches_uvicorn(
    tmp_path, listened, monkeypatch, environ, expected
):
    seen = []

    async def serve(self, sockets=None):
        seen.append(self.config.timeout_graceful_shutdown)

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert main_module.cli(config(tmp_path)) == 0
    assert seen == [expected]


def test_version_prints_the_distribution_s_version(capsys, listened):
    assert main_module.cli(["--version"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("selenium-flow ") and version(DISTRIBUTION) in out


def test_schema_prints_the_config_schema_and_takes_no_argument(capsys, listened):
    assert main_module.cli(["schema"]) == 0
    assert "properties" in json.loads(capsys.readouterr().out)
    assert main_module.cli(["schema", "--port", "1"]) == 2


def test_check_prints_the_boot_line_and_builds_nothing(
    tmp_path, capsys, listened, monkeypatch
):
    monkeypatch.setattr(main_module, "create_app", lambda **kw: pytest.fail("built"))
    assert main_module.cli(["check", *config(tmp_path)]) == 0
    assert any(
        line.startswith("config: ") for line in capsys.readouterr().out.splitlines()
    )
    assert listened == []


def test_check_prints_no_credential_the_startup_log_scrubs(tmp_path, capsys, listened):
    """`serve` logs the boot line through `BOOT_LINE_FILTER`; `check` prints the
    same line, and kubed-mcp masks only a URL with a scheme, so a proxy's
    `user:pass@` in `session.capabilities` would be printed in full."""
    assert main_module.cli(["check", *config(tmp_path)], CREDENTIALED) == 0
    out = capsys.readouterr().out
    assert "session.capabilities" in out
    for secret in ("hunter1", "hunter2", "hunter3", "hunter4", "hunter5", "hunter6"):
        assert secret not in out, secret


@pytest.mark.parametrize(
    ("argv_text", "environ", "named"),
    [
        ("oidc:\n  client_id: x\n", None, "oidc.client_id and oidc.admin_roles"),
        ("", {"REDIS_URL": "redis://r.example.com"}, "(env REDIS_URL)"),
        # The load reads every reference, so check reads them too (CFG-39).
        ("", {"AUTH_TOKEN": "file:///run/none-here/token"}, "auth.token (env "),
    ],
)
def test_check_refuses_what_the_build_refuses(
    tmp_path, capsys, listened, argv_text, environ, named
):
    assert main_module.cli(["check", *config(tmp_path, argv_text)], environ) == 2
    err = capsys.readouterr().err
    assert err.startswith("selenium-flow: ") and named in err


def test_check_moves_no_data_folder(tmp_path, listened):
    (tmp_path / "old" / "flows").mkdir(parents=True)
    assert main_module.cli(["check", "--data-dir", str(tmp_path)]) == 0
    assert (tmp_path / "old" / "flows").is_dir() and not (
        tmp_path / "workspaces"
    ).exists()


def test_a_stray_word_is_an_unknown_command(capsys, listened):
    assert main_module.cli(["bogus"]) == 2
    assert "unknown command 'bogus'" in capsys.readouterr().err
