"""The response shapes and hand-written schemas the OpenAPI document assembles.

Data only: the half with nothing to introspect. Request schemas come from the
MCP tools (``builder.py``). Here are the ops endpoints' answers and the
``/flows``, ``/files``, secrets and site-data operations, which carry documents
and names instead of an action's arguments. What each browser action returns
is a column of its row in ``core/capabilities.py``.
"""

from __future__ import annotations

from ..core.capabilities import (
    CAPABILITIES,
    CLEARED_HINT,
    FLOWS_HINT,
    MAIN_HINT,
    MAIN_MOVED_HINT,
    OFF_SITES_HINT,
    PAGE_HINT,
    REOPENED_HINT,
    SESSION_ENTRY,
    SITE_DATA_HINT,
)
from ..flows import places, tags
from ..flows.document import PARAMETERS_DESCRIPTION, PARAMETERS_EXAMPLE

# Each capability's `response` column by name, plus the workspace status.
RESPONSES = {
    **{row.name: row.response for row in CAPABILITIES},
    # What `GET /browser` and `workspace://current` answer with.
    "current_workspace": {
        "type": "object",
        "properties": {
            "workspace": {"type": "string", "description": "The name you called with."},
            "session": {
                "type": "string",
                "description": "The session this describes: yours, by its name.",
            },
            "main": {
                "type": "boolean",
                "description": (
                    "Whether this session heads the workspace's list, which makes"
                    " it main: only its place in the list."
                ),
            },
            "sessions": {
                "type": "array",
                "description": (
                    "Every session of the workspace, in list order: the first is main."
                ),
                "items": SESSION_ENTRY,
            },
            "named_by": {
                "type": "string",
                "enum": ["header", "query", "stdio", "request"],
                "description": "Which mechanism supplied the name.",
            },
            "principal": {
                "type": ["object", "null"],
                "description": (
                    "Who the credential says you are: kind admin or oidc, with"
                    " subject and username for oidc. Null on an open server."
                ),
                "properties": {
                    "kind": {"type": "string", "enum": ["admin", "oidc"]},
                    "subject": {"type": ["string", "null"]},
                    "username": {"type": ["string", "null"]},
                },
            },
            "browser": {"type": ["string", "null"]},
            "url": {"type": ["string", "null"], "description": "The page it is on."},
            "flows_here": {
                **FLOWS_HINT,
                "description": (
                    "Present only when saved flows say they apply to url: at"
                    " most 10, this workspace's own first. Read from the record,"
                    " so a page that moved by itself since the last call is not"
                    " reflected."
                ),
            },
            "tags": {
                "type": "object",
                "additionalProperties": {"type": "integer"},
                "description": (
                    "The tags in use on the flows this workspace is offered, its"
                    " own and global's, each with how many carry it, in tag"
                    " order. Empty when no flow has one."
                ),
            },
            "live": {
                "type": "boolean",
                "description": "Whether a session is open in this workspace.",
            },
            "recording": {
                "type": "boolean",
                "description": (
                    "Whether the browser this workspace holds is being recorded."
                ),
            },
            "capture": {
                "type": "boolean",
                "description": (
                    "Whether this workspace opens its browsers with capture on."
                ),
            },
            "capturing": {
                "type": "boolean",
                "description": (
                    "Whether the console and network are being captured right"
                    " now; false while capture is paused."
                ),
            },
            "captured": {
                "type": "object",
                "description": "What was captured since the last navigation.",
                "properties": {
                    "console": {"type": "integer"},
                    "network": {"type": "integer"},
                    "errors": {"type": "integer"},
                    "failed_requests": {"type": "integer"},
                    "dropped": {
                        "type": "integer",
                        "description": (
                            "Events the browser sent that capture lost when"
                            " they came faster than it could keep them, since"
                            " the workspace's capture began, not since the last"
                            " navigation: a lost event cannot be placed on a"
                            " page. Present only when there were some."
                        ),
                    },
                    "unmasked": {
                        "type": "integer",
                        "description": (
                            "Credentials a request carried that were too long"
                            " to mask (a cookie over 4 096 characters, a bearer"
                            " token over 16 384, any other token over 4 096),"
                            " each counted once since the"
                            " workspace's capture began: a page echoing one"
                            " shows it. Present only when there were some."
                        ),
                    },
                },
            },
            "in_frame": {"type": ["boolean", "null"]},
            "window": {
                "type": ["string", "null"],
                "description": "Window size as WxH, when one is known.",
            },
            "tabs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "tab": {"type": "string"},
                        "url": {"type": ["string", "null"]},
                        "title": {"type": ["string", "null"]},
                        "off_sites": OFF_SITES_HINT,
                        "current": {"type": "boolean"},
                    },
                },
                "description": (
                    "The session's tabs as tab list answers them, read live;"
                    " empty with no live browser."
                ),
            },
            "control": {
                "type": "object",
                "description": (
                    "Who holds this session's browser now: holder agent, or"
                    " holder person while a person has asked for control"
                    " (requested) or has it (held), with who and since when."
                    " Never the hand-back: the next tool result says that."
                ),
                "properties": {
                    "holder": {"type": "string", "enum": ["agent", "person"]},
                    "state": {"type": "string", "enum": ["requested", "held"]},
                    "who": {"type": "array", "items": {"type": "string"}},
                    "since": {"type": "string", "format": "date-time"},
                },
                "required": ["holder"],
            },
            "grid_timeout": {
                "type": ["integer", "null"],
                "description": (
                    "Seconds the Grid lets a session in this workspace sit idle"
                    " before it ends it, read from its node at the last open."
                    " Null when the Grid did not say."
                ),
            },
            "version": {
                "type": ["string", "null"],
                "description": (
                    "The browser version the Grid started at the last open;"
                    " settings.version is the one asked for. Null when the Grid"
                    " did not say."
                ),
            },
            "store": {"type": "string", "enum": ["memory", "redis"]},
            "settings": {"type": "object"},
            "site_data": {
                "type": "object",
                "description": ("Present only when the workspace has saved site data."),
                "properties": {
                    "sites": {
                        "type": "integer",
                        "description": "How many sites have saved data.",
                    },
                    "uri": {
                        "type": "string",
                        "description": "Where to read what is saved.",
                    },
                },
            },
            "guidance": {
                "type": "string",
                "description": "The skill reference that explains workspaces.",
            },
            "config": {
                "type": "array",
                "description": "The workspace's own settings, with value and source.",
                "items": {"type": "object"},
            },
            "config_url": {
                "type": "string",
                "description": "Where an admin changes them, when the server has one.",
            },
        },
    },
}

