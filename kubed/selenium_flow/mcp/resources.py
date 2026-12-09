"""The workspace status, as a resource.

It is state to read, not an action to perform, so a client can pull it into
context without spending a tool call. A client that cannot read resources reads
it through kubed-mcp's `read_resource` (DLV-6), at the same URI; for a binary
file that tool reads, `where_linked` says where its link is listed.
"""

from __future__ import annotations

import re

# `WorkspaceLibrary.wait_cap` is this, inherited: importing it here is circular.
from kubed.mcp.resources import Library

from ..site_data import snapshot as site_data
from ..workspace.workspaces import Caller, Workspaces

RESOURCE_URI = "workspace://current"

CAPTURE_KEPT = (
    "What was captured is the workspace's, not the browser's: it stays readable "
    "after the session ends, until capture.ttl passes with nothing new or a "
    "new browser opens without capture; an open_session that joins keeps it."
)

DESCRIPTION = (
    "The workspace this client named, and your own session (browser) in it. "
    "Any session, by name, is session://{name}.\n\n"
    "Returns the workspace name, which browser it is, the page it is on, the "
    "window size as WxH, whether it is inside a frame, and whether a session is "
    "currently open (live). Read it before judging anything about layout — the "
    "window is not a fixed size and is what decides whether something is "
    "off-screen.\n\n"
    "grid_timeout is how many seconds the Grid lets a session in this "
    "workspace sit idle before it ends it; every call starts that clock "
    "again.\n\n"
    "capture says whether this workspace's browsers capture their console and "
    "network (open_session(capture=true)); capturing is whether that is "
    "happening right now \u2014 false while it is paused, until the next call; "
    "captured counts what was kept since the last navigation. " + CAPTURE_KEPT + "\n\n"
    "config is this workspace's own settings, each with its value and its "
    "source (default or workspace). Only an admin changes them, at config_url "
    "when the server has one.\n\n"
    "control is who holds the browser now: {holder: agent}, or {holder: "
    "person, state, who, since} while a person has asked for control "
    "(requested) or has it (held); a call that would change the page is "
    "refused until they hand back.\n\n"
    "tags maps each tag in use on this workspace's flows, and the global flows "
    "it is offered, to how many carry it: reuse one when you tag a flow.\n\n"
    "Reading this never opens a browser: live is false when no session is open."
)

PART_DESCRIPTION = (
    "One key of workspace://current, as {workspace, <part>: value}: for "
    "instance workspace://current/url or workspace://current/grid_timeout. It "
    "is null when the workspace has nothing for that key. A name that is not a "
    "key is refused, and the refusal lists them. Built as workspace://current "
    "is, and reading it never opens a browser."
)


CONTROL_DESCRIPTION = (
    "Who holds your session's browser now, as {workspace, control}: "
    "{holder: agent}, or {holder: person, state, who, since} while a person "
    "has asked for control (requested) or has it (held). With ?wait=60s "
    "(or 1500ms, 2m, bare seconds) it answers when that changes, or at the "
    f"wait's end, cut to {Library.wait_cap:g} s; with nobody in control it "
    "answers at once. "
    "Reading it never opens a browser."
)


# A file in Files, one of its folders, or a session's downloads: a library
# folder, read as its index (Decided 11), the one that holds the file.
IN_FOLDER = re.compile(
    r"(workspace://files(?:/screenshots|/recordings)?"
    r"|session://(?:[^/?]+/)?downloads)/[^/?]+"
)


def where_linked(uri: str) -> str | None:
    """Where the link of the binary file at ``uri`` is listed, or None.

    kubed-mcp's `read_resource` says it after "Not returned: binary content is
    not text." in place of bytes a model cannot use (DLV-6).
    """
    found = IN_FOLDER.fullmatch(uri)
    if found is None:
        return None
    return (
        f"Read {found.group(1)}/_index.md for this file's link, which any HTTP "
        "client can download."
    )


CONSOLE_DESCRIPTION = (
    "What the page logged since the last navigation, newest first: errors, "
    "warnings, info, and uncaught exceptions with where they were thrown. "
    "workspace://console/error or /warn narrows it; a second segment, as in "
    "workspace://console/all/2 (up to 5), reaches back over earlier pages. "
    "debug entries are counted, not kept. dropped, when "
    "present, counts events lost in a flood, so some may be missing. Present "
    "only for a workspace opened with open_session(capture=true); otherwise it "
    "says so. Reading this never opens a browser. " + CAPTURE_KEPT + " This is "
    "your own session's; session://{name}/console is another's."
)

