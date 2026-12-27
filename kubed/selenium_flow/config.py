"""Every setting this server reads, as sections registered with kubed-mcp.

kubed-mcp reads the file, the environment and the flags, in that order of
precedence, and says where each value came from. This module holds what is
this server's own: each section's names, written out (`redis.host` is
`REDIS_HOST` and `--redis-host`; `server`'s drop the section, so `server.port`
is `PORT`, and `logging`'s are `LOG_*`), the rules a section keeps, and the
Settings tab.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import kubed.mcp
from kubed.mcp import Config, Field, NoDecode, Source, config, config_schema
from kubed.mcp import auth as mcp_auth
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    JsonValue,
    SecretStr,
    StrictBool,
    field_validator,
    model_validator,
)

from .core.defaults import DEFAULT_GRID_URL, normalize_browser
from .core.session_caps import check as check_capabilities
from .names import INBOX_DIR, WORKSPACES_DIR, valid_name
from .urls import without_userinfo


def _parts(value, sep: str):
    """A list given as one string, split on ``sep``, each part trimmed and a
    blank one dropped. A non-string element, or a value that is neither a
    string nor a list, is left for pydantic's list[str] check to refuse."""
    if isinstance(value, str):
        value = value.split(sep)
    if not isinstance(value, list):
        return value
    return [
        part.strip() if isinstance(part, str) else part
        for part in value
        if not (isinstance(part, str) and not part.strip())
    ]


# NoDecode: kubed-mcp would otherwise JSON-decode a list read from env, and
# `SECRETS_DIRS=/a:/b` is not JSON.
CommaList = Annotated[list[str], NoDecode, BeforeValidator(lambda v: _parts(v, ","))]
# A blank entry is dropped, so `dirs: [""]` is no dirs and never
# FilesystemSource("") on the cwd.
PathList = Annotated[
    list[str], NoDecode, BeforeValidator(lambda v: _parts(v, os.pathsep))
]
# A path setting, where blank is unset.
OptionalPath = Annotated[
    str | None, AfterValidator(lambda v: (v or "").strip() or None)
]


class Section(BaseModel):
    """A group of settings. Unknown keys are refused, so a typo stops the boot."""

    # A rejected value can be a credential (an allowed URL's userinfo, a
    # secret's inline value), and pydantic's errors quote `input_value`.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class FromFile(Section):
    """A workspace mapping's key read from a file (SEC-76)."""

    file: str
    masked: StrictBool = True


class FromEnv(Section):
    """A workspace mapping's key read from an environment variable (SEC-76)."""

    env: str
    masked: StrictBool = True


class KeyValue(Section):
    """A config key's value, a reference or text in place, and whether the
    scrub hides it (SEC-7)."""

    value: SecretStr = Field(references="optional")
    masked: StrictBool = True


class KeySettings(Section):
    """Settings for a key a directory provides; its value stays the directory's."""

    masked: StrictBool


def no_file_or_env(keys):
    """``keys`` as written, or SEC-7's error for a `{file}` or `{env}` mapping,
    naming the key and never what it holds."""
    if not isinstance(keys, dict):
        return keys
    for name, key in keys.items():
        if isinstance(key, dict) and "file" in key:
            raise ValueError(
                f"key `{name}`: `{{file: <path>}}` is no longer read: "
                "write `file://<path>`"
            )
        if isinstance(key, dict) and "env" in key:
            raise ValueError(
                f"key `{name}`: `{{env: <NAME>}}` is no longer read: "
                "write `env://<NAME>`"
            )
    return keys


def bare_origins(urls: list[str]) -> list[str]:
    """Each leash line rebuilt as its bare origin, or a ValueError (SEC-11)."""
    # Local: secrets.py imports this module for the key references.
    from .secrets import _shown, declared_origin

    origins = []
    for url in urls:
        origin = declared_origin(url)
        if origin is None:
            # `_shown`, never the line: a refused line may carry credentials.
            raise ValueError(
                f"{_shown(url)} is not a bare origin like https://example.com"
            )
        origins.append(origin)
    return origins