ERROR = {
    "type": "object",
    "properties": {"error": {"type": "string"}},
    "required": ["error"],
}

# What kubed-mcp reports for a component whose `health()` raised.
_HEALTH_FAILED = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "const": "failed"},
        "detail": {"type": "null"},
    },
    "required": ["status"],
}

# kubed-mcp's probe shapes, for the components this server reports: the Grid,
# and kubed-mcp's store.
HEALTH = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "const": "ok"},
        "name": {"type": "string"},
        "version": {"type": "string"},
        "components": {
            "type": "object",
            "properties": {
                "grid": {
                    "oneOf": [
                        {
                            "type": "object",
                            "properties": {
                                "grid": {
                                    "type": "string",
                                    "description": (
                                        "Grid hub this server dials, without any "
                                        "credentials."
                                    ),
                                },
                                "workspaces": {
                                    "type": "string",
                                    "enum": ["memory", "redis"],
                                    "description": "Where workspace records are kept.",
                                },
                            },
                            "required": ["grid", "workspaces"],
                        },
                        _HEALTH_FAILED,
                    ],
                },
                "store": {
                    "oneOf": [
                        {
                            "type": "object",
                            "properties": {
                                "engine": {
                                    "type": "string",
                                    "enum": ["memory", "redis"],
                                    "description": "The store's engine.",
                                },
                                "prefix": {
                                    "type": "string",
                                    "description": "The prefix of every key it writes.",
                                },
                            },
                            "required": ["engine", "prefix"],
                        },
                        _HEALTH_FAILED,
                    ],
                },
            },
        },
    },
}

STARTED = {
    "type": "object",
    "properties": {"status": {"type": "string", "enum": ["started", "starting"]}},
}

_READINESS = ["ok", "degraded", "failed"]

