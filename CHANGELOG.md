# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
  These ARE the release notes. One SHORT line per entry, written for a user —
  never a paragraph. Say what someone can now do, not how it was built and not
  why. Only **BREAKING:** may stretch. Internal work — CI, refactors, tests,
  types, docs — usually earns no line at all, and never more than a terse one.
  Deeper detail lives in the spec (docs/superpowers/specs) or the PR, not here.

  A version may open with a short preamble above its first heading, framing the
  release as a whole. That is prose, and the "never a paragraph" rule does not
  reach it — it is about the entries.

  ONLY EVER EDIT THE [Unreleased] SECTION. Every section below it carries a
  version number and is IMMUTABLE — those notes shipped with a release and must
  never be reworded, reordered, or removed. Add new work under [Unreleased].
  publish.yml (duplocloud/version-bump) rolls [Unreleased] into a dated version
  section at release time. See CONTRIBUTING.md.
-->

## [Unreleased]

### Added

- An admin can list the sites a workspace may visit, `sites.allow` and `sites.block` in `workspace.yaml`, and the server refuses a URL off them; they bound the pages a tab shows, not what a page loads (#341).
- A page that lands off a workspace's sites lists by a click, a redirect, a script or a popup is cleared, and the call that led there fails saying so (#344).
- A flow whose sites the workspace's sites lists all keep out is listed as `unreachable`, and the `using-the-admin-ui` skill says how an admin changes the lists (#345).

### Changed

- A result's `url` and `title` can be null, for a tab off the sites lists, and `off_sites` then says which site it is on (#344).
- A flow's `sites` read an IDN host as browsers do, so `faß.de` matches `xn--fa-hia.de` and no longer `fass.de` (#341).
- The server needs kubed-mcp 0.19 (#333, #338).
- claude.ai and Gemini on the web get `list_resources` and `read_resource`, which tell Gemini where the skill for driving the browser is (#338).

### Fixed

- A site on `sites.block` is refused as an IPv4-mapped IPv6 address and with an empty label in its host too (#344).
- Attaching your flows or files folder in claude.ai no longer fails (#338).

## [0.5.0] - 2026-12-28

### Changed

- A JWT whose `sub` is `default` now signs in as `oidc:default`, and one whose `sub` is `anonymous` is refused, on `/mcp` and the admin page; a half-set `oidc` names what is missing (#325).
- **BREAKING:** the server's config takes `file://<path>` and `env://<NAME>` references for its secrets. A secret's key `{file: P}` becomes `file://P` and `{env: N}` becomes `env://N`, while `{value: …}` keeps working; `live.password_file` (`LIVE_PASSWORD_FILE`) becomes `live.password: file://P` (`LIVE_PASSWORD`); `secrets.temp.key` takes `file://` or `env://`, and `selenium-flow check` now reads it. `AUTH_TOKEN=file://P` works too (#333).
- A workspace's `workspace.yaml` can no longer map a file or variable that the server's own config references, such as `AUTH_TOKEN=file://…`, `live.password` or `redis.password` (#333).
- The server needs kubed-mcp 0.18 (#333).
- **BREAKING:** a workspace's workspace.yaml maps a key as env://NAME or file://PATH; {file: …} and {env: …} are refused, saying what to write, until an admin rewrites them, and the server's own credentials are refused at every read, REDIS_PASSWORD, GRID_URL, OTEL_* and the server's config file among them (#335).

### Fixed

- `/ready` stays 200 while every browser slot on the Grid is in use, so a readiness probe no longer takes a busy server out of its Service (#312).
- `initialize` reports this server's version, as `/health` does, where it reported FastMCP's (#318).

## [0.4.2] - 2026-12-19

## [0.4.1] - 2026-12-17

### Added

- **Install from PyPI, or find it in the MCP Registry**: `pip install kubed-selenium-flow`, `uvx kubed-selenium-flow`, or `io.kubed/selenium-flow`

## [0.4.0] - 2026-12-17

- **Temp secrets in the admin UI:** add, move and delete them on the Secrets tab and on a workspace's new Secrets tab; the workspace list says what keeps each workspace and dims dormant ones (#293).
- **Temp secrets:** an admin can type a secret into the admin API, for every workspace or one, and it expires after a stretch without use (#294).
- `secrets.temp.key` (`{file: …}` or `{env: …}`) seals temp secrets' values with AES-256-GCM; [Secrets](https://github.com/kubed-io/selenium-flow/wiki/Secrets#sealing-them) says how to make one (#294).
- On the `redis` engine, temp secrets live in Redis: while it is unreachable, scrubbing and binds fail closed (#294).
- Scrubbing and capture are wired on every server, so capture's wait for a page's secrets (CAP-60) applies even with no secrets configured (#294).
- A workspace's `workspace.yaml` can no longer map the env `AUTH_TOKEN`, anything under the service-account token directory, or the file or env `secrets.temp.key` names, nor a file under `/proc`, which holds the environment (#305).
- **Workspace secrets:** map a file or env var already on the server as a secret for one workspace, under `secrets.entries` in its `workspace.yaml`; only that workspace sees it, and a global secret of the same name wins (#292).
- Secret listings carry each secret's `scope`, and `GET /admin/workspaces/{key}/secrets` lists one workspace's (#292).
- With a `data.dir`, capture holds a page's events until the secrets in scope are read, as it did with secrets configured, so a mapped secret is masked (#292).
- **BREAKING:** a workspace folder nothing keeps (no config, saved flow or kept file), unused and untouched for `workspace.ttl`, is now deleted with its screenshots and recordings, from the first load of the admin list page, or the first open of that name, after the upgrade: keep what you need into Files first (#291).
- **Workspaces with saved flows or kept files stay on the admin list**, dormant once unused; `POST /admin/workspaces/{key}/open` makes one active (#291).
- **BREAKING:** `await_control` and `POST /browser/await-control` are gone; read `workspace://current/control?wait=` instead (#281).
- **BREAKING:** `live.await_cap` is gone, and a config that sets it is refused (#281).
- **BREAKING:** no tool runs as an MCP task, and `initialize` no longer offers `io.modelcontextprotocol/tasks` (#281).
- `control`, who holds the browser, is on `workspace://current` and `session://{name}/{part}`, and `GET /browser?wait=` waits for it (#281).
- A refusal for control names the address to wait on, `workspace://current/control?wait=60s` (#281).
- The first result after a hand-back says what the person did: the pages they reached, the page and its outline (#281).
- **BREAKING:** the console and network narrow by path, as `workspace://console/error`, `workspace://network/failed` and `…/all/2`; an address with a query is not found (#280).
- **BREAKING:** `flow://flows`, `workspace://files` and its two folders, and the downloads are folders: read `<folder>/_index.md`, or `_index.json` for each row's type, size and link (#280).
- **BREAKING:** a read that finds nothing answers `-32602` `Resource not found: '<uri>': <reason>`, where it was `-32002` (#280).
- A read the Grid cannot serve just now is not found, with `try again`; any other failed read answers `Internal server error` (#280).
- Behind a gateway prefix, every `workspace://`, `session://`, `flow://` and `secret://` address the server writes carries it (`sf+workspace://…`), and reads (#280).
- The server needs kubed-mcp 0.15 and supports Python 3.15, which the image now runs (#279, #280, #286, #300).
- `Sf-Show` (`X-MCP-Show`, `?show=`, `delivery.show`) lists the tools it names whatever the client can take (#286).
- `GET /browser?wait=` answers at once when the server begins to stop (#286).
- Completing a file, download or flow name now matches the start of the name, case-sensitively, where it matched anywhere in it (#280).
- The admin page lists a workspace's sessions alike: a chip each with its browser and last use, `main` on the first, End *name* and End all in the toolbar; the admin API's per-session routes require `?session=` (#249).
- **BREAKING:** `open_session` on a live session you hold joins it and ends nothing (`joined: true`); results and `workspace://current` say `main` where they said `default`, and `label` is gone (#247).
- When the main session is idle, `open_session` in another session makes that one main, and the old main's next result says so (`main_moved`) (#247).
- **Browser metrics and traces:** with `TELEMETRY_OTEL=true`, each call's time by tool, surface, outcome and browser, the Grid's busy and free slots, and a span for every call, naming its workspace, and every HTTP request (#65, #220).
- **Profiles and traces:** the image pushes profiles to Pyroscope when `TELEMETRY_PROFILES` names it, and runs OpenTelemetry with `TELEMETRY_OTEL=true` (#199).
- **BREAKING:** The one skill is five, by reader and moment: `driving-a-browser` (the entry point), `building-flows`, `signing-in`, `using-the-admin-ui` and `deploying-the-server`, each at `skill://selenium-flow/<skill>/SKILL.md` (#195, #196). The old `skill://selenium-flow/SKILL.md` and `skill://selenium-flow/references/…` addresses no longer read: nothing redirects them, and hints and the instructions name the new ones.
- **BREAKING:** The server's name (`serverInfo.name`) is `selenium-flow`, not `Selenium` (#196).
- Skill resources are named with the namespace, such as `selenium-flow/driving-a-browser/SKILL.md`, in listings and in `_index.json` (#196).
- A `plugin/` folder the server cannot load stops it at boot with a one-line message, not a traceback (#196).
- **BREAKING:** `mcp.skill` (`MCP_SKILL`, `--mcp-skill`) is gone: the skill, the prompts and the explorer are always served, and a config file that still sets it is refused (#196).
- The skill is served with FastMCP's supported `fastmcp.skills` API; `fastmcp` is `>=4.2,<5` (#193).
- An invalid skill is no longer served at all (#193); since #196 it stops the server at boot, as any `plugin/` folder the server cannot load does.
- Skill files are served byte for byte, so a `\r\n` file keeps its `\r\n` (#193).
- An empty directory in the skill is no longer a folder (#193).
- `skills/get` on an unknown URI now says `Unknown skill URI: <uri>` (#193).
- A `skills/list` cursor is ignored instead of refused (#193).
- Skill file rows no longer carry `_meta.fastmcp.skill` (#193).
- Fixed: a skill text file that isn't valid UTF-8 no longer stops the server from starting.
- The skill's folders read as directory resources (`resources/directory/read`), with `_index.json` and `_index.md` beside each for clients and proxies without it (#185).
- `build_flow` and `repair_flow` are Claude Code commands when `plugin/` is installed as a plugin (#184).
- The skill lists once in resources/list, as `skill://selenium-flow/SKILL.md`; its other files still read by the URIs it names (#183).
- **Sub-sessions**: name a session on any call (`session="tester"`, or pin it with `?session=` or `Sf-Session`) for a second browser in the workspace, with its own sign-ins, beside the default. The admin UI shows each as a chip.
- A sub-session's console, network, site data and downloads read at `session://<name>/…`, and every `see` and `uri` a call hands back names the session it acted in (#181).
- The explorer works in a session of its own, so you keep your browser while it explores, and ends its browser when it reports (#181).
- **Tabs and popups**: a popup a page opens is followed, the session comes back when it closes, and `tab` lists, opens, switches and closes tabs.
- Fixed: `write` replaces the text of a field a framework such as React holds, instead of appending to it.
- Fixed: a stored flow file nested deeply enough to crash the YAML parser is listed as unreadable, instead of taking the server down.
- A workspace can have a `workspace.yaml`, written only by the admin (the admin UI's new Config tab, or `/admin/workspaces/{key}/config`). A workspace with one is kept and never expires. While the file is invalid, every call naming the workspace is refused until an admin fixes it.
- A workspace's config can choose which `global` flows it offers by tag, with `flows.global`: rows of comma-joined tags, where a flow must carry every tag of a row and passing any row is enough.
- Flows take `tags`. The admin UI's Flows tab shows them, filters by them and offers the tags in use as you add one. `workspace://current` carries the tags in use.
- `workspace://current/{part}` reads one key of the context, such as `workspace://current/tags` or `workspace://current/config`.
- The skill has a section on managing a workspace, for guiding a person to change its config.
- Fixed: a browser whose keep-alive pings all failed is reported `reaped`, not `lost`, when the Grid reaps it. The cause is now measured from the last ping the Grid answered.
- Fixed: YAML nested deeply enough to crash the parser is refused in the admin's flow save, instead of taking the server down.
- **BREAKING:** `grid.url` defaults to `http://localhost:4444`; a deployment whose Grid is elsewhere sets `GRID_URL`.
- The OpenAPI document's first server is `/`, the server it was fetched from.
- A secret's value comes back as `[secret:name/key]` in every result and error on the sites it is allowed on, typed or not.
- A secret's config key can set `masked: false`, so the scrub leaves a value that is not secret alone.
- Fixed: a browser whose quit failed is no longer kept alive by the monitor, and `session.keep_alive` no longer widens the reap window for a browser idle since before the server started.
- Fixed: a call on a session with capture on gets its first hint even when no buffer had been made yet.
- Fixed: a cancelled `await_control` no longer swallows a hand-back.
- Fixed: a request body that is not valid JSON is a 400, not an empty body.
- Fixed: an unreachable Redis ends the boot with one line, not a traceback; a negative or oversized `port` is refused.
- Fixed: a 503 over MCP is one warning line, not an error with a traceback, and every logged traceback has URL credentials stripped.
- Fixed: the Settings tab no longer shows credentials in `session.capabilities` or a proxy setting.
- Fixed: admin end-session and live paste answer failures as JSON, and a live paste that fails to read its record types nothing.
- Fixed: reading `session://console` directly names its new spelling.
- Fixed: a save from an insecure browser keeps the stored site data, and a history origin the capture never read keeps its storage.
- Fixed: an OIDC user named `admin` can no longer act as the token holder in the live view.
- Fixed: an action called while a dialog is open names `dialog` and does nothing.
- Fixed: an unreadable `frame` index is refused, `upload_file` takes an empty `text`, and `write` refuses a null `text`.
- Fixed: running a flow that does not exist names it before complaining about the browser.
- Fixed: a flow's `properties` or `required` of the wrong type, and an unknown top-level key, are refused at save; remove an extra key from an old flow to re-save it.
- Fixed: a blank `browser` beside another bad argument is read as unset, not listed as a problem.
- Fixed: a prompt file with CRLF line endings reads correctly, and its header opens only on a line of exactly `---`.
- **BREAKING:** A secret must declare its allowed sites (`_allowed_urls`); one that does not is listed as refused and cannot be used.
- `outline` ends a name it cut at 80 characters with `…`.
- A call that finds its browser replaced says so once, in `reopened` (`reaped` or `lost`), whether or not site data came back.
- A workspace's browser is kept alive for `session.keep_alive` (15 minutes) after its last call, so a pause of a few minutes no longer loses it.
- A flow's `paths` can name a hash route (`/#/auth/*`), and `url=` moves between hash routes.
- Fixed: `outline` no longer names a toolbar, list or other container by its children's text run together, and says an invisible cover takes the click.
- Fixed: a call that moves a single-page app to a new route reports that route's title.
- Fixed: `press_key` with no selector presses at the focused element, so Enter follows a focused link and Tab moves on from it.
- An explorer agent, served through `agents/list`, explores a site for a main agent, using and saving flows.
- selenium-flow declares the agents extension (`agents/list`, `agents/get`).
- **BREAKING:** a browser's downloads are now `session://downloads` (and `GET /browser/downloads`); `workspace://files/downloads` is refused with the new spelling.
- **BREAKING:** request headers are now `Sf-Workspace`, `Sf-Browser`, `Sf-Version`, `Sf-Window-Width`, `Sf-Window-Height`, `Sf-Page-Load-Timeout` and `Sf-Script-Timeout`; the other `X-` names are refused with a 400 naming the new one, and the retired `X-Session-Key` and `?session=` are no longer recognised.
- `X-Workspace` is accepted as an alias of `Sf-Workspace`, for clients such as Claude.ai connectors that can only send allowlisted header names.
- **`open_session(headless=true)`** opens a browser that draws nothing on screen, remembered until `headless=false`; it cannot be recorded or watched live.
- Fixed: an explicit `open_session()` picks up changed server and connection defaults, and carries over only what you passed.
- On upgrading, workspaces forget their remembered settings and the browser they held, once; their history, saved site data and files stay.
- Fixed: an untrusted certificate is a 400 that says to use `insecure=true`.
- The Session tab's WORKSPACE card shows where each setting came from, and INSECURE.
- Fixed: the skill's examples call real tools, and it is a fifth shorter.
- **Watch, or take the keyboard of, a workspace's live browser** from the admin UI's new Live tab; the agent is told while a person has control.
- **A person who takes Control in the live view holds the browser**: agents are refused until they hand back, and `await_control` waits for it.
- **`open_session` takes `version` and raw `capabilities`**, and `session.capabilities` sends a default with every browser; the admin UI's new Session tab shows what was asked, what ran and what was sent.
- Fixed: Firefox accepts a self-signed certificate only with `insecure=true`, like Chrome.
- The Flows tab opens a flow's panel beside the flow you picked, and a link to a flow scrolls to it.
- Fixed: reading a file from a workspace returns its real media type.
- Capture masks the `Authorization` and cookie values it has seen when a page echoes them; one too long to mask is counted as `unmasked`.
- Fixed: a browser whose first page fails to load is quit; a body after `end_browser` is a 404; a bad capture query is invalid params; the admin list shows a live browser's window and how many capture events were dropped.
- **BREAKING:** Python 3.11 or newer is required.
- A URL whose host does not resolve is a 400 naming the host, not a 500.
- `open_session(capture=true)` keeps the page's console and network (`workspace://console`, `workspace://network`), and a call that caused a page error says so.
- `network_body(id)` fetches a captured response body while the browser lives.
- The admin UI's Console and Network tabs show what was captured, or everything live.
- The admin UI can sign in with OIDC (`oidc.client_id`, `oidc.admin_roles`) for a person holding an admin role; the token still works.
- **BREAKING:** what you name is a *workspace* now: `?workspace=` or `Sf-Workspace`, `workspace://…`, `WORKSPACE_TTL`, and results and the admin API say `workspace`; the old `session://…` addresses are refused naming the new one, and `SESSION_STORE` and `SESSION_TTL` are ignored. A session is the browser open in it.
- **BREAKING:** `FLOW_DATA_DIR` is now `DATA_DIR`, and workspace folders live under `DATA_DIR/workspaces/` — move them there once.
- `open_session(record=true)` records the browser; recordings appear under `workspace://files/recordings` and in the admin Files tab.
- Skills-aware clients discover the embedded skill through the MCP Skills extension (`skills/list`, `skills/get`), sending `Sf-Via: extension`.
- `show(uri)` draws any resource as an MCP App — your workspace, its files and any one of them, the saved site data, the flows, one flow, the secrets (never a value), the skill's pages and the flow schema; `session_files` is gone.
- `/mcp` accepts a JWT from an OIDC issuer beside the token (`oidc.issuer`, `oidc.audience`, `oidc.jwks_uri`, `oidc.roles`), for a server behind an OIDC gateway.
- The token is compared in constant time on `/mcp` too.
- `workspace://current` says who the caller is: `admin` for the token, or the OIDC subject.
- `GET /browser` reports `principal` too.
- A failed flow step says one line, without the driver's stack trace.
- A call whose browser is ended mid-wait answers 404, like the `assert` it queued behind.
- A trailing-slash URL behind the ingress redirects to the right page, not `http://host/admin`.
- Flow `parameters` written without `properties` say where each one goes.
- `security.frame_ancestors` lets Nextcloud or Grafana frame the admin page.
- The admin page and server logs no longer expose workspace names or signed links.
- A YAML config file (`--config-file` / `CONFIG_FILE`): every setting can be set there, in env or as a flag, and a later one wins.
- Secrets can be defined in the config file, merged over the ones in `secrets.dirs`, with keys read from a file or an env var.
- The admin UI has a Settings tab showing every setting and where its value came from.
- `save_site_data` keeps the cookies and storage of the sites a workspace has been to, so a reopened browser comes back signed in to all of them.
- `open_session(restore_site_data=false)` starts without that data and deletes it.
- The admin UI has a Site data tab.
- The admin UI has a History tab: where a workspace has been, with the secrets allowed and what is saved there.
- Two `open_session` calls at once on one workspace no longer leave a browser running on the Grid.
- The Site data views show storage per origin, so one host on two ports no longer merges.
- A browser opened with `insecure=true` gets no saved site data.
- The Secrets tab no longer lists which flows use a secret.
- Screenshot and image links open in any browser again, including ones whose extensions hung the tab on a blank screen.
- An expired or broken file link opened in a browser shows a page saying which, and when it expired.
- One browser-driving call runs at a time per session; end_browser still interrupts a long assert.
- `link_ttl` (`LINK_TTL`) sets how long a file link works; the default is still an hour.
- **BREAKING:** a file's `url` is absolute when `PUBLIC_BASE_URL` is set, and `absolute_url` is gone.
- **BREAKING:** `MCP_AUTH_TOKEN` is `AUTH_TOKEN`; `DEFAULT_BROWSER`, `WINDOW_WIDTH`, `WINDOW_HEIGHT`, `PAGE_LOAD_TIMEOUT` and `SCRIPT_TIMEOUT` are `SESSION_*`; `--no-skill`/`--no-apps` are `--mcp-skill false`/`--mcp-apps false`; `SKILL_ENABLED`/`APPS_ENABLED` are `MCP_SKILL`/`MCP_APPS`.
- **BREAKING:** upload_file no longer takes path; send content with a filename, or a kept file's URI.
- navigate and every url refuse non-web schemes (file:, chrome:, data:, …).
- A secret is typed into a frame only when the page and the frame are both allowed, and never into an element that hosts another document (`<iframe>`, `<object>`, …).
- Request bodies are capped: 1 MiB JSON, 64 MiB upload, 1 MiB flow YAML; over the cap is a 413.
- Naming two different workspaces in one request (`?workspace=a&workspace=b`) is refused.
- `workspace://current` and the admin summary show how long the Grid lets a session sit idle (`grid_timeout`).
- save_flow shows the shape of `parameters`, and a parameter written outside `properties` is refused with the corrected shape.
- A script that runs past its timeout now says so, naming the timeout and how to raise it; a browser whose Grid node stopped answering is a 404 that says to call `open_session`.
- Every server log line carries its whole message: FastMCP's lines no longer wrap at 80 columns.
- The live view's audit line says the browser ended when its node went away, instead of blaming the viewer.
- A flow can declare the `sites` and `paths` it applies to, and a result that lands on one of them names it in `flows_here`.
- Clicks use the first visible match of a selector and say what received the click; click errors say what is at the point.
- `list_resources` and `read_resource` are kubed-mcp's: the listing has no templates, a miss no longer lists them, and an `X-MCP-Resources` value the server does not recognise, such as `maybe`, is ignored with a warning instead of meaning on (#190).
- Behind a gateway prefix, the instructions name the skill in the gateway's form, `skill://<target>/selenium-flow/…` (#190, #268).
- The prompts and the explorer agent also read as resources, at `prompt://selenium-flow/<name>.md` and `agent://selenium-flow/explorer.md`, with an `_index.md` and `_index.json` per folder; neither is listed by default (#190, #189).
- `Sf-Resources`, `Sf-Listed`, `Sf-Via` and `Sf-Resource-Prefix` work beside the `X-MCP-` headers, and the `Sf-` name wins when both are sent (#210).
- `Sf-Via: local` (or `?via=`) keeps the plugin's skills, prompts and agent out of the listings, and `extension` keeps its skill rows out of `resources/list`, lists its skills on `skills/list` and its prompts, and leaves the agent to the client's extension; the instructions name the skill the client has (#210, #255).
- `initialize` and `server/discover` report what the request resolved in `_meta["io.kubed/delivery"]` (#210).
- Fixed: `selenium_flow.grid.slots` reports 0 for a state with no slots, instead of no series (#221).
- **BREAKING:** Config loads through kubed-mcp: in the config file, `host`, `port`, `route_prefix` and `public_base_url` move under `server:` and `log_level` is `logging.level`, and a file that still sets them at the top is refused. Their env names and flags are unchanged (#214, #268).
- **BREAKING:** The old names `FLOW_DATA_DIR`, `SESSION_STORE` and `SESSION_TTL` are ignored, and `flow:`, `session.store` and `session.ttl` in the file are refused as unknown keys (#214).
- `DELIVERY_RESOURCES`, `DELIVERY_LISTED` and `DELIVERY_VIA` (`delivery:` in the file) set the delivery inputs' defaults (#214).
- `Sf-Max` (or `X-MCP-Max`, `?max=`, `DELIVERY_MAX`) caps how many skills a listing shows, 100 by default, and `_meta["io.kubed/delivery"]` reports it as `max` (#237).
- Config errors list one problem a line, each naming the setting and where it came from, such as `server.port (env PORT)`; a `config_file` key inside the file is refused as an unknown key; and a file that isn't a mapping says `must be a mapping, not a <type>` (#214).
- **BREAKING:** An object from the environment or a flag, such as `SESSION_CAPABILITIES` or `TELEMETRY_TAGS`, merges into the file's instead of replacing it (#214).
- **BREAKING:** Environment names match exactly, in upper case: `redis_host` no longer sets `redis.host` (#214).
- The Settings tab shows `telemetry.profiles` only as set or not set (#214).
- `resources/directory/read` and `skills/get` resolve `.` and `..` in a `skill://` address as a read does. With `TELEMETRY_OTEL=true`, a log line written inside a span ends with its `trace_id` and `span_id`, and resource reads are in the call metrics (#214).
- Skills link their own pages by relative path and name other skills by name, so they read behind a gateway that rewrites `skill://` addresses and in a local install; the explorer also loads `signing-in` (#232).
- Pyroscope profiles link each frame to its source at the image's commit (#255).
- `TRANSPORT` also takes `sse` and `streamable-http` (#268).
- `LOG_FORMAT` and `LOG_LEVELS` set the log line's format and a level per logger (#268).
- `selenium-flow schema` prints the config's JSON Schema, `selenium-flow check` checks the config without starting, and `--version` prints the version (#261).

### Changed

- **BREAKING:** A config error exits with code 2, not 1 (#261).
- **BREAKING:** Workspaces are kept in Redis with `STORE_ENGINE=redis`, reached through `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`, `REDIS_USERNAME`, `REDIS_PASSWORD` and `REDIS_SSL`, and `REDIS_HOST` alone no longer turns Redis on. The retired names stop the boot naming their replacement: `STORE_ENGINE` for `WORKSPACE_STORE`, `STORE_ENGINE=redis` and those `REDIS_*` settings for `REDIS_URL`, and `STORE_PREFIX` for `REDIS_PREFIX`. Workspace keys stay `selenium-flow:workspace:…`, so a default deployment keeps its workspaces; a custom `REDIS_PREFIX` carries over only if `STORE_PREFIX` followed by `:workspace:` spells it, as `STORE_PREFIX=shop` does for `REDIS_PREFIX=shop:workspace:` (#268).
- **BREAKING:** With no `TRANSPORT`, `selenium-flow` serves stdio; the image sets `TRANSPORT=http`, so there a config file's `transport:` no longer changes it, while `-e TRANSPORT` and `--transport` do (#268).
- **BREAKING:** `/health`, `/started` and `/ready` answer at the root only: `/ready` reports the Grid as `components.grid`, and with `STORE_ENGINE=redis` whether Redis answers as `components.store`, stops waiting for each after 5 s and answers from a cache for 2 s, and `/health` names the Grid, the workspace store, and the store's engine and key prefix (#268).
- The access log is quiet at the default level: uvicorn's access lines log at `DEBUG`, or with `LOG_LEVELS={"uvicorn.access": "INFO"}` (#268).
- **BREAKING:** Under the default Via, `skills/list` lists no skills: they list as `skill://` resources, and a Skills-extension client sends `Sf-Via: extension`. Under `extension`, `prompts/list` lists the plugin's prompts (#255).
- The server needs kubed-mcp 0.10.2 (#201, #190, #209, #214, #229, #237, #255, #268, #271, #274).
- An open admin page costs next to nothing while nothing changes and no longer refetches the list every minute; a change a tool makes shows at once, any other within 30 s (#226).
- A call that names no session acts in your own session, named after your token's username (`admin` for the server token, `default` with auth off); another subject's session answers 403 (#246).

### Fixed

- An idle server uses less CPU: the background-task worker checks for new work and for work scheduled for later once a second each, not 20 and 4 times a second (#219, #227).
- A refused `SECURITY_FRAME_ANCESTORS` origin is quoted without its userinfo, so a password in it no longer reaches the error (#214).
- A `socksPassword` in `session.capabilities` shows as `***` on the Settings tab and in the startup log (#214).
- A `subscriptions/listen` stream no longer shows as a minutes-long span, and the telemetry start line names each OTLP exporter's endpoint (#229).
- A restart with clients connected no longer logs ERROR tracebacks; in-flight calls get `GRACEFUL_TIMEOUT` seconds (15) to finish (#216, #237).
- Behind a gateway that prefixes its addresses, a newly started server keeps answering, health checks included, while its first clients connect (#255).
- With fastmcp 4.2.7, a password in a resource URI's userinfo no longer reaches the read's error or the log (#261).

## [0.3.0] - 2026-09-26

### Added

- **`run_flow` reports progress** — the step it is on, and a heartbeat while one waits — so a long run stays alive in clients that abort a silent call, and shows as a progress bar where the client draws one.

- **A flow can declare its own `timeout`**, in seconds, for a run that exists to wait longer than the default.

- **A refused tool call says what shape it wanted** — `css="button.go"` is told `selector={"css": "button.go"}`, in the same words `save_flow` uses for a step.

- **`outline` lists a page's content before its navigation, header, footer and sidebars**, says which `region` each entry is in, and reports a `total` so a cut-short map says so.

- **VS Code Copilot can read everything without `?resources=off`.** A client whose model cannot read resources is recognised and given `list_resources` and `read_resource(uri)`, and told so in its instructions.

- **Resources have readable names, and flow and file names complete** in a client's resource and prompt pickers.

- **`print` keeps the page as a PDF or as HTML**, with `landscape` and `background` for a PDF.

- **`open_session(insecure=true)` accepts a self-signed certificate**, for that session's browser.

- **The admin UI's session page has Files and Flows tabs**, and Files is three rows — Downloads, Screenshots and Files — each cleared the way that fits it.

- **The lightbox steps** with ‹ Prev / Next › and the arrow keys, and Keep in it moves on to the next screenshot.

- **A Secrets tab** lists every secret's keys and where it may be used — never a value — and the flows that type it, including names no secret answers to.

- **A source install can skip the admin UI.** Without `npm --prefix ui run build`, the admin page reads "Selenium Flow" and no MCP App is offered; every tool still works.

### Changed

- **The admin page is faster**: Secrets and flow listings load at once where a couple of dozen flows took over a second, and Files and the session list no longer slow down as screenshots pile up.

- **A flow run's default budget is 120 seconds**, down from 300. A flow meant to wait longer sets `timeout`.

- **A failed MCP call reads like a failed HTTP call** — no Selenium stack dump for the caller, and a caller's mistake is one warning line in the log rather than a traceback.

- **BREAKING: `current_session`, `selenium_flow_skill`, `list_flows`, `get_flow`, `flow_schema` and `list_secrets` are gone.** Everything they returned is a resource — `session://current`, `skill://selenium-flow/SKILL.md`, `flow://flows`, `flow://flows/{name}`, `flow://schema`, `secret://secrets` — read directly or with `read_resource`. `session_files` is listed only to hosts that render MCP Apps.

- **BREAKING: `--stateless` / `STATELESS_HTTP` is removed.** Run one replica.

- **BREAKING: `save_pdf` is `print`**, at `POST /browser/print`.

- **Screenshots and prints are kept with the session from the start**, on any page, and outlive the browser. They need `FLOW_DATA_DIR`; a second of the same name is kept as `name (1)`.

- **Tool descriptions are half as long**, and hints, errors, prompts and the skill name what to read by URI.

- **BREAKING:** screenshots are kept in `session://files/screenshots` until kept or cleared; `session://files` lists Files and names the screenshots and downloads folders, and entries carry a `uri` instead of `kept`.

- **BREAKING:** `keep_file` takes a file's `uri` — a screenshot moves into Files, a download is copied — and `upload_file(kept=)` is `upload_file(file=uri)`, for any file.

- **BREAKING:** `PUT /files/{name}/kept` is `PUT /files/screenshots/{name}/kept` or `PUT /files/downloads/{name}/kept`, beside `GET /files/screenshots` and `GET /files/downloads`.

- **BREAKING:** a server configured for Redis that cannot reach it now refuses to start, rather than running on in-memory sessions until someone notices.

- **BREAKING:** `POST /browser/upload` no longer takes a `session` field; a file is always read from the calling session.

### Fixed

- **Stopping the server is prompt and quiet with the admin page open**: SIGTERM finishes in a fraction of a second instead of waiting out a 2s timeout and logging a traceback.

- **A slow browser action or flow run over HTTP no longer stalls the server**; MCP calls, the admin page and `/health` answer while it runs.

- **Cancelling `run_flow` stops the run** instead of leaving it to drive the browser to the end.

- **Error messages keep their XPath.** `//input[@name='q']` was cut to `//name='q']` by the credential scrub.

- **The flow document schema resolves its selectors**; every step's `selector` referenced a definition the schema did not include.

- **A PDF saved from a plain-http page, or a second screenshot on `about:blank` or a `data:` page, is no longer lost.**

- **A failed resource read no longer quotes the Grid's internal URL**, and a caller's bad read is one warning line in the log.

- **`GET /secrets` is in the OpenAPI spec and the wiki.**

- **The MCP App now starts.** Its SDK ships bundled and pinned, instead of loading from a CDN URL that 404'd.

## [0.2.0] - 2026-09-16

### Added

- **One endpoint per probe**: `/health` (liveness, and deliberately independent of the Grid), `/started` (startup), `/ready` (readiness, which is the one that asks the Grid) and `/info` (version, mount, what it is wired to). All four answer at the root as well as under the prefix.

- **`outline` maps the page** — every element worth acting on, with a selector checked to match exactly one, and whether it can be used.

- **A failed click says why, and what to do**: a hidden ancestor, something on top of it, no size, off-screen, disabled.

- **A flow can say what must be true.** `assert` runs JavaScript that has to come back `true`, and fails with the message you wrote.

- **Two prompts a person can pick.** `repair_flow` fixes a flow against the page it now fails on; `build_flow` walks a task by hand and saves what worked.

- **A failed run says where to read and which prompt repairs it.**

- **`press_key` takes the browser's key names, single characters and combinations** — `ArrowLeft`, `/`, `Control+a`, `Shift+Tab`.

- **`drag` drags an element onto another, or by an offset** — `drag(selector={"css": ".card"}, to={"css": ".done"})` or `drag(selector={"css": "input[type=range]"}, by_x=120)`. Real pointer input, so range sliders respond, and on Chrome it drives native HTML5 drag-and-drop as well.

- **`interact` takes `glide`** — the pointer travels in steps instead of jumping, for interfaces that watch movement rather than arrival.

- **`assert` takes `stable_for`** — the answer must still be true that many seconds later, which is what a guard needs and what asking until true cannot give it.

- **`upload_file` takes `kept`**, the name of a file `keep_file` kept — download an export from one site and upload it to another without the bytes passing through you.

- **`open_session(fresh=true)`** opens on a blank page instead of returning to the one your session was last on.

### Changed

- **The server's instructions name the embedded skill**, so a client is told where the how-to lives when it connects rather than after its first failure. Omitted when the skill is not being served.

- **BREAKING: `ROUTE_PREFIX` mounts the whole server**, and defaults to `/`. Every tree is fixed beneath it — `/browser`, `/flows`, `/files`, `/admin`, `/mcp`, `/openapi.yaml` — where it used to rename `/browser` while everything else stayed put.

- **The admin UI is at the server root**, with its views after the hash (`#/sessions/<name>`), so a view survives a reload and can be linked to. `/admin` redirects there and remains the API the page calls.

- **BREAKING: every session is named by its caller.** Add `?session=<name>` to the URL or send an `X-Session-Key` header; sending both, or neither, is refused. There is no `session_id` on any tool, in any request body, or in any result — call again with the same name to get the same browser back.

- **BREAKING: the HTTP surface is REST.** `GET /flows/{name}`, `PUT` to save it, `DELETE` to remove it, `POST /flows/{name}/runs` to run it; `POST /browser` opens your browser, `DELETE /browser` ends it, `GET /browser` says what you are holding; a mouse action is a path — `POST /browser/interact/click`. Files are `GET /files` and `PUT /files/{name}/kept`.

- **BREAKING: `xpath` and `css` are one `selector`.** `interact(selector={"css": "button.go"})`, and `drag` takes `selector` and `to`. Exactly one of the two, never both — and never a fallback from one to the other.

- **`SAVED_SESSIONS` is gone**, along with the two session modes it switched between. There is one contract now.

- **A browser opened over HTTP is a session like any other** — it appears in the admin list, slides its TTL, and is reopened where it left off after the Grid reaps it.

- **Screenshots are kept with the session's files by default**, and come back with a link anyone can open — signed and time-limited when the server has a token, a plain path when authentication is off. `screenshot(save=false)` opts out, and a page that refuses the download returns `file_error` with the image.

- **BREAKING:** a stored file is now described the way `session_files` describes one — `created` instead of `creationTime`, plus `content_type`, `image`, `kept`, `url` and `absolute_url`. Affects the `file` in `screenshot` and `save_pdf` results.

- **Tools list their fixed choices in their schemas** — every `interact`, `dialog` and `frame` action, and `open_session`'s browsers — so a client can show them, and a flow naming one that does not exist is refused when it is saved.

- **Every mouse gesture moves the pointer onto the element first**, so after a click the pointer is on what you clicked and a `:hover` menu stays open across it. The click itself is unchanged, so a covered target is still refused.

- **`outline` says what *reveals* a hidden element, not just what blocks it** — `revealed_by` carries the trigger's selector and `open_with` says whether to click it or hover it.

- **A run report says where each step went** when the page changed, without `verbose`.

- **A saved flow that starts on whatever page you happen to be on is warned about** — not refused.

### Fixed

- **An unreachable Grid no longer writes its credentials into the log.** The URL is stripped from every failure message and from the traceback, not only from the one failure known to quote it.

- **A flow step that captures a file says where it went.** A screenshot's link is in the run report without needing `return: true` — a capture nobody can find cannot show anyone what it saw.

- **The admin flow panel shows a selector as one expression** — `css button.go` — instead of a raw JSON object.

- **The Grid's URL no longer appears with its credentials** in `/ready` or `/info`, which answer to anyone.

- **A click on a page that repaints itself is no longer racy** — the element is found again and the action retried once, rather than failing with a stale reference. Found by the admin page's own session list, which refreshes every two seconds.

- **The admin page lists sessions again on Redis** — it went blank once any browser had been pointed at something.

- **A screenshot of a page the browser will not download from no longer costs fifteen seconds.** It says so straight away and still returns the image.

- **A saved file is named for what it actually is** — `screenshot(filename="chart.pdf")` is stored as a PNG.

- **A hover onto something the pointer was already on did nothing and reported success.** The pointer now steps aside first, and the result says `nudged`.

- **The advice for a hidden menu said "hover" even when the page said it opens on click.** It reads `aria-expanded` now and says which.

- **`outline` no longer offers a selector built from a container's concatenated descendant text**, and no longer skips an `<a>` for having no `href`.

- **An unkept file says what would keep it** — `keep_with` on every entry whose link dies with the browser.

- **A glide to something below the fold works.** It used to send coordinates outside the window, which WebDriver refuses, and the whole move was lost.

- **A drag step with no element or no destination is refused when it is saved**, rather than at run time.

- **`upload_file` naming a kept file that is not there answers 400**, like naming a `path` that is not there — not 500.

- **`POST /browser/upload` takes `session`**, naming the library a kept file belongs to — the same way `/files/keep` already does, so a file kept into a named session can be uploaded back out of it.

- **A drag that failed because the browser had gone says so** — 404 with the fix, instead of 400 blaming the element's shape.

- **A drag whose source is taller than the window works.** The pointer's position is now where WebDriver actually puts it — the element's in-view center — rather than the center of a rectangle running off the screen.

- **A flow that uploads a kept file reads it from the library the run belongs to**, not from the shared `global` one.

- **`assert` refuses a `stable_for` it cannot read** instead of silently dropping the stability check, and no longer accepts an answer a slow script returned after `wait_timeout` had passed.

## [0.1.0] - 2026-09-12

0.0.2 could drive a browser. This one lets an agent keep what it worked out.
Save a sequence of steps as a named flow, give it parameters, and run the whole
thing in one call — including steps that type a credential the model is never
shown. The admin UI grew a panel for reading and editing them.

### Added

- **Saved flows.** Save a sequence of steps under a name and run the whole thing in one call with `run_flow` — a twelve-step form becomes one call instead of twelve. Set `FLOW_DATA_DIR` to turn them on.

- **Flows take parameters.** Declare them and write `${name}` in any argument of any step — `url: ${site}/orders/${id}` — so one flow serves every account and every environment.

- **Type a secret you never see.** Give `write` a `secret` naming one instead of `text`, and the server reads it and types it, in a flow step or a single call. It never becomes an argument string, so it cannot be assembled into one by mistake.

- **A secrets catalogue.** Point `SECRETS_DIRS` at a directory per secret and a file per key — the shape Kubernetes already mounts — and `list_secrets` shows an agent what it may use. A secret can be leashed to the sites it is allowed on. Values are never returned by anything.

- **A shared `global` flow library** every session can list and run, which only an operator can change.

- **Kept files.** `keep_file` copies a download out of the browser so it survives the browser being reaped, switched or ended, and `session_files` lists both kinds together.

- **The admin UI reads and edits flows.** Every session's flows beside its files: what a flow takes, what it does, and what any step or parameter holds. Edit the YAML, move a flow to or from `global`, or delete it.

- **CSS selectors.** Every tool that acts on an element now takes `css` as well as `xpath` — pass one or the other.

- **A flow run answers with the steps you marked `return: true`** — any number of them, and nothing else.

- `screenshot(save=true)` now tells you what the file was called, which is the name `keep_file` takes.

- The built-in skill teaches flows and secrets, and the [wiki](https://github.com/kubed-io/selenium-flow/wiki) documents them with a page per endpoint.

### Changed

- **HTTP errors now say whose fault they are**: `400` for a request you can fix, `404` for a browser that has ended, `503` for a Grid that is unreachable or full. They were all `500`.

- **`Clear downloads` lists exactly what it will remove** before it removes it.

- Error messages no longer carry the driver's stack trace.

### Fixed

- **A browser stays usable after logging in.** Chrome's "Save password?" prompt took the keyboard and mouse for itself, so every click and keystroke after a login silently did nothing — while every call still reported success.

## [0.0.2] - 2026-09-10

The first release. Everything is new, which is why there is no *Changed* or
*Fixed* below — both are relative to a version somebody is running, and there
isn't one.

### Added

- **Drive a real Chrome or Firefox browser from an agent.** Fourteen actions: open and end a browser, navigate, click, hover, type, press keys, read an element, screenshot, print to PDF, upload a file, switch frames, answer dialogs, resize, and run JavaScript.

- **Every action is an MCP tool *and* a plain HTTP endpoint**, one to one. Hand the whole job to an agent over MCP, or drive the same actions yourself from an n8n HTTP node when you want exact control.

- **The browser stays open between calls**, keeping its page, cookies and scroll position — it lives on the Grid, so a restart of this server does not lose it.

- **The server can hold your browser for you.** Name your session with `?session=<name>` on the MCP URL or an `X-Session-Key` header, and `session_id` becomes optional on every call.

- **A session outlives its browser.** When the Grid reaps one, or an operator ends it, the session keeps the browser choice, the window size and the page it was on — so `open_session()` with no arguments puts you back where you were.

- **Chrome or Firefox, chosen per session** with `open_session(browser="firefox")`. Every other action behaves identically on either.

- **`session://current` says what you are holding**: the browser, the page, the window size, whether you are inside a frame, and whether the Grid still has it. Reading it never opens a browser.

- **Screenshots come back as images an agent can see** — the viewport, one element, or the whole scrollable page.

- **`save_pdf` prints with the browser's own print engine**, so the text stays selectable and the whole document is included rather than just the viewport.

- **Everything the browser downloads is kept with the session**, alongside anything saved with `screenshot(save=true)` or `save_pdf`, and listed as `session://files`.

- **Signed file URLs**, so a screenshot can be shown in a chat transcript or an `<img>` tag rather than described. Rotating the server token revokes every link.

- **An admin UI at `/admin`**: live sessions, what each has downloaded, clickable thumbnails, the Grid's own console, and buttons to clear a session's files or end its browser. It updates itself as things change.

- **Bearer token auth on both surfaces.** `/health` stays open so a kubelet can probe a pod that has no credentials, and reports Grid readiness rather than just process liveness.

- **`GET /openapi.yaml`** describing the HTTP surface, generated from the MCP tool schemas so the two contracts cannot drift.

- **An Agent Skill ships inside the wheel**, written as an index so an agent loads only the reference its task needs.

- **MCP Apps components**: a host that implements the extension renders a file grid instead of JSON.

- **Sessions in memory or Redis**, and `--stateless` for running more than one replica.

- **Ships as the `kubed/selenium-flow` image**, and as a wheel attached to each release. The manual is the [wiki](https://github.com/kubed-io/selenium-flow/wiki).
