"""The schemes this server serves, as kubed-mcp resource libraries.

A library owns its whole scheme: behind a gateway prefix (`sf+`) kubed-mcp reads
`sf+flow://…` as `flow://…` and writes the prefix into what the server says, so
nothing here prefixes or unprefixes text. The server builds each with what it
reads and adds it with `mcp.add_library`.

Each hook takes kubed-mcp's `caller` and ignores it: `clients.caller()` carries
the principal and the stdio library, which kubed-mcp's `Caller` does not, and
the tests steer it with `calling_as`. A hook says why it has nothing with
`NotFound(reason)`, which the miss carries; anything else it raises is answered
as an internal error, none of its text sent.
"""

from __future__ import annotations

import functools
import logging

import anyio
from kubed.mcp.resources import Entry, Library, NotFound, collection, item

from .. import errors, faults
from .. import secrets as secrets_module
from ..capture import CONSOLE_URI, NETWORK_URI
from ..flows import api as flowapi
from ..flows.shape import Shape
from ..http import files as files_module
from ..names import META, retired_uri
from ..site_data import snapshot as site_data
from ..workspace.sessions import nameless
from . import clients
from . import resources as described

log = logging.getLogger(__name__)

JSON = "application/json"
BYTES = "application/octet-stream"


def flow_entry(summary: dict) -> Entry:
    """One `flow://flows` row from a catalogue entry: its description, then the
    parameters it declares, whether it is shared and whether it can't be reached
    here, which ride in `_meta` too, with its tags when it has any (FLOW-53)."""
    parameters = list(Shape({"parameters": summary.get("parameters")}).properties)
    shared = bool(summary.get("shared"))
    # A hand edit may say anything; a row's description is text.
    description = summary.get("description")
    words = [description if isinstance(description, str) else ""]
    if parameters:
        words.append(f"Parameters: {', '.join(parameters)}.")
    if shared:
        words.append("Shared.")
    meta = {f"{META}/parameters": parameters, f"{META}/shared": shared}
    if summary.get("tags"):
        meta[f"{META}/tags"] = list(summary["tags"])
    if summary.get("unreachable"):
        words.append("Can't be reached here.")
        meta[f"{META}/unreachable"] = True
    return Entry(
        f"flows/{summary['name']}",
        name=summary["name"],
        description=" ".join(word for word in words if word) or None,
        mime_type=JSON,
        meta=meta,
    )


class FlowLibrary(Library):
    """`flow://`: the flows the caller can run, one of them, and the schema."""

    scheme = "flow"

    def __init__(self, store, schemas: flowapi.Schemas, workspaces):
        self.store = store
        self.schemas = schemas
        self.workspaces = workspaces

    def listing(self, caller) -> dict:
        """The catalogue as the caller reads it: what `show` draws for the folder."""
        return flowapi.catalogue(
            self.store, caller.library, self.workspaces.sites_rule(caller.library)
        )

    @collection("flows", name="Saved Flows", description=flowapi.LIST_DESCRIPTION)
    async def flows(self, caller) -> list[Entry] | None:
        if self.store is None:
            raise NotFound(flowapi.OFF)
        caller = clients.caller()
        store, workspaces = self.store, self.workspaces

        def listed() -> dict:
            # Scrubbed here, as a read of the folder is (`scrubbed.owner`): a
            # hand edit may say anything, and the rows reach a directory read
            # and a completion too, which are not reads.
            return workspaces.scrubbed(
                caller.named,
                lambda: flowapi.catalogue(
                    store, caller.library, workspaces.sites_rule(caller.library)
                ),
            )

        listing = await _answered(listed)
        return [flow_entry(summary) for summary in listing["flows"]]

    @item(
        "flows/{name}",
        name="Saved Flow",
        description=flowapi.FLOW_DESCRIPTION,
        mime_type=JSON,
    )
    async def flow(self, caller, name: str) -> dict:
        caller, store = clients.caller(), self.store
        # No store, a bad name, no such flow, or a badly named workspace: a miss.
        return await _answered(lambda: flowapi.read_one(store, caller.library, name))

    @item(
        "schema",
        name="Flow Document Schema",
        description=flowapi.SCHEMA_DESCRIPTION,
        mime_type=JSON,
    )
    async def schema(self, caller) -> dict:
        return await flowapi._document_schema(self.schemas)