READY = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": _READINESS,
            "description": "The worst of the components'.",
        },
        "components": {
            "type": "object",
            "properties": {
                "grid": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": _READINESS},
                        "detail": {
                            "type": ["string", "null"],
                            "description": (
                                "How many browsers the Grid holds, or why it "
                                "cannot serve one."
                            ),
                        },
                    },
                },
                # Only on the redis engine: kubed-mcp pings it.
                "store": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": _READINESS},
                        "detail": {
                            "type": ["string", "null"],
                            "description": "Why the store did not answer its ping.",
                        },
                    },
                },
            },
        },
    },
}

INFO = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "version": {"type": "string"},
        "mount": {
            "type": "string",
            "description": "Where this server is mounted — `/` at the root.",
        },
        "mcp": {"type": "string", "description": "Path of the MCP endpoint."},
        "grid": {"type": "string"},
        "workspaces": {"type": "string", "enum": ["memory", "redis"]},
    },
}

WORKSPACE_PARAMETERS = [
    {
        "name": "Sf-Workspace",
        "in": "header",
        "required": False,
        "schema": {"type": "string"},
        "description": (
            "Which workspace this call is about. What an admin pins inside a "
            "credential when one credential should mean one workspace. Sending "
            "this AND ?workspace= is a 400: two names is two ideas about who is "
            "calling. X-Workspace is accepted as an alias, for clients that can "
            "only send allowlisted header names (Claude.ai connectors); when both "
            "are sent, Sf-Workspace wins."
        ),
    },
    {
        "name": "workspace",
        "in": "query",
        "required": False,
        "schema": {"type": "string"},
        "description": (
            "The same thing on the URL, for a caller that cannot set a header. "
            "Anything touching a browser needs one of the two; the flow library "
            "falls back to the shared 'global' one, which is read-only."
        ),
    },
]


FLOW_STEP = {
    "type": "object",
    "required": ["tool"],
    "description": "One tool call. See GET /flows/schema for what each tool takes.",
    # A real step, so a generated example names a tool that exists.
    "example": {"tool": "navigate", "args": {"url": "https://example.com"}},
    "properties": {
        "tool": {"type": "string", "description": "Which action this step runs."},
        "args": {"type": "object", "description": "That action's arguments."},
        # `secret` is a parameter of `write`, described in `args` by its schema.
        "id": {"type": "string"},
        "note": {"type": "string"},
        "onError": {"type": "string", "enum": ["abort", "continue"]},
        "return": {"type": "boolean"},
    },
}

# A flow's document is described twice, as what a read returns and what a save
# takes; these say each field once for both.
FLOW_TIMEOUT = {
    "type": "integer",
    "minimum": 1,
    "description": (
        "Seconds the whole run may take before no further step starts. Defaults "
        "to 120; a step already running is bounded by its own wait_timeout."
    ),
}

FLOW_PARAMETERS = {
    "type": "object",
    "description": PARAMETERS_DESCRIPTION,
    "examples": [PARAMETERS_EXAMPLE],
}

FLOW_SITES = {
    "type": "array",
    "items": {"type": "string"},
    "minItems": 1,
    "description": places.SITES_DESCRIPTION,
}
FLOW_PATHS = {
    "type": "array",
    "items": {"type": "string"},
    "minItems": 1,
    "description": places.PATHS_DESCRIPTION,
}