def key_names(keys: dict) -> dict:
    """``keys``, or a ValueError for a name that is empty or starts with ``_``."""
    for name in keys:
        if not name or name.startswith("_"):
            raise ValueError(f"key {name!r}: a key cannot be empty or start with _")
    return keys


class SecretEntry(Section):
    description: str | None = None
    allowed_urls: list[str] | None = None
    # A string is a reference or text in place, which kubed-mcp tells apart; a
    # reference that finds nothing doesn't stop the load (SEC-7, SEC-15). Each
    # mapping forbids extra keys, so `{}` matches neither and is refused, and
    # `masked` is strict: a stray "no" or 0 must not unmask a key.
    keys: dict[str, SecretStr | KeyValue | KeySettings] = Field(
        default_factory=dict, references="optional"
    )

    @field_validator("allowed_urls")
    @classmethod
    def _origins(cls, urls):
        return None if urls is None else bare_origins(urls)

    @field_validator("keys", mode="before")
    @classmethod
    def _no_file_or_env(cls, keys):
        return no_file_or_env(keys)

    @field_validator("keys")
    @classmethod
    def _key_names(cls, keys):
        return key_names(keys)


class TempSettings(Section):
    """Temp secrets' settings: the key that seals their values, if any.

    A reference only, which must find the key at boot (CFG-63);
    `temp_secrets.read_key` reads it when the server is built.
    """

    key: SecretStr | None = Field(None, references=True)

    @field_validator("key", mode="before")
    @classmethod
    def _a_reference(cls, value):
        """A reference arrives as a secret string; text in place as a `str`,
        and the old mappings as a `dict`. Never quotes what it refuses."""
        if isinstance(value, dict) and "file" in value:
            raise ValueError(
                "secrets.temp.key: `{file: <path>}` is no longer read: "
                "write `file://<path>`"
            )
        if isinstance(value, dict) and "env" in value:
            raise ValueError(
                "secrets.temp.key: `{env: <NAME>}` is no longer read: "
                "write `env://<NAME>`"
            )
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, (str, dict)):
            raise ValueError(
                "secrets.temp.key must be a reference: write env://NAME or file://PATH"
            )
        return value


# Both sections are kubed-mcp's, extended where this server adds to them (AUTH-60).
# The same extras and hidden input as Section: a rejected issuer can carry a
# credential in its userinfo.
@config("auth")
class AuthSettings(mcp_auth.AuthSettings):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


@config("oidc")
class OidcSettings(mcp_auth.OidcSettings):
    # The issuer, audience and jwks_uri are refused together at load, by
    # kubed-mcp's model validator (AUTH-60). The rules that read the token or
    # the admin UI's settings stay in oidc_problem(), checked when the server
    # is built (AUTH-48).
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    client_id: str | None = Field(
        None,
        doc="The admin UI's public client; setting it offers Sign in with OIDC.",
        env="OIDC_CLIENT_ID",
        arg="--oidc-client-id",
    )
    admin_roles: CommaList = Field(
        default_factory=list,
        doc="A JWT from the admin UI holding one of these is the admin.",
        env="OIDC_ADMIN_ROLES",
        arg="--oidc-admin-roles",
    )


@config("grid")
class GridSettings(Section):
    url: str = Field(
        DEFAULT_GRID_URL,
        doc="The Selenium Grid hub.",
        env="GRID_URL",
        arg="--grid-url",
    )
    console_url: str = Field(
        "/",
        doc="Where the Grid console tab is framed from.",
        env="GRID_CONSOLE_URL",
        arg="--grid-console-url",
    )


@config("workspace")
class WorkspaceSettings(Section):
    ttl: int = Field(
        86400,
        doc="Seconds a workspace is kept after its last use.",
        env="WORKSPACE_TTL",
        arg="--workspace-ttl",
    )


