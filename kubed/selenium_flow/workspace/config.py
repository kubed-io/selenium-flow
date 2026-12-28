"""A workspace's own config: the file ``workspace.yaml`` in the root of its folder.

Only the admin writes it. It is read while the server runs, through a cache
keyed by the file's revision that holds the parsed result, valid or not, so a
warm read stats the file and parses nothing, and an edit on disk is seen at the
next read. A file that does not parse or validate is held with its reason: the
server refuses every call that names the workspace until an admin fixes it.

Every key the file may hold is in the model, and any other is refused naming it,
so the file can never hold a secret's value.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import yaml
from cachetools import LRUCache
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
)

from ..config import (
    Leaf,
    bare_origins,
    hidden,
    key_names,
    no_file_or_env,
)
from ..faults import Conflict
from ..flows import places
from ..flows.library import load_typed, yaml_complaint
from ..flows.store import WorkspaceLayout, open_regular
from ..flows.tags import Filter
from ..names import CONFIG_FILE, GLOBAL_WORKSPACE, InvalidName, valid_name
from .sites import SitesRule

log = logging.getLogger(__name__)

__all__ = [
    "CONFIG_FILE",
    "Configs",
    "Denied",
    "Loaded",
    "SitesConfig",
    "WorkspaceConfig",
    "WorkspaceKey",
    "server_credentials",
]

OFF = "this server keeps no workspace folders: data.dir is unset"
REFUSED = (
    "this workspace's config is invalid: {reason}. An admin fixes it in the admin UI"
)
# Far beyond any real config; a bigger file is refused before it is read.
CAP = 2**20
# Workspaces whose parsed config is kept.
CACHED = 1024
# Where a pod holds its service-account token: a directory, all of it denied.
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
PROC = Path("/proc")
# With `telemetry.otel` on, the standard OpenTelemetry variables configure the
# server, `OTEL_EXPORTER_OTLP_HEADERS` a collector's login among them.
OTEL_PREFIX = "OTEL_"
# SEC-84's reasons.
CREDENTIAL = "it names one of the server's own credentials ({which})"
UNRESOLVABLE = "it names a path the server cannot resolve"
ONLY_ENV_AND_FILE = "a workspace reads only `env://` and `file://`"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class FlowsConfig(_Strict):
    global_: list[str] | None = Field(None, alias="global")

    @field_validator("global_")
    @classmethod
    def _rows(cls, rows: list[str] | None) -> list[str] | None:
        if rows is not None:
            Filter.parse(rows)
        return rows


# A URL's scheme, as kubed-mcp matches one (quick-mcp CON-2).
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_READ_SCHEMES = ("env", "file")


def _key_ref(name, spec):
    """The sentence refusing one key's spec (never its value), or None
    (SEC-76)."""
    try:
        no_file_or_env({name: spec})
    except ValueError as exc:
        return str(exc)
    if isinstance(spec, dict):
        if (
            "value" not in spec
            or not set(spec) <= {"value", "masked"}
            or not isinstance(spec.get("masked", True), bool)
        ):
            spec = None
        else:
            spec = spec["value"]
    if not isinstance(spec, str):
        return (
            f"key `{name}` is a reference, `env://<NAME>` or `file://<path>`, "
            "or `{value: <reference>, masked: <boolean>}`"
        )
    scheme = _SCHEME.match(spec)
    if scheme is None:
        return (
            f"key `{name}` takes `env://<NAME>` or `file://<path>`: "
            "a workspace never holds a secret's value"
        )
    if scheme.group()[:-3].lower() not in _READ_SCHEMES:
        return f"key `{name}`: a workspace reads only `env://` and `file://`"
    return None


class WorkspaceKey(_Strict):
    """A workspace's key: an `env://` or `file://` reference, held with its
    scheme lowercased, and whether the scrub hides it (SEC-76)."""

    value: str
    masked: StrictBool = True

    @field_validator("value")
    @classmethod
    def _lowercased(cls, value: str) -> str:
        scheme, sep, rest = value.partition("://")
        return scheme.lower() + sep + rest


class WorkspaceSecret(_Strict):
    description: str | None = None
    allowed_urls: list[str]
    keys: dict[str, WorkspaceKey]

    @field_validator("keys", mode="before")
    @classmethod
    def _refs(cls, keys):
        if isinstance(keys, dict):
            said = [s for s in (_key_ref(k, v) for k, v in keys.items()) if s]
            if said:
                raise ValueError("; ".join(said))
            return {
                k: {"value": v} if isinstance(v, str) else v for k, v in keys.items()
            }
        return keys

    @field_validator("keys")
    @classmethod
    def _names(cls, keys):
        if not keys:
            raise ValueError("names no key: add at least one under `keys`")
        return key_names(keys)

    @field_validator("allowed_urls")
    @classmethod
    def _origins(cls, urls):
        if not urls:
            raise ValueError(
                "names no site: list one origin per item, "
                "such as `https://app.example.com`"
            )
        return bare_origins(urls)


class WorkspaceSecrets(_Strict):
    entries: dict[str, WorkspaceSecret] | None = None

    @field_validator("entries")
    @classmethod
    def _names(cls, entries):
        if entries is None:
            return None
        return {valid_name(name, "secret name"): e for name, e in entries.items()}


# A list's own sentences (WS-99); an entry's are the flow parser's, by key.
_SITES_SHAPE = "{key} must be a list of sites, such as [example.com, *.example.com]"
_SITES_EMPTY = {
    "allow": "sites.allow is empty: leave it out to allow every site",
    "block": "sites.block is empty: leave it out to block none",
}


class SitesConfig(_Strict):
    """The sites a workspace may visit (WS-99), each list as written."""

    allow: list[str] | None = None
    block: list[str] | None = None

    @field_validator("allow", "block", mode="before")
    @classmethod
    def _sites(cls, entries, info):
        if entries is None:
            return None
        key = f"sites.{info.field_name}"
        said = places.list_problems(
            entries,
            _SITES_SHAPE.format(key=key),
            _SITES_EMPTY[info.field_name],
            lambda entry: places.site_problem(entry, key),
        )
        if said:
            raise ValueError("; ".join(said))
        return entries


class WorkspaceConfig(_Strict):
    flows: FlowsConfig | None = None
    secrets: WorkspaceSecrets | None = None
    sites: SitesConfig | None = None


# Every setting the file may hold, by path. Each defaults to unset (None).
SETTINGS = ("flows.global", "secrets.entries", "sites.allow", "sites.block")


class Loaded(NamedTuple):
    """What a read found: the config, or the reason the file is refused, and
    the file's revision. All None when there is no file."""

    config: WorkspaceConfig | None
    error: str | None
    revision: tuple[int, int, int] | None