class SecretLibrary(Library):
    """`secret://`: the catalogue, names and keys, never a value (SEC-16)."""

    scheme = "secret"

    def __init__(self, catalogue):
        self.catalogue = catalogue

    @item(
        "secrets",
        name="Secrets",
        description=secrets_module.LIST_DESCRIPTION,
        mime_type=JSON,
    )
    async def secrets(self, caller) -> dict:
        if not self.catalogue.active:
            raise NotFound(secrets_module.OFF)
        caller, catalogue = clients.caller(), self.catalogue

        def listed() -> dict:
            view = catalogue.view(caller.name)
            if view.off:
                raise NotFound(secrets_module.OFF)
            return view.listing()

        # The directories are read now, as the route reads them; an unnamed
        # caller is the miss that says how to name one.
        return await _answered(listed)


# Said after a retryable failure's sentence (ERR-18): the Grid may serve the
# read again in a moment.
RETRY = "The Grid could not answer just now: try again."


class HookFailed(Exception):
    """A hook's fault of ours, with no text and no cause: kubed-mcp logs what a
    hook raises with its traceback, and `_answered` has already logged the
    fault itself, its userinfo and sub-session names taken out (ERR-32)."""


async def _answered(read, *args, **kwargs):
    """``read(*args, **kwargs)`` in a worker thread, as FastMCP ran the closures
    it replaces: the store may be NFS. A caller's mistake (a 4xx over HTTP: a
    bad level, a part that is no key, Files off, a workspace not named or
    named badly, so ``read`` asks the caller for it) is the miss with its
    reason (Decided 16). A Grid that cannot serve it now (a 503) is the miss
    that says to try again, logged as one WARNING line; anything else is ours,
    its traceback logged once and answered as an internal error (ERR-13)."""
    failure = None
    try:
        return await anyio.to_thread.run_sync(functools.partial(read, *args, **kwargs))
    except NotFound:
        raise
    except Exception as exc:  # noqa: BLE001 - answered below, by its status
        failure = exc
    # Outside the `except`, so nothing raised here chains the failure: kubed-mcp
    # logs a hook's exception with its traceback, chain included.
    status = errors.status_for(failure)
    if status < 500:
        raise NotFound(faults.message(failure))
    if status == 500:
        log.error("a library hook failed\n%s", nameless(faults.formatted(failure)))
        raise HookFailed
    said = faults.message(failure)
    log.warning("a library read is unavailable (%s): %s", status, nameless(said))
    raise NotFound(f"{said}. {RETRY}")


async def _nameless(read, *args, **kwargs):
    """As `_answered`, with a reason that names no session (WS-82): kubed-mcp
    sends and logs a miss's reason, and an error text is never logged naming a
    sub-session."""
    try:
        return await _answered(read, *args, **kwargs)
    except NotFound as exc:
        raise NotFound(nameless(str(exc))) from None


async def _control_changes(workspaces, key):
    """`Controls.changed` for the session ``key()`` names, resolved in a worker
    thread since it reads the store; the wait itself holds none, and no turn.

    Misses nothing itself (Decided 4): a session it cannot resolve, no workspace
    named, no such session, another subject's, is None, and the read answers
    at once with its own miss or value."""
    controls = workspaces.control
    if controls is None:
        return None
    try:
        resolved = await anyio.to_thread.run_sync(key)
    except Exception:  # noqa: BLE001 - the read says what is wrong, at once
        return None
    return controls.changed(resolved)


def _path(uri: str) -> str:
    """A node's path: ``uri`` without its scheme."""
    return uri.split("://", 1)[1]


CURRENT = _path(described.RESOURCE_URI)
SITES = _path(site_data.LIST_URI)
CONSOLE = _path(CONSOLE_URI)
NETWORK = _path(NETWORK_URI)
FILES = _path(files_module.ROOT_URI)
SCREENSHOTS = _path(files_module.FOLDER_URI[files_module.SCREENSHOTS])
RECORDINGS = _path(files_module.FOLDER_URI[files_module.RECORDINGS])