FLOW_SCHEMAS = {
    "FlowStep": FLOW_STEP,
    "Flow": {
        "type": "object",
        "required": ["name", "steps"],
        "properties": {
            "name": {"type": "string"},
            "workspace": {
                "type": "string",
                "description": "The library it was read from.",
            },
            "shared": {
                "type": "boolean",
                "description": "True when it came from the shared global library.",
            },
            "description": {"type": "string"},
            "tags": tags.SCHEMA,
            "sites": FLOW_SITES,
            "paths": FLOW_PATHS,
            "parameters": {
                "type": "object",
                "description": "JSON Schema for the values a run accepts.",
            },
            "timeout": FLOW_TIMEOUT,
            "steps": {
                "type": "array",
                "minItems": 1,
                "items": {"$ref": "#/components/schemas/FlowStep"},
            },
        },
    },
    "FlowSummary": {
        "type": "object",
        "description": "One entry in a listing. Never carries the steps.",
        "properties": {
            "name": {"type": "string"},
            "workspace": {"type": "string"},
            "description": {"type": "string"},
            "tags": tags.SCHEMA,
            "sites": FLOW_SITES,
            "paths": FLOW_PATHS,
            "parameters": {"type": "object"},
            "step_count": {"type": "integer"},
            "shared": {
                "type": "boolean",
                "description": "True when it came from the shared global library.",
            },
            "unreachable": {
                "type": "boolean",
                "description": (
                    "Present, and true, only when this workspace's sites lists keep "
                    "out every site the flow names. The flow still runs, and a step "
                    "that goes to such a site is refused."
                ),
            },
        },
    },
    "FlowList": {
        "type": "object",
        "properties": {
            "workspace": {"type": "string"},
            "count": {"type": "integer"},
            "flows": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/FlowSummary"},
            },
        },
    },
    "FlowSaved": {
        "type": "object",
        "properties": {
            "saved": {"type": "boolean"},
            "workspace": {"type": "string"},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "tags": tags.SCHEMA,
            "sites": FLOW_SITES,
            "paths": FLOW_PATHS,
            "parameters": {"type": "object"},
            "timeout": FLOW_TIMEOUT,
            "warnings": {
                "type": "array",
                "description": (
                    "Things that are valid and probably not what was meant — a "
                    "flow whose first step acts on whatever page the browser "
                    "happens to be on. Present only when there are any; the "
                    "flow is saved either way."
                ),
                "items": {"type": "string"},
            },
            "steps": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/FlowStep"},
            },
        },
    },
    "FlowRun": {
        "type": "object",
        "properties": {
            "flow": {"type": "string"},
            "workspace": {"type": "string"},
            "status": {"type": "string", "enum": ["ok", "failed"]},
            "hint": {
                "type": "object",
                "description": (
                    "On a failed run: where to read about this kind of failure "
                    "and which prompt repairs it."
                ),
                "properties": {
                    "read": {
                        "type": "string",
                        "description": "A skill:// resource URI, exactly as read.",
                    },
                    "section": {
                        "type": "string",
                        "description": (
                            "The heading in that reference, when there is one."
                        ),
                    },
                    "prompt": {"type": "string"},
                    "arguments": {"type": "object"},
                },
            },
            "steps_run": {"type": "integer"},
            "steps_total": {"type": "integer"},
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "n": {"type": "integer"},
                        "id": {"type": "string"},
                        "tool": {"type": "string"},
                        "ok": {"type": "boolean"},
                        "summary": {"type": "string"},
                        "note": {"type": "string"},
                        "error": {"type": "string"},
                        "url": {
                            "type": "string",
                            "description": (
                                "The page this step ended on, present only when "
                                "it differs from the step before — so silence "
                                "means the page did not change. Withheld when "
                                "the URL could carry a value typed from a "
                                "secret."
                            ),
                        },
                        "file": {
                            "allOf": [{"$ref": "#/components/schemas/FileEntry"}],
                            "description": (
                                "The file this step produced — a screenshot, a "
                                "PDF — present whether or not the step is "
                                "marked `return`, because a capture nobody can "
                                "find cannot show anyone what it saw. Withheld "
                                "on the same terms as `url`."
                            ),
                        },
                        "result": {
                            "type": "object",
                            "description": (
                                "Present for a step marked return: true, or "
                                "every step when verbose was set. This is the "
                                "only place a result appears: a run answers "
                                "with the steps that said they were the "
                                "answer, and any number of them may."
                            ),
                        },
                    },
                },
            },
            "url": {"type": "string"},
            "title": {"type": "string"},
            "url_redacted": {
                "type": "boolean",
                "description": (
                    "Present, and true, only when the page the run ended on "
                    "carried a value typed from a secret: `url` is scrubbed, is "
                    "not a real address, and must not be navigated back to."
                ),
            },
            # Present only when the run's browser was reopened after a reap.
            "site_data": SITE_DATA_HINT,
            # Present only when the run's browser was replaced before it: said once.
            "reopened": REOPENED_HINT,
            # Beside it when that reopen dropped the page (WS-103): said once.
            "cleared": CLEARED_HINT,
            # Present only once after another session took the head from the
            # run's (WS-86).
            "main": MAIN_HINT,
            "main_moved": MAIN_MOVED_HINT,
            # Present only with capture on: the steps' hints, summed.
            "page": PAGE_HINT,
            # Present only when the run ended on a page it did not begin on and
            # saved flows say they apply there.
            "flows_here": FLOWS_HINT,
        },
    },
    "FlowDeleted": {
        "type": "object",
        "properties": {
            "deleted": {
                "type": "boolean",
                "description": (
                    "False when there was no such flow, which is not an error."
                ),
            },
            "workspace": {"type": "string"},
            "name": {"type": "string"},
        },
    },
}

