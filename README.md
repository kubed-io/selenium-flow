# 🌊 Selenium Flow

<!-- mcp-name: io.kubed/selenium-flow -->

**One browser, many calls.** Selenium Flow gives your AI agents a real Chrome or Firefox on your own [Selenium Grid][] and keeps it open between calls: same page, same cookies, still signed in. Agents drive it over [MCP][]. An [n8n][] workflow, a script or `curl` drives the same actions over plain HTTP.

[![🧪 Test](https://github.com/kubed-io/selenium-flow/actions/workflows/test.yml/badge.svg)](https://github.com/kubed-io/selenium-flow/actions/workflows/test.yml)
[![🛡️ Quality](https://github.com/kubed-io/selenium-flow/actions/workflows/quality.yml/badge.svg)](https://github.com/kubed-io/selenium-flow/actions/workflows/quality.yml)
[![📸 Image Builder](https://github.com/kubed-io/selenium-flow/actions/workflows/image.yml/badge.svg)](https://github.com/kubed-io/selenium-flow/actions/workflows/image.yml)
[![📖 Wiki](https://github.com/kubed-io/selenium-flow/actions/workflows/wiki.yml/badge.svg)](https://github.com/kubed-io/selenium-flow/wiki)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/kubed-io/selenium-flow/blob/main/LICENSE)
[![Release](https://img.shields.io/github/v/release/kubed-io/selenium-flow?logo=github)](https://github.com/kubed-io/selenium-flow/releases)
[![PyPI](https://img.shields.io/pypi/v/kubed-selenium-flow?logo=pypi&logoColor=white)](https://pypi.org/project/kubed-selenium-flow/)
[![Docker](https://img.shields.io/docker/v/kubed/selenium-flow?sort=semver&logo=docker&logoColor=white&label=docker)](https://hub.docker.com/r/kubed/selenium-flow)
[![MCP Registry](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0.1%2Fservers%2Fio.kubed%252Fselenium-flow%2Fversions%2Flatest&query=%24.server.version&label=MCP%20Registry)](https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fselenium-flow/versions/latest)
[![FastMCP](https://img.shields.io/badge/FastMCP-4-8a2be2)](https://gofastmcp.com/)

---

## 🧠 A browser that waits for you

Name a workspace and the browser that belongs to that name is yours. There's no session id to carry around: call again with the same name after a reconnect or a client restart, and you're back in the same browser on the same page.

```
https://selenium.example.com/mcp?workspace=research-bot
```

The browser lives on the Grid, so the server can restart without closing a tab, and with [Redis][] as its store it still knows whose browser is whose afterwards. When the Grid reaps a browser that sat idle, the workspace keeps its page and settings, and the next call opens a new one on the same page.

📖 [Workspaces][wiki-workspaces] · [Deployment][wiki-deployment]

---

## 🔌 Every action over MCP and over HTTP

Twenty actions, from [`navigate`](https://github.com/kubed-io/selenium-flow/wiki/navigate) and [`write`](https://github.com/kubed-io/selenium-flow/wiki/write) to [`outline`](https://github.com/kubed-io/selenium-flow/wiki/outline), [`screenshot`](https://github.com/kubed-io/selenium-flow/wiki/screenshot) and [`execute_script`](https://github.com/kubed-io/selenium-flow/wiki/execute_script). Each one is an MCP tool and an HTTP endpoint built from one definition, with the same arguments and the same answer. Hand a whole job to an agent, or drive the same steps from an n8n HTTP Request node or a shell. With the quick start below running, this reads the first paragraph of the page the `demo` workspace has open:

```bash
curl -X POST localhost:8000/browser/extract \
  -H 'Sf-Workspace: demo' -H 'Content-Type: application/json' \
  -d '{"selector": {"xpath": "//p"}}'
```

A running server publishes the whole HTTP side as an [OpenAPI][] document at `/openapi.yaml`.

📖 [Actions][wiki-actions] · [HTTP API][wiki-http-api] · [n8n setup][wiki-installing-n8n]

---

## 🔁 Flows: do it once, run it in one call

Drive a form once, save the steps under a name, and every run after that is one call:

```
run_flow(name="sign-up", params={"email": "a@example.com"})
```

Saving checks every step against the live tool schemas, so a typo fails when you save the flow, before it can stop a run halfway through a form:

```
this flow cannot be saved:
- step 1: extract selector takes xpath or css, not xpth
```

The same flow runs in Chrome or Firefox without an edit. Tell it which sites and paths it belongs to, and an agent that lands on a matching page finds it named in `flows_here`.

📖 [Flows][wiki-flows] · [`run_flow`](https://github.com/kubed-io/selenium-flow/wiki/run_flow)

---

## 🔐 Passwords the agent never sees

Put credentials on the server the way [Kubernetes][] mounts a Secret, a folder per secret and a file per key, and list the sites each one may be typed on. The agent sees names and keys. Where a value would go, it names the one it wants:

```
write(selector={"css": "#password"}, secret={"name": "nextcloud", "key": "password"})
```

The server types it, and only on a site the secret allows. If the value turns up later in anything the agent reads, a page's text, an error or a resource, it reads `[secret:nextcloud/password]` in its place.

📖 [Secrets][wiki-secrets]

---

## 👀 Watch it work, and take the wheel

The admin page at the server's root shows each workspace's browser live. When the agent hits a captcha or a sign-in it can't do, press Control and the browser is yours. While you hold it the agent can still read the page, and anything that would change it is refused with a note telling the agent to wait. Hand it back, and the agent's next result says how long you had it and which pages you went through.

📖 [Live view][wiki-live-view] · [Administration][wiki-administration]

---

## 🍪 Sign in once

Sign in, then call `save_site_data`. Every browser the workspace opens after that, including the one that replaces a reaped browser, has the cookies and storage back before its first page loads, so the agent is still signed in.

📖 [`save_site_data`](https://github.com/kubed-io/selenium-flow/wiki/save_site_data)

---

## 🧭 It teaches the agent how to drive it

The server ships five [Agent Skills][] written for the version you're running, served over MCP. An agent starts at `skill://selenium-flow/driving-a-browser/SKILL.md` and reads only the reference its task needs. Clients that load agents over MCP also get the explorer, which maps a site in a browser of its own beside yours and saves the flows it finds.

📖 [The skills and the explorer][plugin]

---

## 📦 Install

[PyPI][pypi-project]

```sh
pip install kubed-selenium-flow
selenium-flow
```

[uvx][]

```sh
uvx kubed-selenium-flow
```

[Docker Hub][docker-hub-image]

```sh
docker run -i --rm -e GRID_URL kubed/selenium-flow --transport stdio
```

[MCP Registry][] · [io.kubed/selenium-flow][registry-entry]

Each one needs `GRID_URL` set to the address of your Selenium Grid, such as `http://grid.example.com:4444`. Unset, it's `http://localhost:4444`. The Docker line passes `GRID_URL` from your shell into the container, where `localhost` is the container itself, so give it an address the container can reach. Clients, HTTP serving and the details: [Installing][wiki-installing].

---

## 🚀 Quick start

You need [Docker][] with Compose. This starts the server on port 8000, with auth off, and a Chromium Grid beside it:

```bash
git clone https://github.com/kubed-io/selenium-flow.git && cd selenium-flow
docker compose up --build
```

Open a browser over HTTP:

```bash
curl -X POST localhost:8000/browser \
  -H 'Sf-Workspace: demo' -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com", "width": 1280, "height": 800}'
```

Point an MCP client at `http://localhost:8000/mcp?workspace=demo` and it joins that same browser. Open `http://localhost:8000` to watch it in the `demo` workspace's Live tab. 👀

[Getting started][wiki-getting-started] walks through it step by step. In production, set `AUTH_TOKEN` and send it as `Authorization: Bearer <token>`; see [Authentication][wiki-authentication].

---

## 📚 Where next

- [The wiki][wiki]: [Installing][wiki-installing] for [Claude Code][], [VS Code][], n8n and others, [Deployment][wiki-deployment], [Kubernetes][wiki-kubernetes], [Configuration][wiki-configuration] and a page per action.
- [kubed-mcp][quick-mcp], the [FastMCP][] platform Selenium Flow is built on. Two sibling servers are built on it too: [mcp-kb][], which serves Agent Skills and prompts from git and [WebDAV][], and [Hotline][], which connects agents over MCP and [A2A][].
- [CONTRIBUTING.md][contributing]: set up the repo, run the tests, ship a release.
- [Issues][issues]: questions, bugs and ideas.

---

## 🔗 References

- [Selenium Grid][]: runs the browsers, on one machine or across many.
- [Model Context Protocol][MCP]: how agents call tools and read resources.
- [n8n][]: workflow automation, with AI agents and an HTTP Request node.
- [FastMCP][]: the Python MCP framework underneath kubed-mcp.
- [Agent Skills][]: the folder format for skills an agent loads on demand.
- [OpenAPI][]: the format of the HTTP contract.
- [Redis][]: where workspaces can be kept across restarts.
- [Kubernetes][]: runs containers; the secrets folder follows the layout of its mounted Secrets.
- [Docker][]: runs the quick start.
- [uvx][]: runs a Python package without installing it.
- [MCP Registry][]: the public list of MCP servers.
- [WebDAV][] and [A2A][]: the protocols behind mcp-kb and Hotline.

---

## 📜 Licence

MIT. See [LICENSE][license].

Not affiliated with, endorsed by, or sponsored by the Selenium project. "Selenium" is a trademark of the Software Freedom Conservancy, used here only to identify the software this server drives.

[A2A]: https://a2a-protocol.org/
[Agent Skills]: https://agentskills.io/
[Claude Code]: https://code.claude.com/docs/en/overview
[contributing]: https://github.com/kubed-io/selenium-flow/blob/main/CONTRIBUTING.md
[Docker]: https://docs.docker.com/get-started/
[docker-hub-image]: https://hub.docker.com/r/kubed/selenium-flow
[FastMCP]: https://gofastmcp.com/
[Hotline]: https://github.com/kubed-io/hotline
[issues]: https://github.com/kubed-io/selenium-flow/issues
[Kubernetes]: https://kubernetes.io/
[license]: https://github.com/kubed-io/selenium-flow/blob/main/LICENSE
[MCP]: https://modelcontextprotocol.io/
[MCP Registry]: https://registry.modelcontextprotocol.io/
[mcp-kb]: https://github.com/kubed-io/mcp-kb
[n8n]: https://n8n.io/
[OpenAPI]: https://www.openapis.org/
[plugin]: https://github.com/kubed-io/selenium-flow/tree/main/plugin
[pypi-project]: https://pypi.org/project/kubed-selenium-flow/
[quick-mcp]: https://github.com/kubed-io/quick-mcp
[Redis]: https://redis.io/
[registry-entry]: https://registry.modelcontextprotocol.io/v0.1/servers/io.kubed%2Fselenium-flow/versions/latest
[Selenium Grid]: https://www.selenium.dev/documentation/grid/
[uvx]: https://docs.astral.sh/uv/guides/tools/
[VS Code]: https://code.visualstudio.com/
[WebDAV]: https://datatracker.ietf.org/doc/html/rfc4918
[wiki]: https://github.com/kubed-io/selenium-flow/wiki
[wiki-actions]: https://github.com/kubed-io/selenium-flow/wiki/Actions
[wiki-administration]: https://github.com/kubed-io/selenium-flow/wiki/Administration
[wiki-authentication]: https://github.com/kubed-io/selenium-flow/wiki/Authentication
[wiki-configuration]: https://github.com/kubed-io/selenium-flow/wiki/Configuration
[wiki-deployment]: https://github.com/kubed-io/selenium-flow/wiki/Deployment
[wiki-flows]: https://github.com/kubed-io/selenium-flow/wiki/Flows
[wiki-getting-started]: https://github.com/kubed-io/selenium-flow/wiki/Getting-Started
[wiki-http-api]: https://github.com/kubed-io/selenium-flow/wiki/HTTP-API
[wiki-installing]: https://github.com/kubed-io/selenium-flow/wiki/Installing
[wiki-installing-n8n]: https://github.com/kubed-io/selenium-flow/wiki/Installing#n8n
[wiki-kubernetes]: https://github.com/kubed-io/selenium-flow/wiki/Kubernetes
[wiki-live-view]: https://github.com/kubed-io/selenium-flow/wiki/Live-View
[wiki-secrets]: https://github.com/kubed-io/selenium-flow/wiki/Secrets
[wiki-workspaces]: https://github.com/kubed-io/selenium-flow/wiki/Workspaces