NETWORK_DESCRIPTION = (
    "Requests the page made since the last navigation, newest first, each with "
    "an id: method, URL, status, type, size and time. "
    "workspace://network/failed or /xhr narrows it; a second segment, as in "
    "workspace://network/all/2 (up to 5), reaches back. Successful "
    "stylesheets, images, fonts, scripts and media are counted, not kept; "
    "dropped, when present, counts events lost in a flood; unmasked, "
    "credentials too long to mask, which an echo may show. "
    "workspace://network/{id} shows one with its headers; network_body(id) "
    "fetches its response body while the browser lives. Credentials are shown "
    "as \u2022\u2022\u2022. " + CAPTURE_KEPT + " This is your own session's; "
    "session://{name}/network is another's."
)

REQUEST_DESCRIPTION = (
    "One captured request in full: its headers (authorization, cookies and any "
    "secret you typed shown as \u2022\u2022\u2022), status, timing and size. "
    "network_body(id) fetches its response body. This is your own session's; "
    "session://{name}/network/{id} is another's, and network_body(id, "
    "session=name) fetches its body."
)

SITE_DESCRIPTION = (
    "What your session's last save_site_data holds: one entry per site with "
    "counts, never a value; the sites the workspace went to come first. Every "
    "browser this session opens has it back before open_session returns.\n\n"
    "workspace://site-data/{site} shows one site in full; "
    "session://{name}/site-data is another session's. Reading this never "
    "opens a browser."
)

ONE_SITE_DESCRIPTION = (
    "One site's saved data: its cookies, and the localStorage and sessionStorage "
    "of each of its origins. "
    "An httpOnly cookie's value is shown as \u2022\u2022\u2022; nothing else is "
    "hidden. The site is a host from the workspace://site-data listing. This "
    "is your own session's; session://{name}/site-data/{site} is another's."
)


SESSION_DESCRIPTION = (
    "One session of this workspace, by name: the same answer as "
    "workspace://current, for that session instead of yours; "
    "workspace://current's sessions lists every session, first one first. Its "
    "console, network, site data and downloads are session://{name}/console, "
    "/network, /site-data and /downloads. A name with no session is not "
    "found. Reading this never opens a browser."
)

NOT_FOUND = " A name with no session is not found."

SESSION_CONTROL_DESCRIPTION = (
    "Who holds one session's browser now, by name, as "
    "workspace://current/control says it of yours, and waits the same with "
    "?wait=." + NOT_FOUND
)

SESSION_PART_DESCRIPTION = (
    "One key of a session's context, by name, as workspace://current/{part} "
    "reads yours: session://{name}/url or session://{name}/control. It is "
    "null when the session has nothing for that key; a name that is not a key "
    "is refused, and the refusal lists them. Reading it never opens a "
    "browser." + NOT_FOUND
)

SESSION_CONSOLE_DESCRIPTION = (
    "One session's console, by name, as workspace://console reads yours: "
    "session://{name}/console/error and /console/all/2 narrow it the same, "
    "and it needs "
    "open_session(session=name, capture=true)." + NOT_FOUND
)

SESSION_NETWORK_DESCRIPTION = (
    "One session's requests, by name, as workspace://network lists yours, "
    "narrowed the same: session://{name}/network/failed, /xhr and "
    "/network/all/2. session://{name}/network/{id} shows one "
    "with its headers; network_body(id, session=name) fetches its response "
    "body while the browser lives." + NOT_FOUND
)

SESSION_REQUEST_DESCRIPTION = (
    "One of a session's captured requests in full, by name, as "
    "workspace://network/{id} shows yours. network_body(id, session=name) "
    "fetches its response body." + NOT_FOUND
)

SESSION_SITE_DESCRIPTION = (
    "What one session's last save_site_data holds, by name, as "
    "workspace://site-data lists yours: counts, never a value. "
    "session://{name}/site-data/{site} shows one site in full. Reading this "
    "never opens a browser." + NOT_FOUND
)

SESSION_ONE_SITE_DESCRIPTION = (
    "One site of a session's saved data, by name, as "
    "workspace://site-data/{site} shows yours; httpOnly values masked. The "
    "site is a host from the session://{name}/site-data listing." + NOT_FOUND
)


def site_listing(
    workspaces: Workspaces, caller: Caller, base: str = site_data.LIST_URI
) -> dict:
    """``workspace://site-data`` of the caller's session: its saved data, and
    its own history for the ordering. Reads the record; never opens a browser.
    ``base`` is the URI it is read at."""
    key = workspaces.reading(caller)
    record = workspaces.store.get(key)
    if record is None:
        return site_data.view({}, base=base)
    return site_data.view(record.site_data, workspaces.history(key), base)


def one_site(
    workspaces: Workspaces, caller: Caller, site: str, base: str = site_data.LIST_URI
) -> dict:
    """``workspace://site-data/{site}``, or a ValueError that says where to look."""
    record = workspaces.store.get(workspaces.reading(caller))
    found = site_data.site_view(record.site_data if record else {}, site, base)
    if found is None:
        raise ValueError(
            f"no saved data for {site!r}: {site_data.SITE_LISTINGS}"
        )
    return found
