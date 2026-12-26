"""Who is calling: the workspace, the session it pins and the bearer; and the
middleware that refuses a refused workspace.

Whether a client reads resources is not decided here. ``Sf-Resources`` (or
``X-MCP-Resources``) and ``?resources=`` are kubed-mcp's (DLV-2), and so is
VS Code's default of off, by its table of known clients (DLV-15). The other
delivery inputs, Via among them, are kubed-mcp's too.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from urllib.parse import urlsplit

import anyio
from kubed.mcp import Middleware, ToolError
from kubed.mcp import request as mcp_request
from kubed.mcp.auth import Principal, get_access_token
from kubed.mcp.protocol import INVALID_PARAMS, MCPError
from kubed.mcp.request import Values

from .. import faults
from ..principal import ours
from ..urls import without_userinfo
from ..workspace.workspaces import Caller
from .failures import nameless


def request_values() -> tuple[Values, Values] | None:
    """(query params, headers) for the current request, or None off HTTP:
    quick-mcp's reader."""
    return mcp_request.request_values()


def principal() -> Principal | None:
    """Who this request's verified bearer is, or None on an open server."""
    try:
        token = get_access_token()
    except Exception:  # noqa: BLE001 - off a request there is no bearer
        return None
    return ours(getattr(token, "principal", None))


def caller() -> Caller:
    """Who is calling this MCP request: read once, here, and handed in.

    Off HTTP it is the stdio caller. A header a client sends that no reader
    here names, an old ``sf-carried-*`` one included, names nothing.
    """
    values = request_values()
    if values is None:
        return Caller.stdio()
    return replace(Caller.from_request(*values), principal=principal())


class Refused(Middleware):
    """Refuse every call, read and prompt that names a workspace whose config
    is refused (`workspace.config`), before anything it would do. A
    ``skill://`` read is not refused. A folder's listing and a completion are
    what the workspace holds too, so `LISTING` is refused as a read is: added
    before the first library, since kubed-mcp answers a library's completion
    in a middleware of its own.

    Here, where the name is read, so no tool or resource can forget to: a
    broken file may be one that locks the workspace, and ignoring it would
    unlock it. A caller that names no workspace, or names it badly, passes on
    to be answered as it would be.
    """

    def __init__(self, configs):
        self.configs = configs

    async def _refusal(self) -> Exception | None:
        if not self.configs.enabled:
            return None
        named = caller()
        if named.refusal is not None or not named.named:
            return None
        return await anyio.to_thread.run_sync(self.configs.refusal, named.named)

    async def on_call_tool(self, context, call_next):
        refusal = await self._refusal()
        if refusal is not None:
            name = context.message.name
            raise ToolError(f"Error calling tool {name!r}: {faults.message(refusal)}")
        return await call_next(context)

    async def on_read_resource(self, context, call_next):
        uri = str(getattr(context.message, "uri", ""))
        # The skill ships in the image and holds nothing of a workspace; it is
        # what tells a refused agent what to do.
        if urlsplit(uri).scheme == "skill":
            return await call_next(context)
        refusal = await self._refusal()
        if refusal is not None:
            uri = nameless(without_userinfo(uri))
            raise MCPError(
                code=INVALID_PARAMS,
                message=f"Error reading resource {uri!r}: {faults.message(refusal)}",
            )
        return await call_next(context)

    async def on_request(self, context, call_next):
        if context.method not in LISTING or _of_skill(context.message):
            return await call_next(context)
        refusal = await self._refusal()
        if refusal is not None:
            raise MCPError(code=INVALID_PARAMS, message=faults.message(refusal))
        return await call_next(context)

    async def on_get_prompt(self, context, call_next):
        refusal = await self._refusal()
        if refusal is not None:
            raise MCPError(code=INVALID_PARAMS, message=faults.message(refusal))
        return await call_next(context)


# The requests that list what a folder holds, as a read would: neither is a
# `resources/read`, so `on_read_resource` never sees them.
LISTING = ("resources/directory/read", "completion/complete")


def _of_skill(message) -> bool:
    """Whether a `LISTING` request is about a ``skill://`` address: the folder
    it lists, or the template it completes."""

    def field(of, name):
        return of.get(name) if isinstance(of, Mapping) else getattr(of, name, None)

    uri = field(message, "uri")
    if uri is None:
        uri = field(field(message, "ref"), "uri")
    return urlsplit(str(uri or "")).scheme == "skill"