_WORKSPACE = {
    "workspace": {
        "type": "string",
        "description": (
            "Whose library. Defaults to the caller's workspace name if the "
            "request carries one, else the shared 'global' library."
        ),
    }
}

_WRITE_WORKSPACE = {
    "workspace": {
        "type": "string",
        "description": (
            "Whose library to write to. Needed unless the request names a "
            "workspace another way, with the Sf-Workspace header: the shared "
            "'global' library is read-only, so a write that resolves to it is "
            "refused rather than defaulted."
        ),
    }
}

_FLOW_OPERATIONS = {
    "list": (
        "listFlows",
        "Every flow this workspace can run.",
        "Its own, plus the shared global library. A flow of its own wins a name "
        "collision, and each entry says which library it came from.",
        {"type": "object", "properties": dict(_WORKSPACE)},
        "FlowList",
    ),
    "get": (
        "getFlow",
        "One saved flow, with its steps.",
        "Falls back to the shared library when this workspace has no flow of that "
        "name.",
        {
            "type": "object",
            "required": ["name"],
            "properties": {**_WORKSPACE, "name": {"type": "string"}},
        },
        "Flow",
    ),
    "save": (
        "saveFlow",
        "Create or replace a flow.",
        "The same name updates, a new one creates. Always writes to this "
        "workspace's own library, never the shared one — so `workspace` is "
        "required in practice: the shared `global` library is read-only, because "
        "every workspace lists and runs what is in it. The document is validated "
        "against the live tools and a refusal lists every problem at once.",
        {
            "type": "object",
            "required": ["name", "steps"],
            "properties": {
                **_WRITE_WORKSPACE,
                "name": {"type": "string"},
                "description": {"type": "string"},
                "tags": tags.SCHEMA,
                "sites": FLOW_SITES,
                "paths": FLOW_PATHS,
                "parameters": FLOW_PARAMETERS,
                "timeout": FLOW_TIMEOUT,
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"$ref": "#/components/schemas/FlowStep"},
                },
            },
        },
        "FlowSaved",
    ),
    "delete": (
        "deleteFlow",
        "Delete one of this workspace's flows.",
        "Deleting one that is not there is not an error. A flow in the shared "
        "`global` library is not yours to delete — every workspace runs those, so "
        "one vanishing mid-run would break somebody else's work — and asking is "
        "refused rather than silently ignored.",
        {
            "type": "object",
            "required": ["name"],
            "properties": {**_WRITE_WORKSPACE, "name": {"type": "string"}},
        },
        "FlowDeleted",
    ),
    "run": (
        "runFlow",
        "Run a saved flow.",
        "Every step, in order, server-side, against this workspace's browser. "
        "Stops at the first failing step unless that step says "
        "onError: continue, and reports which step stopped it and what page the "
        "browser was on. Returns a line per step; pass verbose for every step's "
        "full result.",
        {
            "type": "object",
            "required": ["name"],
            "properties": {
                "params": {
                    "type": "object",
                    "description": "The values this flow declares.",
                },
                "verbose": {"type": "boolean", "default": False},
            },
        },
        "FlowRun",
    ),
    "schema": (
        "flowSchema",
        "The shape of a flow document.",
        "Every tool that may be a step and the parameters each takes, derived "
        "from the live tools — so it cannot describe a step that would not run.",
        {"type": "object", "properties": {}},
        None,
    ),
}


