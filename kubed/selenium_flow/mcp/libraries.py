"""The schemes this server serves, as kubed-mcp resource libraries.

A library owns its whole scheme: behind a gateway prefix (`sf+`) kubed-mcp reads
`sf+flow://…` as `flow://…` and writes the prefix into what the server says, so
nothing here prefixes or unprefixes text. The server builds each with what it
reads and adds it with `mcp.add_library`.

Each hook takes kubed-mcp's `caller` and ignores it: `clients.caller()` carries
the principal, the stdio library and a task's carried workspace, which kubed-mcp's
`Caller` does not, and the tests steer it with `calling_as`. A hook says why it
has nothing with `NotFound(reason)`, which the miss carries; anything else it
raises is answered as an internal error, none of its text sent.
"""

from __future__ import annotations

import functools

import anyio
from kubed.mcp.resources import Entry, Library, NotFound, collection, item

from .. import errors, faults
from .. import secrets as secrets_module
from ..capture import CONSOLE_URI, NETWORK_URI
from ..flows import api as flowapi
from ..flows.shape import Shape
from ..http import files as files_module
from ..names import META
from ..site_data import snapshot as site_data
from . import clients
from . import resources as described

JSON = "application/json"
BYTES = "application/octet-stream"


def flow_entry(summary: dict) -> Entry:
    """One `flow://flows` row from a catalogue entry: its description, then the
    parameters it declares and whether it is shared, which ride in `_meta` too,
    with its tags when it has any (FLOW-53)."""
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

    def __init__(self, store, schemas: flowapi.Schemas):
        self.store = store
        self.schemas = schemas

    def listing(self, caller) -> dict:
        """The catalogue as the caller reads it: what `show` draws for the folder."""
        return flowapi.catalogue(self.store, caller.library)

    @collection("flows", name="Saved Flows", description=flowapi.LIST_DESCRIPTION)
    async def flows(self, caller) -> list[Entry] | None:
        if self.store is None:
            raise NotFound(flowapi.OFF)
        library = clients.caller().library
        # In a worker thread: the data directory may be NFS.
        listing = await anyio.to_thread.run_sync(
            flowapi.catalogue, self.store, library
        )
        return [flow_entry(summary) for summary in listing["flows"]]

    @item(
        "flows/{name}",
        name="Saved Flow",
        description=flowapi.FLOW_DESCRIPTION,
        mime_type=JSON,
    )
    async def flow(self, caller, name: str) -> dict:
        library = clients.caller().library
        try:
            return await anyio.to_thread.run_sync(
                flowapi.read_one, self.store, library, name
            )
        except ValueError as exc:  # no store, a bad name, or no such flow
            raise NotFound(str(exc)) from None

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
        if self.catalogue is None:
            raise NotFound(secrets_module.OFF)
        workspace = clients.caller().name
        # The directories are read now, as the route reads them.
        return await anyio.to_thread.run_sync(self.catalogue.listing, workspace)



async def _answered(read, *args, **kwargs):
    """``read(*args, **kwargs)`` in a worker thread, as FastMCP ran the closures
    it replaces: the store may be NFS. A caller's mistake (a 4xx over HTTP: a
    bad level, a part that is no key, Files off) is the miss with its reason
    (Decided 16); anything else is ours, answered as an internal error."""
    try:
        return await anyio.to_thread.run_sync(functools.partial(read, *args, **kwargs))
    except NotFound:
        raise
    except Exception as exc:
        if errors.status_for(exc) >= 500:
            raise
        raise NotFound(faults.message(exc)) from None


def _path(uri: str) -> str:
    """A node's path: ``uri`` without its ``workspace://``."""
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
