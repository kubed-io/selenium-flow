"""Suggestions for a name a person is filling in.

VS Code asks for completions when a person opens a resource template or picks a
prompt. Flow and file names are suggested from what lists them, read for the
caller who asked, so a suggestion is always one that caller could read.

A library's template (`flow://flows/{name}`) is completed by kubed-mcp from its
folder (RES-12), and never reaches this handler; the rows below are the
templates still served as the server's own resources.
"""

from __future__ import annotations

import json
import logging

import anyio
from kubed.mcp.protocol import PromptReference, ResourceTemplateReference

from ..faults import Traceback
from ..flows import api as flowapi
from . import clients

log = logging.getLogger(__name__)

# What each name is completed from: the listing resource, the key of its list,
# and the key of a name inside one entry.
FILE_NAMES = ("workspace://files", "files", "name")
SCREENSHOT_NAMES = ("workspace://files/screenshots", "files", "name")
DOWNLOAD_NAMES = ("session://downloads", "files", "name")
# Flow names come from the catalogue itself: flow://flows is a folder.
FLOW_NAMES = "flows"

# Which (reference, argument) pairs ask for which names.
TEMPLATES = {
    ("workspace://files/{name}", "name"): FILE_NAMES,
    ("workspace://files/screenshots/{name}", "name"): SCREENSHOT_NAMES,
    ("session://downloads/{name}", "name"): DOWNLOAD_NAMES,
}
PROMPTS = {("repair_flow", "flow"): FLOW_NAMES}


async def _flow_names(store) -> list[str]:
    if store is None:
        return []
    library = clients.caller().library  # on the request, before the thread
    try:
        listing = await anyio.to_thread.run_sync(flowapi.catalogue, store, library)
    except Exception as exc:  # noqa: BLE001 - no names is still an answer
        log.debug("no flow completions:\n%s", Traceback(exc))
        return []
    return [str(entry["name"]) for entry in listing["flows"]]


async def _names(mcp, source) -> list[str]:
    uri, collection, key = source
    try:
        result = await mcp.read_resource(uri)
        listing = json.loads(result.contents[0].content)
    except Exception as exc:  # noqa: BLE001 - no names is still an answer
        log.debug("no completions from %s:\n%s", uri, Traceback(exc))
        return []
    return [str(entry[key]) for entry in listing.get(collection, []) if key in entry]


def register(mcp, flows=None) -> None:
    """Answer `completion/complete` for flow and file names; ``flows`` is the
    flow store, None when flows are off.

    Through FastMCP's own server, `mcp.server`: QuickMCP passes neither its
    completion handler nor its `read_resource` through.
    """
    server = mcp.server

    @server.completion
    async def complete(reference, argument, context):
        if isinstance(reference, ResourceTemplateReference):
            source = TEMPLATES.get((reference.uri, argument.name))
        elif isinstance(reference, PromptReference):
            source = PROMPTS.get((reference.name, argument.name))
        else:
            source = None
        if source is None:
            return None
        if source == FLOW_NAMES:
            names = await _flow_names(flows)
        else:
            names = await _names(server, source)
        typed = (argument.value or "").lower()
        return [name for name in names if typed in name.lower()]