def _json_object(value):
    """A mapping setting given as a string: a JSON object."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("must be a JSON object") from None
    if not isinstance(value, dict):
        raise ValueError("must be a JSON object")
    return value


@config("session")
class SessionSettings(Section):
    browser: Literal["chrome", "firefox"] | None = Field(
        None,
        doc="chrome or firefox, for new sessions.",
        env="SESSION_BROWSER",
        arg="--session-browser",
    )
    width: int | None = Field(
        None,
        doc="Window width for new sessions.",
        env="SESSION_WIDTH",
        arg="--session-width",
    )
    height: int | None = Field(
        None,
        doc="Window height for new sessions.",
        env="SESSION_HEIGHT",
        arg="--session-height",
    )
    page_load_timeout: int | None = Field(
        None,
        doc="Seconds a page may take to load.",
        env="SESSION_PAGE_LOAD_TIMEOUT",
        arg="--session-page-load-timeout",
    )
    script_timeout: int | None = Field(
        None,
        doc="Seconds a script may run.",
        env="SESSION_SCRIPT_TIMEOUT",
        arg="--session-script-timeout",
    )
    # Not an open's default: `FROM_CONFIG` does not list it, so no session
    # remembers it.
    keep_alive: int = Field(
        900,
        ge=0,
        le=3600,
        doc="Seconds a browser is kept alive after its last call, "
        "0 for off; each holds a Grid slot.",
        env="SESSION_KEEP_ALIVE",
        arg="--session-keep-alive",
    )
    sub_ttl: int = Field(
        3600,
        gt=0,
        doc=(
            "Seconds a session that is not first in its workspace's list is kept "
            "after its last use."
        ),
        env="SESSION_SUB_TTL",
        arg="--session-sub-ttl",
    )
    version: str | None = Field(
        None,
        doc="The browser version new sessions ask for, such as 152.",
        env="SESSION_VERSION",
        arg="--session-version",
    )
    # kubed-mcp decodes the JSON from env or a flag; a string in the file is
    # parsed below, so a bad one is refused naming this setting.
    capabilities: dict[str, JsonValue] = Field(
        default_factory=dict,
        doc="W3C capabilities every new session sends, under the "
        "caller's, as a JSON object.",
        env="SESSION_CAPABILITIES",
        arg="--session-capabilities",
    )

    @field_validator("browser", mode="before")
    @classmethod
    def _browser(cls, value):
        return normalize_browser(value) if value not in (None, "") else None

    @field_validator("version", mode="before")
    @classmethod
    def _version(cls, value):
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("capabilities", mode="before")
    @classmethod
    def _capabilities_json(cls, value):
        return _json_object(value)

    @field_validator("capabilities")
    @classmethod
    def _capabilities_owned(cls, value):
        # Refused at boot, naming the option, instead of at every open.
        check_capabilities(value, where="session.capabilities")
        return value


@config("data")
class DataSettings(Section):
    dir: OptionalPath = Field(
        None,
        doc=(
            "Where workspaces and recordings live. Unset turns flows, kept files "
            "and recordings off."
        ),
        env="DATA_DIR",
        arg="--data-dir",
    )


@config("capture")
class CaptureSettings(Section):
    ttl: int = Field(
        10_800,
        ge=60,
        doc="Seconds captured console and network entries are kept after "
        "the last one arrived.",
        env="CAPTURE_TTL",
        arg="--capture-ttl",
    )


@config("live")
class LiveSettings(Section):
    """The admin UI's live view: selenium-flow proxies a session's VNC stream
    and answers its password itself."""

    enabled: bool = Field(
        True,
        doc="Offer the admin UI's live view of a browser.",
        env="LIVE_ENABLED",
        arg="--live-enabled",
    )
    # A reference only, which may find nothing at boot: it is read at every
    # connect (LIVE-6).
    password: SecretStr | None = Field(
        None,
        doc="The Grid's VNC password: env://NAME or file://PATH, read at each connect.",
        env="LIVE_PASSWORD",
        arg="--live-password",
        references="optional",
    )
    # At least 15: the page's heartbeat is fixed at 10 s, so a shorter grace
    # would drop a viewer whose tab is in plain sight.
    grace: int = Field(
        30,
        ge=15,
        doc="Seconds a live viewer may send no presence before it is dropped.",
        env="LIVE_GRACE",
        arg="--live-grace",
    )

    @model_validator(mode="before")
    @classmethod
    def _no_password_file(cls, data):
        if isinstance(data, dict) and "password_file" in data:
            raise ValueError(
                "live.password_file is no longer read: "
                "write live.password: file://<path>"
            )
        return data

    @field_validator("password", mode="before")
    @classmethod
    def _a_reference(cls, value):
        """A reference arrives as a secret string; text in place as a `str`."""
        if isinstance(value, str):
            if not value.strip():
                return None
            raise ValueError(
                "live.password must be a reference: write env://NAME or file://PATH"
            )
        return value


@config("recording")
class RecordingSettings(Section):
    enabled: bool = Field(
        False,
        doc="The Grid's recordings reach recording.dir.",
        env="RECORDING_ENABLED",
        arg="--recording-enabled",
    )
    dir: OptionalPath = Field(
        None,
        doc="Where the Grid's recordings arrive. Unset is data.dir/recordings.",
        env="RECORDING_DIR",
        arg="--recording-dir",
    )
    wait: int = Field(
        600,
        ge=30,
        doc="Seconds after a browser ends to wait for its recording.",
        env="RECORDING_WAIT",
        arg="--recording-wait",
    )
    watch: Literal["auto", "events", "poll"] = Field(
        "auto",
        doc="auto, events or poll: how recording.dir is watched.",
        env="RECORDING_WATCH",
        arg="--recording-watch",
    )
    poll: int = Field(
        1000,
        ge=200,
        doc="Milliseconds between looks, when polling.",
        env="RECORDING_POLL",
        arg="--recording-poll",
    )
    settle: int = Field(
        10,
        ge=0,
        doc="Seconds a finished recording sits unchanged before it is "
        "filed, so its transport is done with it.",
        env="RECORDING_SETTLE",
        arg="--recording-settle",
    )


@config("secrets")
class SecretsSettings(Section):
    dirs: PathList = Field(
        default_factory=list,
        doc="Directories of secrets. First match wins.",
        env="SECRETS_DIRS",
        arg="--secrets-dirs",
    )
    # Structure, not a value: only the file sets it, so it has no env name and
    # no flag.
    entries: dict[str, SecretEntry] = Field(
        default_factory=dict, doc="Secrets defined in the config file."
    )
    # Structure too, for the same reason.
    temp: TempSettings = Field(
        default_factory=TempSettings,
        doc="Temp secrets: the key that seals their values in the store, if any.",
    )

    @field_validator("entries")
    @classmethod
    def _names(cls, entries):
        for name in entries:
            valid_name(name, "secret name")
        return entries


@config("mcp")
class McpSettings(Section):
    apps: bool = Field(
        True, doc="Offer MCP Apps views.", env="MCP_APPS", arg="--mcp-apps"
    )


@config("security")
class SecuritySettings(Section):
    frame_ancestors: CommaList = Field(
        default_factory=list,
        doc=(
            "Origins allowed to frame the admin page, e.g. a Nextcloud or "
            "Grafana host; empty forbids framing."
        ),
        env="SECURITY_FRAME_ANCESTORS",
        arg="--security-frame-ancestors",
    )

    @field_validator("frame_ancestors")
    @classmethod
    def _origins(cls, origins):
        # Each entry is pasted into a Content-Security-Policy header, so one
        # that carries a `;`, a space or a non-ASCII character would add a
        # directive or crash the response, and `*` or `none` would defeat it.
        # A refused entry is quoted without its userinfo: it may be a credential.
        for origin in origins:
            if origin in ("*", "none", "'none'"):
                raise ValueError(
                    f"{origin!r} is not an origin: list the hosts that may "
                    "frame the page; the list is empty by default, which "
                    "forbids framing"
                )
            if not _ORIGIN.fullmatch(origin):
                raise ValueError(
                    f"{without_userinfo(origin)!r} is not an origin: write "
                    "scheme://host[:port], or scheme://*.host for every "
                    "subdomain, in printable ASCII"
                )
        return origins


_ORIGIN = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://(\*\.)?[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?"
    r"(:[0-9]{1,5})?"
)


@config("server")
class ServerSettings(kubed.mcp.ServerSettings):
    """kubed-mcp's server section with this server's defaults: it listens on
    every address, and holds where it is mounted and reached."""

    host: str = Field("0.0.0.0", doc="Address to listen on.", env="HOST", arg="--host")
    port: int = Field(
        8000, ge=1, le=65535, doc="Port to listen on.", env="PORT", arg="--port"
    )
    # kubed-mcp's own leaf and bounds; redeclared only for a one-line description.
    graceful_timeout: float = Field(
        15,
        ge=0,
        doc=(
            "Seconds a stop gives the calls in flight; a signal ends listen streams"
            " at once."
        ),
        env="GRACEFUL_TIMEOUT",
        arg="--graceful-timeout",
    )
    # Moves the WHOLE server, so the default is "no prefix" rather than a name
    # for one tree. `/` means the same thing and is what an operator types when
    # they mean it.
    route_prefix: str = Field(
        "/",
        doc="Path the whole server is mounted under.",
        env="ROUTE_PREFIX",
        arg="--route-prefix",
    )
    public_base_url: str | None = Field(
        None,
        doc="Where browsers reach this server, for links.",
        env="PUBLIC_BASE_URL",
        arg="--public-base-url",
    )
    # Off: this server serves its own document under its mount, and kubed-mcp's
    # would take the same paths at the root.
    openapi: bool = Field(
        False,
        doc=(
            "Serve kubed-mcp's /openapi.* and config schema; the server serves its own."
        ),
        env="OPENAPI",
        arg="--openapi",
    )


@config("logging")
class LoggingSettings(kubed.mcp.LoggingSettings):
    """kubed-mcp's logging section, its format the standard library's root
    default, so a line reads `LEVEL:logger:message` unless one is set."""

    format: str = Field(
        logging.BASIC_FORMAT,
        doc="The %-style format of every log line.",
        env="LOG_FORMAT",
        arg="--log-format",
    )


@config()
class RootSettings(Section):
    """The root: the keys at the top of the config, beside kubed-mcp's
    `transport`."""

    link_ttl: int = Field(
        3600,
        ge=60,
        doc="Seconds a file link opens for, at least 60.",
        env="LINK_TTL",
        arg="--link-ttl",
    )


# Each key and its section, in the Settings tab's order.
SECTION_CLASSES: dict[str, type[BaseModel]] = {
    "server": ServerSettings,
    "auth": AuthSettings,
    "oidc": OidcSettings,
    "grid": GridSettings,
    "workspace": WorkspaceSettings,
    "store": kubed.mcp.StoreSettings,
    "redis": kubed.mcp.RedisSettings,
    "session": SessionSettings,
    "data": DataSettings,
    "recording": RecordingSettings,
    "capture": CaptureSettings,
    "live": LiveSettings,
    "secrets": SecretsSettings,
    "mcp": McpSettings,
    "security": SecuritySettings,
    "logging": LoggingSettings,
    "telemetry": kubed.mcp.TelemetrySettings,
    "delivery": kubed.mcp.DeliverySettings,
}

# The sections kubed-mcp composes itself, which this server does not restate.
BUILT_IN = frozenset({"store", "redis", "telemetry", "delivery"})

# What `QuickMCP(sections=)` registers: the root, then this server's own.
SECTIONS: tuple[type[BaseModel], ...] = (
    RootSettings,
    *(cls for key, cls in SECTION_CLASSES.items() if key not in BUILT_IN),
)

SECTION_ORDER = list(SECTION_CLASSES)
SECTION_DESCRIPTIONS = {
    "server": (
        "Where it listens and is mounted. The top-level settings show here too: "
        "the transport, link_ttl and the file it read."
    ),
    "auth": "The bearer token every request needs.",
    "oidc": (
        "Accept a JWT from an OIDC issuer beside the token, "
        "on /mcp and in the admin UI."
    ),
    "grid": "The Selenium Grid it drives.",
    "workspace": "How workspaces are kept.",
    "store": "Which engine keeps workspaces, and the prefix of every key.",
    "redis": "The Redis the store uses when store.engine is redis.",
    "session": "How a session opens a browser, and how long it is kept alive.",
    "data": "Where workspaces, their flows and files, and recordings live.",
    "recording": "Video of a browser's whole life, from the Grid's recorder.",
    "capture": "Console and network capture, for open_session(capture=true).",
    "live": "The admin UI's live view of a browser.",
    "secrets": "Where secrets are read from.",
    "mcp": "What MCP clients are offered beyond tools.",
    "security": "Who may frame the admin page.",
    "logging": "What it logs, and how.",
    "telemetry": "Profiles, traces and metrics, run by kubed-mcp; all off unless set.",
    "delivery": "What a request gets when it sends no delivery header.",
}


@dataclass(frozen=True)
class Leaf:
    """One setting: its path, its two names, and what the schema says of it."""

    path: str
    env: str
    flag: str
    description: str
    default: Any
    sensitive: bool

    @property
    def section(self) -> str:
        return self.path.split(".", 1)[0] if "." in self.path else "server"


@functools.cache
def _schema() -> dict:
    return config_schema(*SECTIONS)


def _leaf(path: str, prop: dict) -> Leaf:
    return Leaf(
        path=path,
        env=prop["env"],
        flag=prop["arg"],
        description=prop.get("description") or "",
        default=prop.get("default"),
        sensitive=prop.get("sensitive") is True,
    )


def _section_properties(schema: dict, key: str) -> dict:
    """The properties of the section under ``key``, through its ``$ref``."""
    prop = schema["properties"][key]
    ref = prop.get("$ref") or next(
        part["$ref"] for part in prop.get("allOf", ()) if "$ref" in part
    )
    return schema["$defs"][ref.rsplit("/", 1)[-1]]["properties"]


def leaves(sections: Mapping[str, type[BaseModel]] = SECTION_CLASSES) -> list[Leaf]:
    """Every setting that has an env name and a flag, in schema order.

    Read from kubed-mcp's schema of the sections, so the names, the docs, the
    defaults it writes and what is sensitive are kubed-mcp's own reading.
    `config_file` comes first: kubed-mcp reserves its names, so it has no field.
    ``sections`` is this server's, by key; another set builds its own schema.
    """
    if sections is SECTION_CLASSES:
        schema = _schema()
    else:
        schema = config_schema(
            RootSettings, *(c for k, c in sections.items() if k not in BUILT_IN)
        )
    found = [
        Leaf(
            "config_file",
            "CONFIG_FILE",
            "--config-file",
            "The YAML file read at start.",
            None,
            False,
        )
    ]
    for name, prop in schema["properties"].items():
        if name not in sections and "env" in prop:
            found.append(_leaf(name, prop))
    for key in sections:
        for name, prop in _section_properties(schema, key).items():
            if "env" in prop:
                found.append(_leaf(f"{key}.{name}", prop))
    return found


def value_of(settings: Config, path: str) -> Any:
    value: Any = settings
    for part in path.split("."):
        value = getattr(value, part)
    return value


class ConfigError(kubed.mcp.ConfigError):
    """A configuration this server refuses to start on.

    The message says what and where.
    """


def config_file(sources: Mapping[str, Source]) -> str | None:
    """The file the config was read from: the first value from a file names it.
    A file that set nothing reads as none."""
    return next(
        (source.name for source in sources.values() if source.kind == "file"), None
    )


def oidc_problem(settings: Config) -> str | None:
    """Why this server's OIDC cannot run, or None. Checked after every layer merges."""
    oidc = settings.oidc
    if bool(oidc.client_id) != bool(oidc.admin_roles):
        # An empty list would let nobody in or, read the other way, everybody.
        return "oidc.client_id and oidc.admin_roles are set together or not at all"
    if not oidc.issuer:
        if oidc.client_id:
            return (
                "oidc.client_id needs oidc.issuer, oidc.audience and "
                "oidc.jwks_uri: the admin UI signs in with the issuer /mcp trusts"
            )
        return None
    if not (settings.auth.token and settings.auth.token.get_secret_value()):
        # The token is the admin login and the signing key; without it the REST
        # and admin routes are open, and OIDC must not be a way to get there.
        return "oidc needs auth.token: the token stays the admin login"
    return None


