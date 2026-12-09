"""show(uri): draw one resource as an MCP App, keyed by its URI.

One tool and one shell for every view: the URI says which resource, `VIEWS`
says which component draws it, and the data is the resource's own content (its
JSON, a page's markdown text, or for one file its folder listing's entry).
read_resource has no app: it would draw a UI on every read the model makes.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import unquote

import anyio
from kubed.mcp import FastMCPError, NotFoundError, TextContent, ToolResult
from kubed.mcp.request import get_context
from kubed.mcp.skills import FolderNotFound

from ..core.annotations import reads
from ..http import files
from ..names import SERVER_NAME, plain_uri, retired_uri
from . import clients, timing
from .failures import nameless
from .scrubbed import owner

if TYPE_CHECKING:
    from ..workspace.workspaces import Caller

TOOL = "show"

FILES = "workspace://files"
FOLDERS = ("screenshots", "recordings")
DOWNLOADS = files.FOLDER_URI[files.DOWNLOADS]


class View(NamedTuple):
    """One URI form: how a URI is matched, what draws it, and whether it is
    drawn from its folder's listing entry instead of read whole (a single file,
    never its bytes)."""

    form: str
    pattern: re.Pattern[str]
    component: str
    entry: bool = False


def _exactly(form: str, component: str) -> View:
    return View(form, re.compile(re.escape(form)), component)


# First match wins, so a folder sits before the `{name}` row that would take
# it. Every URI the server serves has a row (tests/test_show_inventory.py).
VIEWS: tuple[View, ...] = (
    _exactly("workspace://current", "context"),
    # Control is a part like any other, drawn before the row that would take it.
    _exactly("workspace://current/control", "document"),
    View(
        "workspace://current/{part}",
        re.compile(r"workspace://current/[^/]+"),
        "document",
    ),
    _exactly("workspace://site-data", "sites"),
    View(
        "workspace://site-data/{site}",
        re.compile(r"workspace://site-data/[^/]+"),
        "site",
    ),
    _exactly(FILES, "files"),
    *(_exactly(f"{FILES}/{folder}", "folder") for folder in FOLDERS),
    *(
        View(
            f"{FILES}/{folder}/{{name}}",
            re.compile(rf"{FILES}/{folder}/[^/]+"),
            "file",
            entry=True,
        )
        for folder in FOLDERS
    ),
    View(f"{FILES}/{{name}}", re.compile(rf"{FILES}/[^/]+"), "file", entry=True),
    _exactly(DOWNLOADS, "folder"),
    View(
        f"{DOWNLOADS}/{{name}}",
        re.compile(rf"{re.escape(DOWNLOADS)}/[^/]+"),
        "file",
        entry=True,
    ),
    _exactly("flow://flows", "flows"),
    View("flow://flows/{name}", re.compile(r"flow://flows/[^/]+"), "flow"),
    _exactly("flow://schema", "document"),
    # The console and network narrow by path (CAP-44); the fixed network forms
    # sit before the request row, which would take `failed` for an id.
    _exactly("workspace://console", "console"),
    View(
        "workspace://console/{level}",
        re.compile(r"workspace://console/[^/?]+"),
        "console",
    ),
    View(
        "workspace://console/{level}/{pages}",
        re.compile(r"workspace://console/[^/?]+/[^/?]+"),
        "console",
    ),
    _exactly("workspace://network", "network"),
    _exactly("workspace://network/failed", "network"),
    _exactly("workspace://network/xhr", "network"),
    View(
        "workspace://network/{filter}/{pages}",
        re.compile(r"workspace://network/[^/?]+/[^/?]+"),
        "network",
    ),
    View(
        "workspace://network/{id}",
        re.compile(r"workspace://network/[^/?]+"),
        "request",
    ),
    # A named session, its capture, site data and downloads, as the caller's
    # own are drawn.
    View(
        "session://{name}/console",
        re.compile(r"session://[^/?]+/console"),
        "console",
    ),
    View(
        "session://{name}/console/{level}",
        re.compile(r"session://[^/?]+/console/[^/?]+"),
        "console",
    ),
    View(
        "session://{name}/console/{level}/{pages}",
        re.compile(r"session://[^/?]+/console/[^/?]+/[^/?]+"),
        "console",
    ),
    View(
        "session://{name}/network",
        re.compile(r"session://[^/?]+/network"),
        "network",
    ),
    View(
        "session://{name}/network/failed",
        re.compile(r"session://[^/?]+/network/failed"),
        "network",
    ),
    View(
        "session://{name}/network/xhr",
        re.compile(r"session://[^/?]+/network/xhr"),
        "network",
    ),
    View(
        "session://{name}/network/{filter}/{pages}",
        re.compile(r"session://[^/?]+/network/[^/?]+/[^/?]+"),
        "network",
    ),
    View(
        "session://{name}/network/{id}",
        re.compile(r"session://[^/?]+/network/[^/?]+"),
        "request",
    ),
    View(
        "session://{name}/site-data",
        re.compile(r"session://[^/?]+/site-data"),
        "sites",
    ),
    View(
        "session://{name}/site-data/{site}",
        re.compile(r"session://[^/?]+/site-data/[^/]+"),
        "site",
    ),
    View(
        "session://{name}/downloads",
        re.compile(r"session://[^/?]+/downloads"),
        "folder",
    ),
    View(
        "session://{name}/downloads/{file}",
        re.compile(r"session://[^/?]+/downloads/[^/]+"),
        "file",
        entry=True,
    ),
    # One key of a named session's context, after every literal path under it.
    View(
        "session://{name}/control",
        re.compile(r"session://[^/?]+/control"),
        "document",
    ),
    View(
        "session://{name}/{part}",
        re.compile(r"session://[^/?]+/[^/?]+"),
        "document",
    ),
    View("session://{name}", re.compile(r"session://[^/?]+"), "context"),
    # There is no single-secret resource; the app looks closer by itself.
    _exactly("secret://secrets", "secrets"),
    # Every skill under the server's namespace, not only the one it started with.
    View(
        f"skill://{SERVER_NAME}/{{skill}}/{{path}}",
        re.compile(rf"skill://{re.escape(SERVER_NAME)}/[^/]+/.+"),
        "document",
    ),
)
SHOWABLE = tuple(view.form for view in VIEWS)

# Claude drops a tool result over ~150k characters, and the app then never gets
# its data: a flow may be 1 MiB of YAML and a listing is unbounded.
MAX_SHOWN = 100_000
# A console or network view draws at most this many rows, newest first, and
# fewer when they would not fit `MAX_SHOWN`: a chatty page logs a thousand, and
# `show` must never refuse its own drill-down. `count` still says how many
# there are, so the view can say what it left out.
SHOWN_ROWS = 200
ROWS = {"console": "entries", "network": "requests"}
# What the result spends besides its rows: the envelope and the model's line.
ENVELOPE = 1_000

# What a listing's `count` counts, for the model's line.
NOUNS = {
    "files": "kept file",
    "folder": "file",
    "flows": "flow",
    "secrets": "secret",
    "console": "entry",
    "network": "request",
}


def row_for(uri: str) -> View:
    """The row that draws ``uri``, or a ValueError naming every form."""
    retired_uri(uri)
    for view in VIEWS:
        if view.pattern.fullmatch(uri):
            return view
    raise ValueError(f"{nameless(uri)} has no view; show draws {', '.join(SHOWABLE)}")


def view_for(uri: str) -> str:
    return row_for(uri).component


def summary(uri: str, component: str, data) -> str:
    """One line for the model: what the person is now looking at."""
    count = data.get("count") if isinstance(data, dict) else None
    if component in NOUNS and isinstance(count, int):
        noun = NOUNS[component]
        if count != 1:
            noun = noun[:-1] + "ies" if noun.endswith("y") else noun + "s"
        return f"Showing {uri} to the person: {count} {noun}."
    return f"Showing {uri} to the person ({component})."


# The one text type `show` hands a view as it is: a document is drawn from it.
MARKDOWN = "text/markdown"

DESCRIPTION = (
    "Draw any resource this server serves - a workspace://, session://, flow://, "
    "secret:// or skill:// URI: any URI it lists, or one a skill page names - "
    "for the person to see. For you to read one, read the resource instead. "
    "The view the person is looking at is shared with you as context."
)


def _preformatted(text: str) -> str:
    """Text as markdown of one code block, so a document draws it as it is: a
    YAML comment is not a heading. The fence outruns any backticks inside."""
    runs = re.findall(r"`+", text)
    fence = "`" * max(3, 1 + max(map(len, runs), default=0))
    body = text if text.endswith("\n") else text + "\n"
    return f"{fence}\n{body}{fence}\n"


async def _content(uri: str):
    """A resource as a view takes it: markdown as its text, JSON as its JSON,
    and any other text as one preformatted block. FastMCP serves a skill file
    whose type is not ``text/*`` as bytes, so text is what decodes."""
    try:
        result = await get_context().fastmcp.read_resource(uri)
    except FolderNotFound as folder:
        raise ValueError(folder.miss) from None
    except NotFoundError:
        raise ValueError(f"no resource at {nameless(uri)!r}") from None
    except FastMCPError as missed:
        # A library's miss with its reason (RES-24), an MCP error carrying its
        # `error`, quotes the URI as sent, which can name a sub-session (WS-82).
        if getattr(missed, "error", None) is None:
            raise
        raise ValueError(nameless(str(missed))) from None
    item = result.contents[0]
    content = item.content
    kind = getattr(item, "mime_type", None) or ""
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(
                f"{nameless(uri)} is not a resource show can draw"
            ) from None
    if not isinstance(content, str):
        raise ValueError(f"{nameless(uri)} is not a resource show can draw")
    if kind.startswith(MARKDOWN):
        return content
    try:
        return json.loads(content)
    except ValueError:
        return _preformatted(content)


def newest(data, key: str):
    """``data`` with only the newest of its ``key`` rows that fit, at most
    `SHOWN_ROWS`; the rows come newest first. Sized as `show` sizes them."""
    rows = data.get(key) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return data
    spent = ENVELOPE + len(json.dumps({**data, key: []}))
    kept = []
    for row in rows[:SHOWN_ROWS]:
        spent += len(json.dumps(row)) + 2  # its comma and space
        if spent > MAX_SHOWN:
            break
        kept.append(row)
    return data if len(kept) == len(rows) else {**data, key: kept}


async def _entry(uri: str, read=_content) -> dict:
    """One file, as its folder's listing describes it: never its bytes. The
    listing never opens a browser, and a download's costs the Grid call the
    Downloads view already makes. ``read`` reads the listing: a library
    folder's comes from its data, since it reads only as its index."""
    listing_uri, _, leaf = uri.rpartition("/")
    listing = await read(listing_uri)
    name = unquote(leaf)
    files = listing.get("files", []) if isinstance(listing, dict) else []
    found = next(
        (f for f in files if isinstance(f, dict) and f.get("name") == name), None
    )
    if found is None:
        raise ValueError(
            f"no file at {nameless(uri)}. {nameless(listing_uri)} lists what there is"
        )
    return found


async def _drawn(workspaces, uri: str, data: Callable[[Caller], dict]) -> dict:
    """A folder's data for the caller, checked for secrets as a read of
    ``uri`` is: with the secrets of the session it names (`scrubbed.owner`),
    so a named session's downloads are scrubbed as that session's. A folder
    reads only as its `_index.md`, whose rows are not what its view draws, so
    the view gets the data the index was made from."""
    caller = clients.caller()  # on the request, before the thread

    def drawn() -> dict:
        name = owner(workspaces, caller, uri)
        return workspaces.scrubbed(name, functools.partial(data, caller))

    return await anyio.to_thread.run_sync(drawn)


# A folder `show` draws from its data: its address, or a pattern whose named
# groups are arguments of the data (`session://<name>/downloads`).
Folders = Mapping["str | re.Pattern[str]", Callable[..., dict]]


def _folder_of(folders: Folders, uri: str) -> Callable[[Caller], dict] | None:
    """The data `show` draws for the folder at ``uri``, or None for a URI
    that is no library folder. A group is decoded, as a library's hook gets
    its variables."""
    if uri in folders:
        return folders[uri]
    for key, data in folders.items():
        found = key.fullmatch(uri) if isinstance(key, re.Pattern) else None
        if found:
            named = {k: unquote(v) for k, v in found.groupdict().items()}
            return functools.partial(data, **named)
    return None


def register(
    mcp,
    app_config,
    workspaces,
    folders: Folders | None = None,
) -> set[str]:
    """Register `show`, timed as a call on ``workspaces`` (RUN-32).

    ``folders`` is keyed by folder address, or by a pattern of one, the data
    `show` draws for it: a library folder reads only as its index
    (`flow://flows`).
    """
    folders = dict(folders or {})

    async def read(uri: str):
        """What ``uri`` holds: a folder's data, or the resource's content."""
        data = _folder_of(folders, uri)
        if data is not None:
            return await _drawn(workspaces, uri, data)
        return await _content(uri)

    @mcp.tool(
        name=TOOL,
        description=DESCRIPTION,
        app=app_config,
        annotations=reads("Show a resource"),
    )
    @timing.timed(workspaces, TOOL)
    async def show(uri: str) -> ToolResult:
        # Copied from text written behind a gateway, it may carry the prefix:
        # drawn, and answered in `structured_content`, as the plain address.
        uri = plain_uri(uri)
        view = row_for(uri)
        component = view.component
        if _folder_of(folders, uri) is not None:
            data = await read(uri)
        else:
            data = await (_entry(uri, read) if view.entry else _content(uri))
        if component in ROWS:
            data = newest(data, ROWS[component])
        payload = {"component": component, "uri": uri, "data": data}
        # Sent once, as structured content: a plain dict would go out as a JSON
        # text block too. The model's text is one line saying what was shown.
        text = summary(uri, component, data)
        size = len(
            json.dumps(
                {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": payload,
                }
            )
        )
        if size > MAX_SHOWN:
            raise ValueError(
                f"{nameless(uri)} is too large to draw here ({size} characters); "
                "read it with the resource instead"
            )
        return ToolResult(
            content=[TextContent(type="text", text=text)], structured_content=payload
        )

    return {TOOL}
