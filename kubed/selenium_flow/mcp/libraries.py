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

import anyio
from kubed.mcp.resources import Entry, Library, NotFound, collection, item

from .. import secrets as secrets_module
from ..flows import api as flowapi
from ..flows.shape import Shape
from . import clients

# A row's `_meta` keys: this server's own namespace (MCP `_meta`, a reverse domain).
META = "io.kubed.selenium-flow"
JSON = "application/json"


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