def recording_problem(settings: Config) -> str | None:
    """Why recording cannot run, or None. Checked after every layer merges."""
    if settings.recording.enabled and not settings.data.dir:
        return (
            "recording.enabled needs data.dir: a recording is filed into its workspace"
        )
    if settings.recording.enabled:
        # Resolved as the server opens them: relative to the working directory.
        inbox = Path(recording_dir(settings)).resolve()
        workspaces = (Path(settings.data.dir) / WORKSPACES_DIR).resolve()
        if (
            inbox == workspaces
            or workspaces in inbox.parents
            or inbox in workspaces.parents
        ):
            return (
                f"recording.dir {inbox} must not overlap {workspaces}: inside it, "
                "unfinished videos show as a workspace's files; above it, the "
                "collector sweeps every workspace"
            )
    return None


def store_problem(settings: Config) -> str | None:
    """Why the workspace store cannot be built, or None. kubed-mcp takes any
    engine it has installed; workspaces are kept on two."""
    engine = settings.store.engine
    if engine not in ("memory", "redis"):
        return f"store.engine {engine!r}: workspaces are kept in memory or redis"
    return None


def openapi_problem(settings: Config) -> str | None:
    """Why kubed-mcp's OpenAPI routes cannot be served, or None. At the root
    they would take /openapi.yaml and /openapi.json from this server's own
    document, and kubed-mcp fails the start when another route holds one."""
    if not settings.server.openapi:
        return None
    # The rule routes.mount reads the prefix by.
    if str(settings.server.route_prefix or "").strip().strip("/"):
        return None
    return (
        "server.openapi is on with no server.route_prefix: kubed-mcp's /openapi.yaml "
        "and /openapi.json would take this server's own at the root; "
        "set ROUTE_PREFIX, or OPENAPI=false"
    )


