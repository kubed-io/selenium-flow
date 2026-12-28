"""The real server, a real browser, and the admin UI as the site under test.

Every other test in this repo wires the server against an unroutable Grid and
never opens a port. That is why the admin list could go blank in production
with the whole suite green. These start ``selenium-flow`` as a process, drive a
real browser through its MCP endpoint, and point that browser at the server's
own ``/admin`` page — so there is no demo site to maintain, and every flow here
tests the tools, the flow runner and the admin UI at once.

**Less is more.** A test here is a flow in ``flows/`` and nothing else: the one
test in ``test_admin_ui.py`` runs every file in that directory. Before adding a
flow, ask what a user would see break that no flow here already catches. If the
answer is "a detail of a behaviour already covered", it belongs in the unit
suite, which is fast and does not need a browser.

One exception, ``test_responsive.py``: whether the server keeps answering while
a browser is busy is not something a flow can see.

Needs two settings, and skips without them:

- ``GRID_URL`` — a Selenium Grid or standalone node.
- ``ADMIN_ORIGIN`` — where *the browser* reaches this server. Not localhost: the
  browser runs in another container or pod. CI uses ``host.docker.internal``;
  in a cluster it is this pod's IP.

``STORE_ENGINE`` and ``REDIS_*`` are passed through when set, because production
runs Redis and the blank list was a Redis-only fault.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from kubed.selenium_flow.names import WORKSPACES_DIR

GRID_URL = os.environ.get("GRID_URL", "")
ADMIN_ORIGIN = os.environ.get("ADMIN_ORIGIN", "").rstrip("/")
TOKEN = "integration-token"
# The workspace every flow runs in, and the name it must find on the admin page.
WORKSPACE = "integration"
FLOWS = Path(__file__).parent / "flows"


def pytest_collection_modifyitems(items):
    if GRID_URL and ADMIN_ORIGIN:
        return
    skip = pytest.mark.skip(reason="needs GRID_URL and ADMIN_ORIGIN")
    for item in items:
        if Path(item.fspath).is_relative_to(Path(__file__).parent):
            item.add_marker(skip)


# A starved 2-core runner has taken ~30 s to start the server.
STARTUP_SECONDS = 90


def _wait_until_serving(url: str, process: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"the server exited:\n{log.read_text()}")
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except urllib.error.HTTPError:
            return  # answering at all is serving; /health says 503 on a cold Grid
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"the server never answered:\n{log.read_text()}")


def _signal_group(process: subprocess.Popen, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, sig)


class _Pages(BaseHTTPRequestHandler):
    """The sites off the admin's: ``blocked``, or the allowed one that leads
    there."""

    def __init__(self, *args, blocked: str, leads: bool):
        self.blocked, self.leads = blocked, leads
        super().__init__(*args)

    def do_GET(self):
        if self.leads and self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.blocked)
            self.end_headers()
            return
        body = "<p>elsewhere</p>"
        if self.leads and self.path == "/refresh":
            body += f'<meta http-equiv="refresh" content="0; url={self.blocked}">'
        elif not self.leads and self.path == "/dialog":
            body += "<script>alert('elsewhere')</script>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture(scope="session")
def elsewhere():
    """Two more sites on the admin's host: its port plus one, which the
    workspace blocks, and plus two, which it allows. Yields the blocked one as
    ``sites.block`` names it."""
    origin = urlsplit(ADMIN_ORIGIN)
    port = origin.port or 80
    blocked = f"{origin.hostname}:{port + 1}"
    servers = []
    try:
        for offset, leads in ((1, False), (2, True)):
            handler = partial(_Pages, blocked=f"http://{blocked}/", leads=leads)
            site = ThreadingHTTPServer(("0.0.0.0", port + offset), handler)
            threading.Thread(target=site.serve_forever, daemon=True).start()
            servers.append(site)
        yield blocked
    finally:
        for site in servers:
            site.shutdown()
            site.server_close()


@pytest.fixture(scope="session")
def server(tmp_path_factory, elsewhere):
    """``selenium-flow`` on ADMIN_ORIGIN's port, with the flows in the shared
    library and the token as a secret leashed to the admin origin."""
    root = tmp_path_factory.mktemp("server")
    shutil.copytree(FLOWS, root / "data" / WORKSPACES_DIR / "global" / "flows")
    workspace = root / "data" / WORKSPACES_DIR / WORKSPACE
    workspace.mkdir(parents=True)
    (workspace / "workspace.yaml").write_text(f'sites:\n  block: ["{elsewhere}"]\n')
    secret = root / "secrets" / "admin"
    secret.mkdir(parents=True)
    (secret / "token").write_text(TOKEN)
    (secret / "_allowed_urls").write_text(ADMIN_ORIGIN)

    port = urlsplit(ADMIN_ORIGIN).port or 80
    env = {
        **os.environ,
        "GRID_URL": GRID_URL,
        "AUTH_TOKEN": TOKEN,
        "DATA_DIR": str(root / "data"),
        "SECRETS_DIRS": str(root / "secrets"),
        "TRANSPORT": "http",
        "HOST": "0.0.0.0",
        "PORT": str(port),
    }
    log = root / "server.log"
    with log.open("w") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "kubed.selenium_flow"],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    local = f"http://127.0.0.1:{port}"
    try:
        _wait_until_serving(f"{local}/health", process, log)
        yield local
    finally:
        # SIGINT to the group: the server shuts down the way Ctrl-C does. A
        # server that died at startup has no group left, and that must not
        # hide its log.
        _signal_group(process, signal.SIGINT)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            _signal_group(process, signal.SIGKILL)
            process.wait(timeout=10)
        # The server's own log is the first thing a failure here needs.
        sys.stdout.write(log.read_text())


@pytest.fixture
async def browser(server):
    """An MCP client holding a named workspace with a fresh browser.

    Fresh per test, because the admin page keeps its token in sessionStorage and
    a flow that signs in must find the sign-in form."""
    transport = StreamableHttpTransport(
        f"{server}/mcp",
        headers={"Authorization": f"Bearer {TOKEN}", "Sf-Workspace": WORKSPACE},
    )
    async with Client(transport) as client:
        await client.call_tool(
            "open_session", {"width": 1280, "height": 900, "restore_site_data": False}
        )
        try:
            yield client
        finally:
            await client.call_tool("end_browser", {}, raise_on_error=False)