NONE = Loaded(None, None, None)


def _problems(exc: ValidationError) -> str:
    """Each thing wrong with the file, by key, never quoting a value."""
    said = []
    for error in exc.errors(include_url=False):
        where = ".".join(str(part) for part in error["loc"])
        loc = error["loc"]
        if (
            error["type"] == "extra_forbidden"
            and len(loc) == 4
            and loc[:2] == ("secrets", "entries")
        ):
            said.append(
                f"`{where}` is not a field of a workspace secret: "
                "it takes description, allowed_urls and keys"
            )
        elif error["type"] == "extra_forbidden":
            said.append(
                f"`{where}` is not a setting {CONFIG_FILE} holds: "
                f"it holds {', '.join(SETTINGS)}"
            )
        elif error["type"] == "value_error" and loc[:1] == ("sites",):
            # A list's reasons already start with where they are (WS-99).
            said.append(error["msg"].removeprefix("Value error, "))
        else:
            said.append(f"`{where}`: {error['msg'].removeprefix('Value error, ')}")
    return "; ".join(said)


def parse(text: str) -> WorkspaceConfig:
    """The config ``text`` holds, or a ValueError saying why it is refused."""
    try:
        data = load_typed(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{CONFIG_FILE} is not YAML: {yaml_complaint(exc)}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(
            f"{CONFIG_FILE} must be a mapping of settings, such as `flows:`"
        )
    try:
        return WorkspaceConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(_problems(exc)) from None


def _value(config: WorkspaceConfig | None, path: str):
    """One setting's value as the file sets it, or None."""
    value = config.model_dump(by_alias=True) if config is not None else {}
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _secret_rows(config: WorkspaceConfig | None) -> dict | None:
    """The mappings a config holds, as names, paths and sites: never a value."""
    section = None if config is None else config.secrets
    if section is None or not section.entries:
        return None
    entries = {}
    for name, entry in section.entries.items():
        row = {}
        if entry.description is not None:
            row["description"] = entry.description
        row["allowed_urls"] = list(entry.allowed_urls)
        keys = {}
        for key, ref in entry.keys.items():
            scheme, _, rest = ref.value.partition("://")
            if scheme == "file":
                shown = {"from": "file", "path": rest}
            else:
                shown = {"from": "env", "name": rest}
            if not ref.masked:
                shown["masked"] = False
            keys[key] = shown
        row["keys"] = keys
        entries[name] = row
    return entries


class Denied(NamedTuple):
    """The server's own credentials a workspace's mapping may not name, each
    with what it is: env names, env name prefixes, and paths as configured (a
    directory denies all inside it). A path is resolved at each check, not at
    boot: a link it goes through, such as a Kubernetes Secret volume's
    ``..data``, may be pointed elsewhere after boot."""

    envs: tuple[tuple[str, str], ...] = ()
    paths: tuple[tuple[Path, str], ...] = ()
    # Env name prefixes, matched with their case, as an env name is.
    env_prefixes: tuple[tuple[str, str], ...] = ()
    # Where a relative path is taken from; None takes the process's at each check.
    cwd: Path | None = None

    def _env(self, name: str) -> str | None:
        """What the variable ``name`` is, if it is denied, or None."""
        which = dict(self.envs).get(name)
        if which is not None:
            return which
        return next((w for p, w in self.env_prefixes if name.startswith(p)), None)

    def _absolute(self, path: Path) -> Path:
        """``path`` taken against the working directory the load used."""
        return path if path.is_absolute() else (self.cwd or Path.cwd()) / path

    def rule(self, url: str) -> str | None:
        """Why a workspace may not read ``url`` (SEC-84), or None. The reason
        never holds the URL, a path or a value."""
        scheme, sep, rest = url.partition("://")
        scheme = scheme.lower()
        if not sep or scheme not in ("env", "file"):
            return ONLY_ENV_AND_FILE
        if scheme == "env":
            which = self._env(rest)
        else:
            given = self._absolute(Path(rest))
            try:
                real = _real(given)
            except (OSError, ValueError, RuntimeError):
                return UNRESOLVABLE
            if _opens_elsewhere(given, real):
                return UNRESOLVABLE
            paths = [(_resolved(self._absolute(p)), w) for p, w in self.paths]
            which = next((w for p, w in paths if real.is_relative_to(p)), None)
        return None if which is None else CREDENTIAL.format(which=which)

    def refusal(self, config: WorkspaceConfig | None) -> str | None:
        """The sentence refusing a config that maps one of them, with one
        clause per key the rule refuses, or None. It names keys, never a value
        or a path."""
        section = None if config is None else config.secrets
        if section is None or not section.entries:
            return None
        said = []
        for name, entry in sorted(section.entries.items()):
            for key, ref in sorted(entry.keys.items()):
                reason = self.rule(ref.value)
                if reason is not None:
                    said.append(
                        f"`secrets.entries.{name}.keys.{key}`: {reason}, "
                        "so a workspace cannot map it"
                    )
        return "; ".join(said) or None


DENIES_NOTHING = Denied()

# A link loop raises here, as on every Python: `Path.resolve()` stopped
# raising on one in 3.13. A missing file does not raise, since it may appear
# later. A patch release without `ALLOW_MISSING` (before mid-2025) falls back
# to `resolve()`; there a loop it lets through cannot be opened either.
_ALLOW_MISSING = getattr(os.path, "ALLOW_MISSING", None)


def _real(path: Path) -> Path:
    """``path`` with `..` and every link resolved, or an `OSError`,
    `RuntimeError` or `ValueError` when it cannot be."""
    if _ALLOW_MISSING is None:
        return path.resolve()
    return Path(os.path.realpath(path, strict=_ALLOW_MISSING))


def _opens_elsewhere(given: Path, real: Path) -> bool:
    """Whether ``given`` opens a file other than ``real``, the path it resolves
    to: `/proc/self/fd/N` or `/dev/fd/N` of a deleted or memfd file resolves to
    `<path> (deleted)`, yet opens the live file."""
    try:
        opened = given.stat()
    except (OSError, ValueError):
        return False  # nothing there yet; a read finds nothing either
    try:
        resolved = real.stat()
    except (OSError, ValueError):
        return True
    return (opened.st_dev, opened.st_ino) != (resolved.st_dev, resolved.st_ino)


def _resolved(path: Path) -> Path:
    """``path`` resolved, or as it is when it cannot be: a denied path is never
    dropped."""
    try:
        return _real(path)
    except (OSError, RuntimeError, ValueError):
        return path


def server_credentials(
    references: Mapping[str, str],
    settings: Iterable[Leaf],
    cwd: Path | None = None,
    config_file: str | None = None,
) -> Denied:
    """What a workspace may not map (SEC-84): the env name of each of
    ``settings`` the Settings tab hides (`config.hidden`), every `OTEL_`
    variable, ``config_file``, the file the config was read from, and, from
    the loaded config's record of its references, the variable or the file
    each one names outside `secrets.entries`, whose secrets a workspace may
    map. A relative path is resolved at each check against ``cwd``, the
    working directory the load read it from."""
    envs = [
        (leaf.env, f"the server's {leaf.path}") for leaf in settings if hidden(leaf)
    ]
    paths = [
        (SERVICE_ACCOUNT, "the service-account token"),
        # A process's environment holds the envs denied here: a file under /proc
        # (`/proc/self/environ`) would name them as surely as `env:` does.
        (PROC, "the server's environment"),
    ]
    if config_file:
        # It may hold any setting in place, such as `auth.token: abc`.
        paths.append((Path(config_file), "the server's config file"))
    for path, reference in sorted(references.items()):
        if path.startswith("secrets.entries."):
            continue
        which = f"what {path} references"
        if reference.startswith("env://"):
            envs.append((reference.removeprefix("env://"), which))
        elif reference.startswith("file://"):
            paths.append((Path(reference.removeprefix("file://")), which))
    return Denied(
        tuple(envs),
        tuple(paths),
        ((OTEL_PREFIX, "the server's telemetry"),),
        cwd,
    )


class Configs:
    """Every workspace's config, read just in time from its folder.

    ``layout`` is the flow store's (`WorkspaceLayout`), the one place a path is
    built, or None with no ``data.dir``: then there is no config anywhere.
    ``admin`` is where the admin UI is reached, for the link to a workspace's
    Config tab, or "" when the server does not know its public URL.
    ``denied`` is what no mapping may name: a file that names it is refused on
    save and on load. Set at construction so no read is cached unchecked.
    """

    def __init__(
        self,
        layout: WorkspaceLayout | None,
        admin: str = "",
        *,
        denied: Denied = DENIES_NOTHING,
    ):
        self._layout = layout
        self._admin = admin
        self._denied = denied
        self._cache: LRUCache = LRUCache(maxsize=CACHED)
        self._lock = threading.Lock()
        # Asked of a config after it validates and before it is written; it
        # raises ValueError to refuse the save. Set by the server.
        self.guard: Callable[[str, WorkspaceConfig], None] = lambda _name, _config: None

    @property
    def enabled(self) -> bool:
        return self._layout is not None

    @property
    def denied(self) -> Denied:
        """What no mapping may name, whose rule also runs at every read of a
        mapped key (SEC-84)."""
        return self._denied

    def _path(self, name: str) -> Path:
        if self._layout is None:
            raise Conflict(OFF)
        return self._layout.config_path(name)

    def url(self, name: str) -> str | None:
        """The admin UI's view of this workspace's config, or None."""
        if not self._admin or self._layout is None:
            return None
        return f"{self._admin}/#/workspaces/{quote(name, safe='')}/config"

    # -- reads -----------------------------------------------------------------

    def load(self, name: str) -> Loaded:
        """This workspace's config as the file is now. One stat when warm."""
        if self._layout is None:
            return NONE
        path = self._path(name)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return NONE
        revision = (info.st_ino, info.st_size, info.st_mtime_ns)
        with self._lock:
            cached = self._cache.get(name)
        if cached is not None and cached.revision == revision:
            return cached
        loaded = self._read(path, revision)
        if loaded.error is not None:
            log.warning("workspace %s: its config is refused: %s", name, loaded.error)
        with self._lock:
            self._cache[name] = loaded
        return loaded

    def _read(self, path: Path, revision: tuple[int, int, int]) -> Loaded:
        """The file parsed, or why it is refused, as of ``revision``."""
        try:
            text = self._text(path)
        except OSError as exc:
            said = f"{CONFIG_FILE} could not be read: {_why(exc)}"
            return Loaded(None, said, revision)
        except ValueError as exc:
            return Loaded(None, str(exc), revision)
        try:
            config = parse(text)
        except ValueError as exc:
            return Loaded(None, str(exc), revision)
        said = self._denied.refusal(config)
        if said is not None:
            return Loaded(None, said, revision)
        return Loaded(config, None, revision)

    @staticmethod
    def _text(path: Path) -> str:
        """The file's text, never through a link, and never one over the cap."""
        fd = open_regular(path)
        with os.fdopen(fd, "rb") as file:
            if os.fstat(file.fileno()).st_size > CAP:
                raise ValueError(f"{CONFIG_FILE} is larger than {CAP // 2**20} MiB")
            data = file.read(CAP + 1)
        if len(data) > CAP:
            raise ValueError(f"{CONFIG_FILE} is larger than {CAP // 2**20} MiB")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{CONFIG_FILE} is not UTF-8 text") from None

    def read_text(self, name: str) -> str | None:
        """The file as written, or None when there is none or it cannot be read."""
        if self._layout is None:
            return None
        try:
            return self._text(self._path(name))
        except (OSError, ValueError):
            return None

    def rows(self, loaded: Loaded) -> dict:
        """Every setting, ``{path: {value, source}}``: ``workspace`` when the
        file sets it, ``default`` otherwise."""
        rows = {}
        for path in SETTINGS:
            if path == "secrets.entries":
                value = _secret_rows(loaded.config)
            else:
                value = _value(loaded.config, path)
            rows[path] = {
                "value": value,
                "source": "default" if value is None else "workspace",
            }
        return rows

    def global_filter(self, name: str) -> Filter | None:
        """Which `global` flows this workspace is offered: None for every one.
        A refused file offers none; its calls are refused before they ask."""
        loaded = self.load(name)
        if loaded.error is not None:
            return Filter(())
        rows = _value(loaded.config, "flows.global")
        return None if rows is None else Filter.parse(rows)

    def sites(self, name: str) -> SitesRule:
        """The sites this workspace may visit, as the file is now (WS-100).
        A refused file allows none; its calls are refused before they ask."""
        loaded = self.load(name)
        url = self.url(name)
        if loaded.error is not None:
            return SitesRule((), None, url)
        lists = loaded.config.sites if loaded.config is not None else None
        if lists is None or (lists.allow is None and lists.block is None):
            return SitesRule.EVERYWHERE

        def parsed(entries):
            if entries is None:
                return None
            return tuple(places.parse_site(entry) for entry in entries)

        return SitesRule(parsed(lists.allow), parsed(lists.block), url)

    def refusal(self, name: str) -> Conflict | None:
        """Why every call naming this workspace is refused, or None."""
        loaded = self.load(name)
        if loaded.error is None:
            return None
        text = REFUSED.format(reason=loaded.error)
        url = self.url(name)
        return Conflict(f"{text}: {url}" if url else text)

    def check(self, name: str) -> None:
        """Raise the refusal of a workspace whose config is invalid."""
        refusal = self.refusal(name)
        if refusal is not None:
            raise refusal

    def kept(self, name: str) -> bool:
        """Whether this workspace's folder holds a config, valid or not."""
        if self._layout is None:
            return False
        try:
            os.lstat(self._path(name))
        except (OSError, InvalidName):
            return False
        return True

    def kept_names(self) -> list[str]:
        """Every workspace whose folder holds a config, valid or not, but
        ``global``."""
        if self._layout is None:
            return []
        return sorted(
            name
            for name in self._layout.workspaces()
            if name != GLOBAL_WORKSPACE and self.kept(name)
        )

    def revision(self, name: str) -> str:
        """A token that changes whenever this workspace's file does, written or
        removed; "" when there is none. One stat, nothing parsed."""
        if self._layout is None:
            return ""
        try:
            info = os.lstat(self._path(name))
        except (OSError, InvalidName):
            return ""
        return f"{info.st_ino}-{info.st_size}-{info.st_mtime_ns}"

    # -- writes ----------------------------------------------------------------

    @staticmethod
    def validate(text: str) -> WorkspaceConfig:
        """``text`` as a config, or a ValueError naming why it is refused."""
        if len(text.encode()) > CAP:
            raise ValueError(f"{CONFIG_FILE} is larger than {CAP // 2**20} MiB")
        return parse(text)

    def save(self, name: str, text: str) -> None:
        """Validate ``text`` and write it whole, renamed over the old file."""
        path = self._path(name)
        config = self.validate(text)
        said = self._denied.refusal(config)
        if said is not None:
            raise ValueError(said)
        self.guard(name, config)
        self._layout.write_config(name, text)
        log.info("workspace %s: its config was saved (%s)", name, path.name)

    def remove(self, name: str) -> bool:
        """Remove the file. False when there was none."""
        self._path(name)  # refuses with no data directory
        if not self._layout.remove_config(name):
            return False
        log.info("workspace %s: its config was removed", name)
        return True


def _why(exc: OSError) -> str:
    """An OSError in words that name no path."""
    kind = type(exc).__name__
    return f"{exc.strerror} ({kind})" if exc.strerror else kind
