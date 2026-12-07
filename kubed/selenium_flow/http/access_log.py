"""uvicorn's access log, with every request named by the route that serves it."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from starlette.routing import compile_path

if TYPE_CHECKING:
    from kubed.mcp import Logs


class RouteTemplates(logging.Filter):
    """Rewrites uvicorn's access line to the route template that answered.

    A workspace name rides in the query and in paths, and it is the address of
    a browser; a signed link's ``sig`` opens a file. So the line says
    ``/admin/workspaces/{key}/history``, and a path no route serves keeps only
    its first segment. Method and status stay.
    """

    def __init__(self, routes=()):
        super().__init__()
        self.templates: list[tuple[re.Pattern, str]] = []
        self.serve(routes)

    def serve(self, routes) -> None:
        """Learn ``routes`` (a Starlette app's), in the order Starlette tries them."""
        self.templates = list(self._learn(routes, ""))

    def _learn(self, routes, prefix: str):
        for route in routes:
            path = getattr(route, "path", None)
            if path is None:
                continue
            inner = getattr(route, "routes", None)
            if inner is not None:  # a Mount: its routes hang under its path
                yield from self._learn(inner, prefix + path)
                continue
            regex, template, _ = compile_path(prefix + path)
            yield regex, template

    def matched(self, path: str) -> str | None:
        """The template of the first route that matches ``path``, or None."""
        for regex, template in self.templates:
            if regex.match(path):
                return template
        return None

    def template(self, target: str) -> str:
        path = target.split("?", 1)[0]
        found = self.matched(path)
        if found is not None:
            return found
        first, _, rest = path.lstrip("/").partition("/")
        return f"/{first}/…" if rest else f"/{first}"

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(record.msg, str)
            and "WebSocket %s" in record.msg
            and isinstance(args, tuple)
            and len(args) >= 2
            and isinstance(args[1], str)
        ):
            # uvicorn's own WebSocket lines (on uvicorn.error): the path, query
            # and all, which for the live view is a workspace and a signed link.
            record.args = (args[0], self.template(args[1]), *args[2:])
        elif (
            record.name == "uvicorn.access"
            and isinstance(args, tuple)
            and len(args) >= 3
            and isinstance(args[2], str)
        ):
            record.args = (*args[:2], self.template(args[2]), *args[3:])
        return True


def quiet(app, logs: Logs) -> RouteTemplates:
    """Log ``app``'s route templates in uvicorn's access log and in its
    WebSocket lines (on ``uvicorn.error``), one filter however often it boots —
    the last app booted is the one being served. Returns that filter.

    Attached through kubed-mcp's ``Logs``, which owns those loggers' levels
    (``uvicorn.access`` is one of its traffic loggers)."""
    names = ("uvicorn.access", "uvicorn.error")
    found = next(
        (
            f
            for n in names
            for f in logging.getLogger(n).filters
            if isinstance(f, RouteTemplates)
        ),
        None,
    )
    if found is None:
        found = RouteTemplates(app.routes)
    else:
        found.serve(app.routes)
    for name in names:
        logs.filter(name, found)
    return found