# Variables no item reads any more, each with what replaces it.
RETIRED_ENV = {
    "REDIS_URL": (
        "set STORE_ENGINE=redis and the redis section (REDIS_HOST, REDIS_PORT, "
        "REDIS_DB, REDIS_USERNAME, REDIS_PASSWORD, REDIS_SSL)"
    ),
    "REDIS_PREFIX": (
        "set STORE_PREFIX, the server's part only: the workspace keys add :workspace:"
    ),
    "WORKSPACE_STORE": "set STORE_ENGINE (memory or redis)",
    "LIVE_AWAIT_CAP": (
        "nothing replaces it: a control read's ?wait= is cut to kubed-mcp's cap"
    ),
    "LIVE_PASSWORD_FILE": "set LIVE_PASSWORD=file://<path>",
}


def retired_problem(environ: Mapping[str, str]) -> str | None:
    """The refusal for a retired variable that is set, or None. A blank one is
    unset, and no value is read or quoted."""
    lines = [
        f"  the environment (env {name}): no item reads it any more; {replacement}"
        for name, replacement in RETIRED_ENV.items()
        if (environ.get(name) or "").strip()
    ]
    if not lines:
        return None
    return "the config did not load:\n" + "\n".join(lines)


def refusal(settings: Config, environ: Mapping[str, str]) -> str | None:
    """The first refusal the config earns, or None: the retired variables, then
    the oidc, recording, store and OpenAPI rules. The one place they run, by the
    build and by `check`."""
    return (
        retired_problem(environ)
        or oidc_problem(settings)
        or recording_problem(settings)
        or store_problem(settings)
        or openapi_problem(settings)
    )