class WorkspaceLibrary(Library):
    """`workspace://`: the caller's own session and what its workspace holds.

    The views of state are items with today's JSON; Files and its two folders
    are collections, one row per file, and a file reads as its bytes with its
    own type (Decided 3, 7). Reading any of it never opens a browser.
    """

    scheme = "workspace"

    def __init__(self, workspaces, files: files_module.FileSources):
        self.workspaces = workspaces
        self.files = files

    async def _captured(self, kind: str, **query) -> dict:
        """What capture kept for the caller's own session, narrowed by ``query``."""
        caller = clients.caller()
        workspaces = self.workspaces

        def read() -> dict:
            return workspaces.captured(workspaces.reading(caller), kind, **query)

        return await _answered(read)

    @item(
        CURRENT,
        name="Current Workspace",
        description=described.DESCRIPTION,
        mime_type=JSON,
    )
    async def current(self, caller) -> dict:
        return await _answered(self.workspaces.describe, clients.caller())

    # A literal path beats `current/{part}`, and only it takes `?wait=`: a
    # `?wait=` on any other part stays kubed-mcp's miss.
    @item(
        f"{CURRENT}/control",
        name="Current Workspace, control",
        description=described.CONTROL_DESCRIPTION,
        mime_type=JSON,
        waits="control_changes",
    )
    async def control(self, caller) -> dict:
        return await _answered(
            self.workspaces.describe_part, clients.caller(), "control"
        )

    async def control_changes(self, caller):
        """What a ``?wait=`` read of control waits on (`Controls.changed`)."""
        caller = clients.caller()
        return await _control_changes(
            self.workspaces, lambda: self.workspaces.reading(caller)
        )

    @item(
        f"{CURRENT}/{{part}}",
        name="Current Workspace, one part",
        description=described.PART_DESCRIPTION,
        mime_type=JSON,
    )
    async def current_part(self, caller, part: str) -> dict:
        return await _answered(self.workspaces.describe_part, clients.caller(), part)

    @item(
        SITES,
        name="Site Data",
        description=described.SITE_DESCRIPTION,
        mime_type=JSON,
    )
    async def sites(self, caller) -> dict:
        return await _answered(
            described.site_listing, self.workspaces, clients.caller()
        )

    @item(
        f"{SITES}/{{site}}",
        name="Site Data for One Site",
        description=described.ONE_SITE_DESCRIPTION,
        mime_type=JSON,
    )
    async def site(self, caller, site: str) -> dict:
        return await _answered(
            described.one_site, self.workspaces, clients.caller(), site
        )

    @item(
        CONSOLE,
        name="Console",
        description=described.CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console(self, caller) -> dict:
        return await self._captured("console")

    @item(
        f"{CONSOLE}/{{level}}",
        name="Console, narrowed",
        description=described.CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console_level(self, caller, level: str) -> dict:
        return await self._captured("console", level=level)

    @item(
        f"{CONSOLE}/{{level}}/{{pages}}",
        name="Console, narrowed, pages back",
        description=described.CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console_pages(self, caller, level: str, pages: str) -> dict:
        return await self._captured("console", level=level, pages=pages)

    @item(
        NETWORK,
        name="Network",
        description=described.NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network(self, caller) -> dict:
        return await self._captured("network")

    # A literal path beats `network/{id}`, which would read `failed` as an id.
    @item(
        f"{NETWORK}/failed",
        name="Network, failed requests",
        description=described.NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_failed(self, caller) -> dict:
        return await self._captured("network", filter="failed")

    @item(
        f"{NETWORK}/xhr",
        name="Network, XHR and fetch",
        description=described.NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_xhr(self, caller) -> dict:
        return await self._captured("network", filter="xhr")

    @item(
        f"{NETWORK}/{{filter}}/{{pages}}",
        name="Network, narrowed, pages back",
        description=described.NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_pages(self, caller, filter: str, pages: str) -> dict:
        return await self._captured("network", filter=filter, pages=pages)

    @item(
        f"{NETWORK}/{{id}}",
        name="One Request",
        description=described.REQUEST_DESCRIPTION,
        mime_type=JSON,
    )
    async def request(self, caller, id: str) -> dict:
        return await self._captured("request", id=id)

    # Files: one row per kept file, then its two folders, each a folder too.
    @collection(
        FILES,
        name="Workspace Files",
        description=files_module.DESCRIPTION,
    )
    async def kept(self, caller) -> list[Entry]:
        return await self._entries(files_module.FILES)

    @collection(
        SCREENSHOTS,
        name=files_module.FOLDER_NAME[files_module.SCREENSHOTS],
        description=files_module.FOLDER_DESCRIPTION[files_module.SCREENSHOTS],
    )
    async def screenshots(self, caller) -> list[Entry]:
        return await self._entries(files_module.SCREENSHOTS)

    @collection(
        RECORDINGS,
        name=files_module.FOLDER_NAME[files_module.RECORDINGS],
        description=files_module.FOLDER_DESCRIPTION[files_module.RECORDINGS],
    )
    async def recordings(self, caller) -> list[Entry]:
        return await self._entries(files_module.RECORDINGS)

    @item(
        f"{FILES}/{{name}}",
        name="Workspace File",
        description=files_module.ITEM_DESCRIPTION[files_module.FILES],
        mime_type=BYTES,
    )
    async def kept_file(self, caller, name: str):
        return await self._read(files_module.FILES, name)

    @item(
        f"{SCREENSHOTS}/{{name}}",
        name="Screenshot",
        description=files_module.ITEM_DESCRIPTION[files_module.SCREENSHOTS],
        mime_type=BYTES,
    )
    async def screenshot(self, caller, name: str):
        return await self._read(files_module.SCREENSHOTS, name)

    @item(
        f"{RECORDINGS}/{{name}}",
        name="Recording",
        description=files_module.ITEM_DESCRIPTION[files_module.RECORDINGS],
        mime_type=JSON,
    )
    async def recording(self, caller, name: str):
        return await self._read(files_module.RECORDINGS, name)

    async def _entries(self, which: str) -> list[Entry]:
        return await _answered(self.files.entries, clients.caller(), which)

    async def _read(self, which: str, name: str):
        """One file: ``name`` arrives decoded (``a b.txt``), as FastMCP handed
        it to the closures this replaces."""
        return await _answered(self.files.read, clients.caller(), which, name)


DOWNLOADS = files_module.DOWNLOADS
OWN_DOWNLOADS = _path(files_module.FOLDER_URI[DOWNLOADS])


class SessionLibrary(Library):
    """`session://`: the caller's own downloads, and any session by name.

    `session://{name}` and each state path under it answer as their
    `workspace://` twins do, for that session instead of the caller's (WS-73);
    the downloads, the caller's own and a named session's, are collections,
    and a download reads as its bytes with its own type (Decided 3, 7). A name
    with no session is not found, and reading makes no record.

    `{name}/{part}` is one key of a named session's context, as
    `workspace://current/{part}` is of the caller's own (WS-92); declared
    last, every literal path beats it.
    """

    scheme = "session"

    def __init__(self, workspaces, files: files_module.FileSources):
        self.workspaces = workspaces
        self.files = files

    async def _of(self, name: str, read, at: str = ""):
        """``read(caller, key)`` for the session ``name`` of the caller's
        workspace, in a worker thread. A name with no session is a miss that
        says so; one that is a root that moved (`session://current`) names
        its new address (WS-45)."""
        caller = clients.caller()
        files = self.files

        def run():
            try:
                named, key = files.named(caller, name)
            except faults.NotFound:
                if at:
                    retired_uri(at)
                raise
            return read(named, key)

        return await _nameless(run)

    async def _captured(self, name: str, kind: str, **query) -> dict:
        """What capture kept for the session ``name``, narrowed by ``query``."""
        workspaces = self.workspaces
        return await self._of(
            name,
            lambda caller, key: workspaces.captured(key, kind, named=True, **query),
        )

    # The caller's own downloads, then a session's by name: the literal
    # `downloads/{name}` sits before `{name}/downloads`, which ties it, and
    # no session is called `downloads`.
    @collection(
        OWN_DOWNLOADS,
        name=files_module.FOLDER_NAME[DOWNLOADS],
        description=files_module.FOLDER_DESCRIPTION[DOWNLOADS],
    )
    async def downloads(self, caller) -> list[Entry]:
        return await _nameless(self.files.entries, clients.caller(), DOWNLOADS)

    @item(
        f"{OWN_DOWNLOADS}/{{name}}",
        name="Download",
        description=files_module.ITEM_DESCRIPTION[DOWNLOADS],
        mime_type=BYTES,
    )
    async def download(self, caller, name: str):
        return await _nameless(self.files.read, clients.caller(), DOWNLOADS, name)

    @item(
        "{name}",
        name="Session",
        description=described.SESSION_DESCRIPTION,
        mime_type=JSON,
    )
    async def session(self, caller, name: str) -> dict:
        at = f"session://{name}"
        workspaces = self.workspaces
        return await self._of(
            name, lambda named, _key: workspaces.describe(named, at=at), at=at
        )

    @collection(
        f"{{name}}/{OWN_DOWNLOADS}",
        name="Session Downloads",
        description=files_module.NAMED_FOLDER_DESCRIPTION,
    )
    async def named_downloads(self, caller, name: str) -> list[Entry]:
        return await _nameless(
            self.files.entries, clients.caller(), DOWNLOADS, named=name
        )

    @item(
        f"{{name}}/{OWN_DOWNLOADS}/{{file}}",
        name="Session Download",
        description=files_module.NAMED_ITEM_DESCRIPTION,
        mime_type=BYTES,
    )
    async def named_download(self, caller, name: str, file: str):
        return await _nameless(
            self.files.read, clients.caller(), DOWNLOADS, file, named=name
        )

    @item(
        f"{{name}}/{SITES}",
        name="Session Site Data",
        description=described.SESSION_SITE_DESCRIPTION,
        mime_type=JSON,
    )
    async def sites(self, caller, name: str) -> dict:
        workspaces, base = self.workspaces, f"session://{name}/{SITES}"
        return await self._of(
            name,
            lambda named, _key: described.site_listing(workspaces, named, base=base),
        )

    @item(
        f"{{name}}/{SITES}/{{site}}",
        name="Session Site Data for One Site",
        description=described.SESSION_ONE_SITE_DESCRIPTION,
        mime_type=JSON,
    )
    async def site(self, caller, name: str, site: str) -> dict:
        workspaces, base = self.workspaces, f"session://{name}/{SITES}"
        return await self._of(
            name,
            lambda named, _key: described.one_site(workspaces, named, site, base=base),
        )

    @item(
        f"{{name}}/{CONSOLE}",
        name="Session Console",
        description=described.SESSION_CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console(self, caller, name: str) -> dict:
        return await self._captured(name, "console")

    @item(
        f"{{name}}/{CONSOLE}/{{level}}",
        name="Session Console, narrowed",
        description=described.SESSION_CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console_level(self, caller, name: str, level: str) -> dict:
        return await self._captured(name, "console", level=level)

    @item(
        f"{{name}}/{CONSOLE}/{{level}}/{{pages}}",
        name="Session Console, narrowed, pages back",
        description=described.SESSION_CONSOLE_DESCRIPTION,
        mime_type=JSON,
    )
    async def console_pages(self, caller, name: str, level: str, pages: str) -> dict:
        return await self._captured(name, "console", level=level, pages=pages)

    @item(
        f"{{name}}/{NETWORK}",
        name="Session Network",
        description=described.SESSION_NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network(self, caller, name: str) -> dict:
        return await self._captured(name, "network")

    # A literal path beats `{name}/network/{id}`, which would read `failed` as an id.
    @item(
        f"{{name}}/{NETWORK}/failed",
        name="Session Network, failed requests",
        description=described.SESSION_NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_failed(self, caller, name: str) -> dict:
        return await self._captured(name, "network", filter="failed")

    @item(
        f"{{name}}/{NETWORK}/xhr",
        name="Session Network, XHR and fetch",
        description=described.SESSION_NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_xhr(self, caller, name: str) -> dict:
        return await self._captured(name, "network", filter="xhr")

    @item(
        f"{{name}}/{NETWORK}/{{filter}}/{{pages}}",
        name="Session Network, narrowed, pages back",
        description=described.SESSION_NETWORK_DESCRIPTION,
        mime_type=JSON,
    )
    async def network_pages(self, caller, name: str, filter: str, pages: str) -> dict:
        return await self._captured(name, "network", filter=filter, pages=pages)

    @item(
        f"{{name}}/{NETWORK}/{{id}}",
        name="Session Request",
        description=described.SESSION_REQUEST_DESCRIPTION,
        mime_type=JSON,
    )
    async def request(self, caller, name: str, id: str) -> dict:
        return await self._captured(
            name, "request", at=f"session://{name}/{NETWORK}/{id}", id=id
        )

    @item(
        "{name}/control",
        name="Session Control",
        description=described.SESSION_CONTROL_DESCRIPTION,
        mime_type=JSON,
        waits="named_control_changes",
    )
    async def control(self, caller, name: str) -> dict:
        return await self._part(name, "control")

    async def named_control_changes(self, caller, name: str):
        """What a ``?wait=`` read of a named session's control waits on."""
        caller, files = clients.caller(), self.files
        return await _control_changes(
            self.workspaces, lambda: files.named(caller, name)[1]
        )

    @item(
        "{name}/{part}",
        name="Session, one part",
        description=described.SESSION_PART_DESCRIPTION,
        mime_type=JSON,
    )
    async def part(self, caller, name: str, part: str) -> dict:
        return await self._part(name, part)

    async def _part(self, name: str, part: str) -> dict:
        at = f"session://{name}"
        workspaces = self.workspaces
        return await self._of(
            name,
            lambda named, _key: workspaces.describe_part(named, part, at=at),
            at=f"{at}/{part}",
        )
