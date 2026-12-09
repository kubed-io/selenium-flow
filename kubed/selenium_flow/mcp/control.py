"""Tell the agent, on its own results, that a person has control of its browser.

A middleware adds a notice to a tool's result, as text and as a ``control``
field in its structured content, or to its error. Claude Code shows a model
only the structured content of a result that has some, so a notice in text
alone is never seen on a success. The HTTP surface carries none. A caller that
names no workspace hears nothing.

- While a person asks or holds: `Controls.notice`, naming the address to read.
- Once they hand back: the first result says what they did (`back_notice`,
  read by `Workspaces.handed_back`), once. A summary that cannot be read
  leaves the call's own answer as it is, and the next result says it.
- A refusal (`faults.Controlled`) is the notice itself: it gains where to wait,
  `Read <address>?wait=60s for the hand-back.` So does a flow step's
  (`refused_step`), which `run_flow` answers in its report.

A refusal, and a failed call that gains a notice, answer an ``is_error``
result rather than raising: kubed-mcp's gateway writer, outside this, writes
a returned result's text with the request's prefix and passes a raised error
unwritten, so the address it names would not read behind a prefix.
"""

from __future__ import annotations

import asyncio
import functools
import logging

import anyio
import anyio.lowlevel
from kubed.mcp import Middleware, TextContent, ToolError, ToolResult

from .. import faults
from ..faults import Controlled
from ..live.control import REFUSAL_WAIT, WAIT_FOR, Controls, back_notice, handed
from ..workspace import sessions
from ..workspace.sessions import control_address
from . import clients

log = logging.getLogger(__name__)


def wait_for(refused: Controlled, own: str | None) -> str:
    """The sentence a refusal gains over MCP: where to wait for the hand-back
    of the session it refused, named from the caller's ``own`` (LIVE-24)."""
    address = control_address(refused.key, own, wait=REFUSAL_WAIT)
    return WAIT_FOR.format(address=address)


def refused_step(own: str | None):
    """What a flow step refused for control says over MCP (`engine.Hooks`'
    ``refused``): the refusal, then `wait_for`."""

    def said(refused: Controlled) -> str:
        return f"{faults.message(refused)} {wait_for(refused, own)}"

    return said


def _failed(text: str) -> ToolResult:
    """A failed call's answer, as FastMCP would send its error."""
    return ToolResult(content=[TextContent(type="text", text=text)], is_error=True)


class Notices(Middleware):
    """``workspaces`` (`Workspaces.reading`, `own` and `handed_back`,
    duck-typed) says which session a call is about: control covers one
    session (LIVE-42), so a result carries the notice of its own. Without it,
    the workspace's default, and nothing to read a hand-back with."""

    def __init__(self, controls: Controls, workspaces=None):
        self.controls = controls
        self.workspaces = workspaces

    def key_for(self, caller, named: str | None) -> str | None:
        """The key of the session ``caller`` reaches, naming ``named`` or its
        pin; None for a name that cannot be read or a session that does not
        exist (a refused call says that itself). Reads the store, so off the loop."""
        if caller.refusal is not None or not caller.named:
            return None
        if self.workspaces is None:
            return caller.named
        try:
            return self.workspaces.reading(caller, named)
        except Exception:  # noqa: BLE001 - the call said why, or will
            return None

    def own_for(self, caller, named: str | None, key: str) -> str | None:
        """The key of ``caller``'s own session, which the addresses are named
        from (`sessions.control_address`). Off the loop."""
        if self.workspaces is None:
            return None
        try:
            return self.workspaces.own(caller, named, key)
        except Exception:  # noqa: BLE001 - "" names the session by its name
            return ""

    @staticmethod
    def _named(context) -> str | None:
        named = (context.message.arguments or {}).get("session")
        return named if isinstance(named, str) else None

    async def _whose(self, context) -> tuple[str, str | None] | None:
        """The key the call is about and the caller's own, read off the loop."""
        caller, named = clients.caller(), self._named(context)

        def whose():
            key = self.key_for(caller, named)
            return None if key is None else (key, self.own_for(caller, named, key))

        return await anyio.to_thread.run_sync(whose)

    async def _refused(self, context, exc: ToolError) -> ToolResult:
        """The refusal, and the address that waits for its hand-back."""
        refused: Controlled = exc.__cause__
        own = None
        if refused.key:
            caller, named = clients.caller(), self._named(context)
            own = await anyio.to_thread.run_sync(
                self.own_for, caller, named, refused.key
            )
        return _failed(f"{exc} {wait_for(refused, own)}")

    async def _notice(self, context, *, failed: bool = False) -> dict | None:
        # Read at the call's end, so a call in flight when a person asked
        # carries it.
        if self.controls.quiet():
            return None
        whose = await self._whose(context)
        if whose is None:
            return None
        key, own = whose
        # On the loop, where the episodes live.
        notice = self.controls.notice(key, control_address(key, own))
        if notice is not None:
            return notice
        episode = self.controls.unsaid(key)
        if episode is None:
            return None
        told = {
            "failed": failed,
            "ended_here": context.message.name == "end_browser",
        }
        if self.workspaces is None:
            return back_notice(episode, {"ended": episode.ended}, **told)
        try:
            summary = await anyio.to_thread.run_sync(
                functools.partial(
                    self.workspaces.handed_back,
                    key,
                    handed(episode),
                    surface="mcp",
                    own=own,
                )
            )
            # The thread runs to its end however the call went; a cancel
            # that came meanwhile lands here, not after the summary is spent.
            await anyio.lowlevel.checkpoint_if_cancelled()
        except asyncio.CancelledError:
            # Nobody was told: the next result says it.
            self.controls.put_back(key, episode)
            raise
        except Exception as exc:  # noqa: BLE001 - the call's own answer stands
            # A scrub failing closed, or the store: never this call's error.
            # By type, as `handed_back`'s own lines: the text may quote a value.
            log.warning(
                "the hand-back for %s could not be read; the next result says it: %s",
                sessions.logged(key), type(exc).__name__,
            )
            self.controls.put_back(key, episode)
            return None
        return back_notice(episode, summary, **told)

    async def on_call_tool(self, context, call_next):
        try:
            result = await call_next(context)
        except ToolError as exc:
            if isinstance(exc.__cause__, Controlled):
                return await self._refused(context, exc)
            notice = await self._notice(context, failed=True)
            if notice is None:
                raise
            return _failed(f"{exc}\n\n{notice['hint']}")
        if not isinstance(result, ToolResult):
            return result  # not a result: nothing to say it on
        notice = await self._notice(context)
        if notice is None:
            return result
        # A new result rather than an edit: one made from a wire result answers
        # with that result whatever is changed on it.
        return ToolResult(
            content=[*result.content, TextContent(type="text", text=notice["hint"])],
            structured_content={**(result.structured_content or {}), "control": notice},
            meta=result.meta,
            is_error=result.is_error,
        )