def recording_dir(settings: Config) -> str | None:
    """The inbox: recording.dir, else data.dir/recordings, else None."""
    if settings.recording.dir:
        return settings.recording.dir
    if settings.data.dir:
        return str(Path(settings.data.dir) / INBOX_DIR)
    return None


PROXY_KEYS = {"httpProxy", "sslProxy", "socksProxy", "ftpProxy"}
# Selenium's `Proxy` sends SOCKS credentials in a key of their own.
PROXY_SECRETS = {"socksPassword"}


def _without_proxy_userinfo(value):
    """``value`` with ``user:pass@`` dropped from the W3C proxy keys, which are
    ``host:port`` with no scheme for `without_userinfo` to anchor on, and a
    non-empty proxy password written as ``***``."""
    if isinstance(value, dict):
        return {
            key: re.sub(r"^[^/@\s]*@", "", item)
            if key in PROXY_KEYS and isinstance(item, str)
            else "***"
            if key in PROXY_SECRETS and isinstance(item, str) and item
            else _without_proxy_userinfo(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_without_proxy_userinfo(item) for item in value]
    return value


def _url_without_userinfo(value) -> str:
    # Not `urls.public_url`: it also trims the path, and would show
    # `grid.console_url`'s default `/` as "".
    return without_userinfo(str(value))


def _capabilities_without_userinfo(value):
    # A proxy URL or a `--proxy-server=` argument can carry userinfo.
    return _without_proxy_userinfo(json.loads(without_userinfo(json.dumps(value))))


# What the Settings tab hides in part (CFG-59): each item's path, with the
# function that strips its value for the tab.
HIDDEN_IN_PART: dict[str, Callable[[Any], Any]] = {
    **dict.fromkeys(
        (
            "grid.url",
            "grid.console_url",
            "server.public_base_url",
            "oidc.issuer",
            "oidc.jwks_uri",
        ),
        _url_without_userinfo,
    ),
    "session.capabilities": _capabilities_without_userinfo,
}


def hidden(leaf: Leaf) -> bool:
    """Whether the Settings tab hides the item in whole or in part (CFG-59),
    which SEC-84 denies to a workspace's mapping."""
    return leaf.sensitive or leaf.path in HIDDEN_IN_PART


# A proxy key or password and its JSON string value, as compact JSON writes it.
_PROXY_ENTRY = re.compile(
    r'"(?P<key>' + "|".join(sorted(PROXY_KEYS | PROXY_SECRETS)) + r')":'
    r'"(?P<value>(?:[^"\\]|\\.)*)"'
)


def _proxy_entry_without_userinfo(match: re.Match) -> str:
    key = match["key"]
    value = json.loads(f'"{match["value"]}"')
    value = _without_proxy_userinfo({key: value})[key]
    return f"{json.dumps(key)}:{json.dumps(value, ensure_ascii=False)}"


def without_config_userinfo(text: str) -> str:
    """``text``, a line that writes settings as JSON, with the userinfo cut out
    as the Settings tab cuts it: a proxy key's ``user:pass@`` and a proxy
    password by `_without_proxy_userinfo`'s rule, then every URL's by
    `without_userinfo`. In that order: a URL's userinfo pattern runs across the
    JSON's quotes, so from a ``scheme://`` to an ``@`` in a password it would
    take the password's key with it and leave the rest of the password."""
    return without_userinfo(_PROXY_ENTRY.sub(_proxy_entry_without_userinfo, text))


# The tab's four labels for kubed-mcp's sources: code builds the server with
# arguments, and so does a hook.
SOURCE_LABELS = {
    "default": "default",
    "file": "config",
    "env": "env",
    "arg": "args",
    "code": "args",
    "hook": "args",
}


def describe(settings: Config, sources: Mapping[str, Source]) -> dict:
    """The Settings tab's payload. Never a sensitive value, and no secret entries.

    A row from the config file has the source `config`: the file's path is the
    `config_file` row's value.
    """
    rows: dict[str, list[dict]] = {name: [] for name in SECTION_ORDER}
    for leaf in leaves():
        if leaf.path == "config_file":
            value = config_file(sources)
            source = "config" if value else "default"
        else:
            value = value_of(settings, leaf.path)
            source = (
                SOURCE_LABELS[sources[leaf.path].kind]
                if leaf.path in sources
                else "default"
            )
        strip = HIDDEN_IN_PART.get(leaf.path)
        if strip is not None and value:
            value = strip(value)
        # `name` is what the row shows: the card's title is the section.
        row: dict[str, Any] = {
            "key": leaf.path,
            "name": leaf.path.rsplit(".", 1)[-1],
            "description": leaf.description,
            "value": None if leaf.sensitive else value,
            "source": source,
        }
        if leaf.sensitive:
            # A blank value is not a credential either.
            set_ = value is not None and bool(value.get_secret_value())
            row.update(sensitive=True, set=set_)
        rows[leaf.section].append(row)
    return {
        "sections": [
            {
                "name": name,
                "description": SECTION_DESCRIPTIONS[name],
                "settings": rows[name],
            }
            for name in SECTION_ORDER
        ],
    }