SECRET_SCHEMAS = {
    "SecretEntry": {
        "type": "object",
        "description": "One secret a caller may bind. Never its value.",
        "properties": {
            "name": {"type": "string"},
            "keys": {"type": "array", "items": {"type": "string"}},
            "description": {"type": "string"},
            "allowed_urls": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The sites it may be typed on, and only there. Empty means nowhere."
                ),
            },
            "restricted": {
                "type": "boolean",
                "description": (
                    "Whether the secret declares where it may be used. False "
                    "means it cannot be used."
                ),
            },
            "scope": {
                "type": "string",
                "enum": ["global", "workspace"],
                "description": (
                    "Where it is defined: the server, for every workspace, or "
                    "this workspace alone."
                ),
            },
            "workspace": {
                "type": "string",
                "description": (
                    "The workspace whose own secret this is. Present only on a "
                    "workspace secret."
                ),
            },
            "refused": {
                "type": "string",
                "description": (
                    "Why the secret cannot be used, and how an operator fixes "
                    "it. Present only when it cannot."
                ),
            },
            "allowed_urls_rejected": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Declared sites that did not parse. Present only when there "
                    "are any, and the secret cannot be used until they are fixed."
                ),
            },
            "origins": {
                "type": "array",
                "description": (
                    "Where this secret's policy and keys came from, in the "
                    "order they were applied."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string"},
                        "location": {"type": "string"},
                    },
                },
            },
            "key_sources": {
                "type": "object",
                "description": "Where each key's value is read from.",
                "additionalProperties": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string"},
                        "path": {"type": "string"},
                        "name": {"type": "string"},
                    },
                },
            },
            "keys_unresolved": {
                "type": "array",
                "description": (
                    "Config-defined keys with no value right now. Present only "
                    "when there are any; a bind of one is refused with the reason."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                },
            },
            "inline_keys": {
                "type": "array",
                "description": (
                    "Keys whose value is written directly in the config. "
                    "Present only when there are any."
                ),
                "items": {"type": "string"},
            },
        },
    },
    "SecretList": {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "workspace": {"type": "string"},
            "secrets": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/SecretEntry"},
            },
        },
    },
}

FILE_SCHEMAS = {
    "FileEntry": {
        "type": "object",
        "description": (
            "One file, in whichever of the four sections listed it — Files, "
            "Screenshots, Recordings or Downloads."
        ),
        "properties": {
            "name": {"type": "string"},
            "uri": {
                "type": "string",
                "description": (
                    "This file's address. keep_file and upload_file(file=) take it."
                ),
            },
            "size": {"type": "integer"},
            "created": {
                "type": ["integer", "null"],
                "description": "When it was written, in epoch milliseconds.",
            },
            "content_type": {"type": "string"},
            "image": {
                "type": "boolean",
                "description": "Whether it can be displayed inline.",
            },
            "keep_with": {
                "type": "string",
                "description": (
                    "Present on a screenshot or a download, never on a file "
                    "already in Files: the MCP call that keeps a copy which "
                    "outlives the browser. Until it is made, a screenshot's "
                    "url stops working once cleared and a download's once the "
                    "browser ends. The HTTP equivalent is "
                    "PUT /files/{folder}/{name}/kept."
                ),
            },
            "url": {
                "type": "string",
                "description": (
                    "Signed and time-limited; needs no bearer token. Absolute "
                    "when PUBLIC_BASE_URL is set, else a path on this server."
                ),
            },
        },
    },
    "FileList": {
        "type": "object",
        "description": "workspace://files: Files' own listing, and its two folders.",
        "properties": {
            "workspace": {
                "type": ["string", "null"],
                "description": "The workspace these files belong to.",
            },
            "count": {"type": "integer"},
            "files": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/FileEntry"},
            },
            "folders": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/FileFolder"},
            },
        },
    },
    "FileFolder": {
        "type": "object",
        "description": "One of the two folders named beside Files' own files.",
        "properties": {
            "name": {
                "type": "string",
                "enum": ["screenshots", "recordings"],
            },
            "uri": {"type": "string"},
            "count": {"type": "integer"},
        },
    },
    "FolderList": {
        "type": "object",
        "description": (
            "One folder's own listing: workspace://files/screenshots, "
            "workspace://files/recordings, session://downloads or "
            "session://{name}/downloads."
        ),
        "properties": {
            "workspace": {"type": ["string", "null"]},
            "folder": {
                "type": "string",
                "enum": ["screenshots", "recordings", "downloads"],
            },
            "uri": {"type": "string"},
            "count": {"type": "integer"},
            "files": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/FileEntry"},
            },
        },
    },
    "FileKept": {
        "type": "object",
        "properties": {
            "kept": {"type": "boolean"},
            "from": {"type": "string", "description": "The uri it was kept from."},
            "uri": {"type": "string", "description": "Its new address, in Files."},
            "name": {"type": "string"},
            "size": {"type": "integer"},
            "created": {"type": ["integer", "null"]},
        },
    },
}


