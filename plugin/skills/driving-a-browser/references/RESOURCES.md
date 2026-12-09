# Everything to read

Read a URI the way your client reads MCP resources: in Claude Code,
`ReadMcpResourceTool` with server `selenium-flow`. A Claude Code subagent reads
resources only when its agent definition's `tools:` lists `ReadMcpResourceTool`
and `ToolSearch`. A client that cannot read resources gets the tools
`read_resource(uri)` and `list_resources()`.

A folder is read by its index: `_index.md` is a line per entry, its address and what it
is; `_index.json` is the same rows as JSON, each with its detail under `_meta`. The folder's
own address is not found. A URI takes no query: narrow the console and the network by path.

| URI | Is |
|---|---|
| `workspace://current` | your own session: page, browser, window, `live`, `in_frame`, `tabs`, and `sessions` |
| `workspace://current/{part}` | one key of that, for instance `url` or `grid_timeout`; null when there is none |
| `workspace://current/control` | who holds your browser now: `{holder: agent}`, or a person asking or holding |
| `workspace://current/control{?wait}` | the same, answered when it changes, as `?wait=60s`; at once with nobody in control |
| `workspace://files/_index.md` | Files, each file with a link, and the two folders below |
| `workspace://files/{name}` | one file in Files |
| `workspace://files/screenshots/_index.md` | screenshots not kept yet |
| `workspace://files/screenshots/{name}` | one of those |
| `workspace://files/recordings/_index.md` | recordings not kept yet, each with a link that plays it |
| `workspace://files/recordings/{name}` | one of those |
| `session://downloads/_index.md` | your own session's downloads |
| `session://downloads/{name}` | one of those |
| `workspace://site-data` | your own session's sites with saved site data, never a value |
| `workspace://site-data/{site}` | one site of your own session's saved data; httpOnly values masked |
| `workspace://console` | what your own session's page logged; needs `open_session(capture=true)` |
| `workspace://console/{level}` | the same, narrowed: `all`, `error` or `warn` |
| `workspace://console/{level}/{pages}` | the same over the last 1 to 5 pages: `workspace://console/error/2` |
| `workspace://network` | the requests your own session's page made, each with an id; needs capture too |
| `workspace://network/failed` | the same, only the requests that failed |
| `workspace://network/xhr` | the same, only XHR and fetch |
| `workspace://network/{filter}/{pages}` | the same over the last 1 to 5 pages: `all`, `failed` or `xhr`, as `workspace://network/all/2` |
| `workspace://network/{id}` | one of your own session's requests in full |
| `session://{name}` | a session by name, as `workspace://current` is your own; a name with no session is not found |
| `session://{name}/console` | that session's console, as `workspace://console` is yours |
| `session://{name}/console/{level}` | the same, narrowed |
| `session://{name}/console/{level}/{pages}` | the same, pages back |
| `session://{name}/network` | that session's requests; `network_body(id, session=name)` for a body |
| `session://{name}/network/failed` | the same, only the requests that failed |
| `session://{name}/network/xhr` | the same, only XHR and fetch |
| `session://{name}/network/{filter}/{pages}` | the same, narrowed and pages back |
| `session://{name}/network/{id}` | one of that session's requests in full |
| `session://{name}/site-data` | that session's saved site data, never a value |
| `session://{name}/site-data/{site}` | one site of it; httpOnly values masked |
| `session://{name}/downloads/_index.md` | that session's downloads, to `keep_file` or `upload_file` |
| `session://{name}/downloads/{file}` | one of those |
| `session://{name}/control{?wait}` | who holds that session's browser, waited on the same |
| `session://{name}/{part}` | one key of that session's context, as `workspace://current/{part}` is of yours |
| `secret://secrets` | the secrets you may type, never their values |
| `flow://flows/_index.md` | the flows you can run |
| `flow://flows/{name}` | one flow's parameters and steps |
| `flow://schema` | what a flow and its steps may contain |

The five skills, `driving-a-browser`, `building-flows`, `signing-in`, `using-the-admin-ui` and
`deploying-the-server`, are resources too: each a `SKILL.md` with its references beside it, at
the address the server's instructions give.
