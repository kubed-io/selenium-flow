"""Suggestions for a name a person is filling in.

VS Code asks for completions when a person opens a resource template or picks a
prompt. Flow names are suggested from the catalogue, read for the caller who
asked, so a suggestion is always one that caller could read.

Every template is a library's (`flow://`, `workspace://`, `session://`), so
kubed-mcp completes it from its folder (RES-12), and it never reaches this
handler; what is left here is the prompts' arguments.
"""

from __future__ import annotations

import logging

import anyio
from kubed.mcp.protocol import PromptReference

from ..faults import Traceback
from ..flows import api as flowapi
from ..workspace.sites import SitesRule
from . import clients

log = logging.getLogger(__name__)

# Flow names come from the catalogue itself: flow://flows is a folder.
FLOW_NAMES = "flows"

# Which (prompt, argument) pairs ask for which names.
PROMPTS = {("repair_flow", "flow"): FLOW_NAMES}


async def _flow_names(store) -> list[str]:
    if store is None:
        return []
    library = clients.caller().library  # on the request, before the thread
    try:
        # Names only, so no mark is read and no config is.
        listing = await anyio.to_thread.run_sync(
            flowapi.catalogue, store, library, SitesRule.EVERYWHERE
        )
    except Exception as exc:  # noqa: BLE001 - no names is still an answer
        log.debug("no flow completions:\n%s", Traceback(exc))
        return []
    return [str(entry["name"]) for entry in listing["flows"]]


def register(mcp, flows=None) -> None:
    """Answer `completion/complete` for a prompt's flow name; ``flows`` is
    the flow store, None when flows are off.

    Through FastMCP's own server, `mcp.server`: QuickMCP does not pass its
    completion handler through.
    """
    server = mcp.server

    @server.completion
    async def complete(reference, argument, context):
        source = None
        if isinstance(reference, PromptReference):
            source = PROMPTS.get((reference.name, argument.name))
        if source is None:
            return None
        names = await _flow_names(flows)
        typed = (argument.value or "").lower()
        return [name for name in names if typed in name.lower()]