def _storage(kind: str) -> dict:
    """localStorage and sessionStorage per origin of one host: key counts
    (``integer``) in a listing, the keys themselves (``object``) in full."""
    return {
        "type": "array",
        "description": (
            "Per origin: the same host on another port or scheme is another "
            "origin. sessionStorage is the one tab's, for the page the save was "
            "made on."
        ),
        "items": {
            "type": "object",
            "required": ["origin", "local_storage", "session_storage"],
            "properties": {
                "origin": {"type": "string"},
                "local_storage": {"type": kind},
                "session_storage": {"type": kind},
            },
        },
    }


SITE_DATA_SCHEMAS = {
    "SiteList": {
        "type": "object",
        "description": (
            "workspace://site-data, or session://{name}/site-data for another "
            "session: one entry per site the last save holds data for, counts "
            "only, the sites the workspace went to first."
        ),
        "properties": {
            "sites": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["site", "uri", "cookies", "storage"],
                    "properties": {
                        "site": {"type": "string", "description": "A host."},
                        "uri": {"type": "string"},
                        "cookies": {
                            "type": "integer",
                            "description": (
                                "Its own cookies and the parent-domain ones "
                                "that reach it."
                            ),
                        },
                        "storage": _storage("integer"),
                    },
                },
            },
            "saved_at": {
                "type": ["number", "null"],
                "description": "When the snapshot was saved, in epoch seconds.",
            },
            "uri": {"type": "string"},
        },
    },
    "SiteData": {
        "type": "object",
        "description": (
            "workspace://site-data/{site}, or session://{name}/site-data/{site} "
            "for another session: one site in full. An httpOnly cookie's value is "
            "shown as \u2022\u2022\u2022."
        ),
        "properties": {
            "site": {"type": "string"},
            "uri": {"type": "string"},
            "cookies": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "value": {"type": "string"},
                        "domain": {"type": "string"},
                        "path": {"type": "string"},
                        "expiry": {"type": ["integer", "null"]},
                        "http_only": {"type": "boolean"},
                        "secure": {"type": "boolean"},
                        "same_site": {"type": ["string", "null"]},
                        "shared": {"type": "boolean"},
                    },
                },
            },
            "storage": _storage("object"),
            "own_cookies": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Cookies this site owns (host or .host): what Forget removes."
                ),
            },
            "kept_shared": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "domain", "path"],
                    "properties": {
                        "name": {"type": "string"},
                        "domain": {"type": "string"},
                        "path": {"type": "string"},
                    },
                },
                "description": (
                    "Parent-domain cookies it only sits under: Forget keeps them."
                ),
            },
        },
    },
}

_FILE_OPERATIONS = {
    "list": (
        "listFiles",
        "Files' own listing, and its two folders.",
        "Everything kept in Files, newest first, plus a count for "
        "workspace://files/screenshots and workspace://files/recordings — each "
        "its own listing, fetched separately so a caller who only wants to know "
        "whether there is anything to look at need not pay for either. The open "
        "browser's downloads are GET /browser/downloads.",
        {"type": "object", "properties": {}},
        "FileList",
    ),
    "screenshots": (
        "listScreenshots",
        "This workspace's saved screenshots, not yet kept.",
        "Newest first. Works after the browser that took them is gone, because "
        "they are already ours.",
        {"type": "object", "properties": {}},
        "FolderList",
    ),
    "recordings": (
        "listRecordings",
        "This workspace's recordings, not yet kept.",
        "Newest first. One video per browser opened with record=true, filed "
        "shortly after it ended. Works after the browser is gone.",
        {"type": "object", "properties": {}},
        "FolderList",
    ),
    "downloads": (
        "listDownloads",
        "Your own session's downloads.",
        "Newest first, read from the browser itself. With no session open it is "
        "a 400 saying so: a download lives only as long as the browser that took "
        "it. A Grid failure from one that is open is a real fault and is not "
        "hidden.",
        {"type": "object", "properties": {}},
        "FolderList",
    ),
    "keep": (
        "keepFile",
        "Moves a screenshot or a recording into Files, or copies a download there.",
        "The folder and name are both in the path — a screenshot moves out of "
        "its folder, a download is copied because the Grid offers no way to "
        "remove one file. A clash with a name already in Files lands beside it "
        "as name (1) for a screenshot; a download REPLACES it.",
        {"type": "object", "properties": {}},
        "FileKept",
    ),
}
