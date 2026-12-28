"""The secrets an agent may bind, and the one thing it may never do with them.

A secret is a directory of files: the directory is the secret's name, each file
is a key, and the file's content is the value. That is how Kubernetes projects a
Secret into a pod, and what somebody makes by hand on a laptop.

```
<a directory on SECRETS_DIRS>/
  nextcloud-admin/
    username
    password
    _description        # optional, and not a key
    _allowed_urls       # optional, one origin per line, and not a key
```

``SECRETS_DIRS`` is PATH-like (``/run/secrets:/etc/selenium-flow/secrets``),
and the first match wins.

``secrets.entries`` in the config file is an overlay. It can add a description
or a leash over a directory's secret, swap in one key read from an env var or a
file, or define a whole secret with no directory behind it. A key it names wins
over the same key from a directory, and an ``allowed_urls`` it names replaces
the directory's leash entirely, a broken one included.

No caller sees a value. This module hands out names, keys, descriptions and
allowed URLs; a value is never returned, never cached by this module and never
logged. `value()` is for the binding path and has no surface of its own.

Besides the bind, a value is read on three paths, all through `forms_for` and
`leashed` and all feeding the scrubber: activation (a browser arrives on an
origin a secret is allowed on), rotation (`revision` moved, so the current
origin's set is rebuilt) and the unknown-origin fail-closed read (`leashed`,
every usable secret). What they read is held, as forms, in process memory for
that workspace's browser only: never written, logged, put in a record or
returned.

The limit: the value never passes through the model on its way in. Once it has
been typed into a page, `execute_script` can read it back off that page.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Literal, NamedTuple, Protocol
from urllib.parse import urlsplit

from cachetools import LRUCache
from kubed.mcp import ConfigError, Connections
from kubed.mcp.entrypoints import Group
from pydantic import BaseModel, SecretStr

from .config import (
    KeySettings,
    KeyValue,
    SecretEntry,
    SecretsSettings,
)
from .names import CONFIG_FILE, DISTRIBUTION, InvalidName, valid_name
from .redaction import Forms
from .urls import host_of, scope_origin, scope_origin_of
from .workspace import locks, sessions
from .workspace.config import WorkspaceKey

log = logging.getLogger(__name__)

# Metadata, not keys. A Kubernetes Secret key must match [-._a-zA-Z0-9]+ and
# may not begin with an underscore, so nothing from a real k8s mount collides
# with one of these.
RESERVED_PREFIX = "_"
DESCRIPTION = "_description"
ALLOWED_URLS = "_allowed_urls"

# Long enough that a listing is not a directory walk per call, short enough that
# a secret an operator adds shows up without a restart. Only the listing is
# cached. A value is read every time it is used, so a rotated credential is
# never served from memory.
CACHE_SECONDS = 30

# The workspace parts the catalogue keeps, one per workspace source and
# workspace. Past this, the least recently viewed is built again when next asked.
PARTS = 1024


def origin(url: str) -> str:
    """Scheme, host and port: what an allowed-URL check compares.

    Origins, never substrings: ``https://nextcloud.example.com.evil.com``
    contains ``nextcloud.example.com``. The rule is `urls.scope_origin`, which
    the scrub keys the secrets in scope on too; a URL that will not parse has no
    origin, and is allowed nowhere.
    """
    return scope_origin(url)


def _shown(line: str) -> str:
    """A rejected `_allowed_urls` line, safe to publish in `/secrets`.

    Rebuilt from its origin, with whatever was dropped named and never quoted:
    a line is often refused for carrying a credential in its userinfo or query.
    """
    try:
        parts = urlsplit((line or "").strip())
        origin = scope_origin_of(parts)
    except ValueError:
        return "<a line that is not a URL>"
    if not parts.scheme or not origin:
        return "<a line that is not a URL>"
    dropped = []
    if parts.username or parts.password:
        dropped.append("credentials")
    if parts.path.strip("/") or parts.query or parts.fragment:
        dropped.append("a path")
    return origin + (f" (+ {' and '.join(dropped)})" if dropped else "")


def declared_origin(line: str) -> str | None:
    """One line of ``_allowed_urls`` as an origin, or None if it is not one.

    A path is refused: trimmed to its origin, ``https://host/admin`` would allow
    the whole of ``https://host/``.
    """
    text = (line or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return None
    # No `params` here: that is urlparse's ParseResult, not urlsplit's
    # SplitResult. A `;` segment lands in `path` for this one.
    if parts.path.strip("/") or parts.query or parts.fragment:
        return None
    if parts.username or parts.password:
        # Always a mistake, and the same site would read as two origins.
        return None
    return scope_origin_of(parts)


def masked(entry: dict, key: str) -> bool:
    """Whether the scrub masks this key's value: unless set `masked: false`."""
    return (entry.get("key_sources") or {}).get(key, {}).get("masked") is not False


def _usable(entry: dict) -> bool:
    """Whether a listing entry has a leash that can be used."""
    return bool(entry.get("restricted")) and not entry.get("refused")


GROUP = "secrets.selenium_flow.kubed.io"
ROLES: tuple[str, ...] = ("source", "overlay")
SCOPES: tuple[str, ...] = ("global", "workspace")
# The kinds this package registers itself: one missing is a stale install.
BUILT_IN: tuple[str, ...] = (
    "filesystem",
    "config",
    "workspace",
    "temp",
    "temp-workspace",
)


class SecretKind:
    """One place secrets come from, registered in the `GROUP` entry-point group.

    A source's secrets are whole and the first match wins; an overlay applies
    over every source's secrets. A global kind's secrets are in every
    workspace's view; a workspace kind's, in one workspace's alone, and a
    workspace kind is always a source. `build` reads the kind's part of
    `SecretsSettings` and returns what it makes, which may be nothing; a
    workspace kind's also takes ``configs``. `config` is for a kind's own
    settings model, later.

    `wants` names what else `build` takes from the server, as keywords:
    ``temp``, the temp secrets' store, and ``references``, the loaded config's
    record of its references. A source that sets `shadowed_listed`
    has a name an earlier source or an overlay holds listed refused
    (`SHADOWED`), never dropped silently.
    """

    kind: ClassVar[str]
    role: ClassVar[Literal["source", "overlay"]]
    scope: ClassVar[Literal["global", "workspace"]] = "global"
    order: ClassVar[int] = 100
    config: ClassVar[type[BaseModel] | None] = None
    wants: ClassVar[tuple[str, ...]] = ()
    shadowed_listed: ClassVar[bool] = False

    @classmethod
    def build(cls, settings: SecretsSettings, *, config_file: str | None) -> list[Any]:
        raise NotImplementedError


SECRET_KINDS = Group(
    GROUP, base=SecretKind, name_attr="kind", required=True, distribution=DISTRIBUTION
)


class SecretSource(Protocol):
    """Somewhere secrets come from."""

    kind: str

    def names(self) -> list[str]: ...

    def entry(self, name: str) -> dict | None: ...

    def value(self, name: str, key: str) -> str | None: ...


class FilesystemSource(SecretKind):
    """One directory of secrets, in the shape Kubernetes mounts them."""

    kind = "filesystem"
    role = "source"

    @classmethod
    def build(cls, settings: SecretsSettings, *, config_file: str | None) -> list[Any]:
        return [cls(path) for path in settings.dirs]

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _dir(self, name: str) -> Path:
        """One secret's directory, refusing anything that leaves the root.

        The resolved path must be the path asked for, so nothing below the root
        may traverse a link. The root is resolved first and so may be one:
        SECRETS_DIRS points at mounts.
        """
        root = self.root.resolve()
        expected = root / valid_name(name, "secret name")
        path = expected.resolve()
        if path != expected:
            raise InvalidName(f"{name!r} does not resolve to itself inside {self.root}")
        return path

    def names(self) -> list[str]:
        try:
            if not self.root.is_dir():
                return []
            entries = list(self.root.iterdir())
        except OSError as exc:
            # Unreadable means absent; raising here would fail the whole catalogue.
            log.warning("could not list %s: %s", self.root, exc)
            return []
        found = []
        for path in entries:
            # A k8s projected volume is full of these: `..data` is a symlink to
            # a timestamped directory, and every key is a symlink through it.
            # The secrets themselves never start with a dot.
            if path.name.startswith("."):
                continue
            if not path.is_dir():
                continue
            try:
                self._dir(path.name)
            except InvalidName:
                log.warning("ignoring %s: not a usable secret name", path.name)
                continue
            found.append(path.name)
        return sorted(found)

    def _files(self, name: str) -> dict[str, Path]:
        """Every readable file in one secret, keyed by filename, one level deep
        as a Kubernetes mount is."""
        try:
            directory = self._dir(name)
        except InvalidName:
            return {}
        try:
            if not directory.is_dir():
                return {}
            return {
                path.name: path
                for path in sorted(directory.iterdir())
                if path.is_file() and not path.name.startswith(".")
            }
        except OSError as exc:
            log.warning("could not read %s: %s", directory, exc)
            return {}

    def _read(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            # Never `exc` itself: a `UnicodeDecodeError`'s message quotes the
            # offending byte, which is a byte of the secret's value.
            log.warning("could not read %s: %s", path.name, type(exc).__name__)
            return None

    def entry(self, name: str) -> dict | None:
        """What may be published about one secret. Never a value."""
        files = self._files(name)
        if not files:
            return None
        keys = sorted(k for k in files if not k.startswith(RESERVED_PREFIX))
        described = self._read(files[DESCRIPTION]) if DESCRIPTION in files else ""

        # Declared is kept apart from what it resolved to: a file that parses to
        # nothing must not read as no restriction.
        declared = ALLOWED_URLS in files
        raw = self._read(files[ALLOWED_URLS]) if declared else ""
        allowed, rejected = [], []
        for line in (raw or "").splitlines():
            if not line.strip():
                continue
            parsed = declared_origin(line)
            if parsed:
                allowed.append(parsed)
            else:
                # Never the line: it may be rejected for carrying credentials.
                rejected.append(_shown(line.strip()))

        entry = {
            "name": name,
            "keys": keys,
            "description": described or "",
            "allowed_urls": allowed,
            "restricted": declared,
            "origins": [{"source": self.kind, "location": str(self.root)}],
            "key_sources": {k: {"from": "filesystem"} for k in keys},
        }
        if rejected:
            # The listing is where an operator finds out the leash does not work.
            entry["allowed_urls_rejected"] = rejected
        return entry

    def stamp(self, name: str) -> tuple:
        """What identifies each key file as it is now, for noticing a rotation.

        `(key, inode, mtime_ns, size)` per key, from `os.stat`, which follows
        the `..data` symlink a Kubernetes mount swaps: a rotated key is a new
        inode. A file that cannot be statted is left out. Never a value.
        """
        stamps = []
        for key, path in sorted(self._files(name).items()):
            if key.startswith(RESERVED_PREFIX):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            stamps.append((key, st.st_ino, st.st_mtime_ns, st.st_size))
        return tuple(stamps)

    def value(self, name: str, key: str) -> str | None:
        """One value, read now. Reserved names are refused, so a bind cannot
        read `_allowed_urls`."""
        if key.startswith(RESERVED_PREFIX):
            return None
        path = self._files(name).get(key)
        return None if path is None else self._read(path)


class SecretOverlay(Protocol):
    """Something that edits the collected secrets after the sources.

    `apply` edits `entries` and `owners` in place and returns the names whose
    leash it declared, so a refusal names the overlay as the place to fix it.
    """

    def apply(self, entries: dict[str, dict], owners: dict[str, dict]) -> set[str]: ...


class WorkspaceSource(Protocol):
    """Somewhere one workspace's own secrets come from: a workspace kind's
    instance. Its secrets are whole, are seen only in that workspace's view, and
    never merge over a global one.

    `token(workspace)` is cheap and moves whenever that workspace's secrets may
    have changed, so a save is seen at the next view.
    """

    kind: str

    def names(self, workspace: str) -> list[str]: ...

    def entry(self, workspace: str, name: str) -> dict | None: ...

    def value(self, workspace: str, name: str, key: str) -> str | None: ...

    def stamp(self, workspace: str, name: str) -> tuple: ...

    def token(self, workspace: str) -> Hashable: ...


class WorkspaceOwner:
    """A workspace source's keys in one workspace, owned the way a source owns
    a key, so the catalogue reads it and stamps it like any other owner."""

    def __init__(self, source: WorkspaceSource, workspace: str):
        self.source = source
        self.workspace = workspace

    def value(self, name: str, key: str) -> str | None:
        return self.source.value(self.workspace, name, key)

    def stamp(self, name: str) -> tuple:
        return self.source.stamp(self.workspace, name)

    def used(self, name: str, key: str) -> None:
        """A bind used this key: passed to the source, if it marks a use."""
        used = getattr(self.source, "used", None)
        if used is not None:
            used(self.workspace, name, key)


ENV, FILE = "env://", "file://"


class HeldKey(NamedTuple):
    """A config key as the loaded config holds it (SEC-7): its secret string,
    which reads its reference on each `get_secret_value()`, that reference as
    written, or None for text in place, and whether the scrub hides it."""

    secret: SecretStr
    reference: str | None
    masked: bool


def _reference(ref) -> str | None:
    """The reference a key is read through, as written, or None for text in
    place and a settings-only key."""
    if isinstance(ref, HeldKey):
        return ref.reference
    if isinstance(ref, WorkspaceKey):
        return ref.value
    return None


def _not_found(reference: str) -> str:
    """Why ``reference`` gave no text, naming it and never a value (SEC-15)."""
    if reference.startswith(ENV):
        return f"env {reference.removeprefix(ENV)} is not set"
    path = reference.removeprefix(FILE)
    if not Path(path).is_file():
        return f"file {path} is missing"
    return f"file {path} is blank or cannot be read"


class ReadRefused(Exception):
    """A workspace's key whose read SEC-84's rule refused, with the rule's
    reason, which holds no path and no value."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ConfigKey:
    """One key defined by `secrets.entries`, owned the way a source owns a key,
    so the catalogue reads it and stamps it without knowing its type."""

    def __init__(self, overlay: ConfigEntries, ref: HeldKey | WorkspaceKey):
        self.overlay = overlay
        self.ref = ref

    def value(self, name: str, key: str) -> str | None:
        return self.overlay.value(self.ref, name, key)

    def stamp(self, name: str) -> tuple:
        return self.overlay.stamp(self.ref)


class ConfigEntries(SecretKind):
    """`secrets.entries` from the config file: policy over collected secrets,
    and whole new ones.

    A key's value is read at the moment it is bound, like a directory's. In the
    server's config, kubed-mcp reads a key's reference on each read of its
    secret string, and ``references``, the loaded config's record of them,
    says where each key is read from (SEC-13). A workspace's mapping (SEC-76)
    has no record: its key is read through ``read(name, key, reference)``,
    which gives the text or raises `ReadRefused` or kubed-mcp's
    `ConfigError`.

    It is an overlay: the catalogue applies it after its sources. Each key it
    defines is owned by a `ConfigKey`, an owner with `value(name, key)` and
    `stamp(name)` like any source.
    """

    kind = "config"
    role = "overlay"
    wants = ("references",)

    @classmethod
    def build(
        cls,
        settings: SecretsSettings,
        *,
        config_file: str | None,
        references: Mapping[str, str],
    ) -> list[Any]:
        if not settings.entries:
            return []
        return [cls(settings.entries, config_file, references=references)]

    def __init__(
        self,
        entries: dict[str, SecretEntry],
        location: str | None,
        *,
        source: str = "config",
        references: Mapping[str, str] | None = None,
        read: Callable[[str, str, str], str] | None = None,
    ):
        self.entries = dict(entries)
        self.location = location or "config"
        self.source = source  # what each entry's origin names it
        self._references = references or {}
        self._read_key = read

    def held(self, name: str, key: str, ref):
        """A key of the server's config as a `HeldKey`, its reference looked up
        by its exact path, since a secret's name may hold a `.`; any other key
        as it is."""
        path = f"secrets.entries.{name}.keys.{key}"
        if isinstance(ref, SecretStr):
            return HeldKey(ref, self._references.get(path), True)
        if isinstance(ref, KeyValue):
            reference = self._references.get(f"{path}.value")
            return HeldKey(ref.value, reference, ref.masked)
        return ref

    @staticmethod
    def describe(ref) -> dict:
        reference = _reference(ref) or ""
        if reference.startswith(ENV):
            return {"from": "env", "name": reference.removeprefix(ENV)}
        if reference.startswith(FILE):
            return {"from": "file", "path": reference.removeprefix(FILE)}
        return {"from": "value"}

    def unresolved(self, ref, name: str, key: str) -> str | None:
        if isinstance(ref, HeldKey):
            if ref.reference is None or self._read(ref) is not None:
                return None
            return _not_found(ref.reference)
        reference = _reference(ref)
        if reference is None:
            return None
        try:
            self._mapped_text(name, key, reference)
        except ReadRefused as refused:
            return refused.reason
        except ConfigError:
            return _not_found(reference)
        return None

    @staticmethod
    def stamp(ref) -> tuple:
        """A file reference's identity, shaped like `FilesystemSource.stamp` (a
        tuple of tuples, so the two sort together), else `()`.

        An env reference and text in place are fixed for the process's life,
        so they never rotate.
        """
        reference = _reference(ref) or ""
        if not reference.startswith(FILE):
            return ()
        path = reference.removeprefix(FILE)
        try:
            st = Path(path).stat()
        except OSError:
            return ()
        return ((path, st.st_ino, st.st_mtime_ns, st.st_size),)

    @staticmethod
    def _read(ref: HeldKey) -> str | None:
        """The key's text, or None when its reference finds nothing or blank
        text, which kubed-mcp says with a `ConfigError`."""
        try:
            text = ref.secret.get_secret_value()
        except ConfigError:
            return None
        return text if ref.reference is None or text.strip() else None

    def _mapped_text(self, name: str, key: str, reference: str) -> str:
        """A workspace key's text, through ``read``."""
        if self._read_key is None:
            raise TypeError(f"{self.location}: a mapped key needs a reader")
        return self._read_key(name, key, reference)

    def value(self, ref, name: str, key: str) -> str | None:
        if isinstance(ref, HeldKey):
            text = self._read(ref)
            if text is None:
                log.warning("could not read %s", ref.reference)
            return text
        reference = _reference(ref)
        try:
            return self._mapped_text(name, key, reference)
        except ReadRefused:
            return None  # logged once by the reader (ERR-30)
        except ConfigError:
            log.warning("could not read %s", reference)
            return None

    def apply(self, entries: dict[str, dict], owners: dict[str, dict]) -> set[str]:
        """Merge `secrets.entries` into the collected secrets, in place.

        Returns the names whose leash this overlay declared.
        """
        from_config: set[str] = set()
        for name, conf in self.entries.items():
            base = entries.get(name)
            entry = (
                dict(base)
                if base
                else {
                    "name": name,
                    "keys": [],
                    "description": "",
                    "allowed_urls": [],
                    "restricted": False,
                    "origins": [],
                    "key_sources": {},
                }
            )
            entry["origins"] = [
                *entry["origins"],
                {"source": self.source, "location": self.location},
            ]
            if conf.description is not None:
                entry["description"] = conf.description
            if conf.allowed_urls is not None:
                # Replaces the directory's leash entirely, a broken one included:
                # the config was validated at boot, so this one parses.
                entry["allowed_urls"] = list(conf.allowed_urls)
                entry["restricted"] = True
                entry.pop("allowed_urls_rejected", None)
                from_config.add(name)
            key_owners = dict(owners.get(name, {}))
            key_sources = dict(entry["key_sources"])
            unresolved = []
            inline = []
            for key, ref in sorted(conf.keys.items()):
                ref = self.held(name, key, ref)
                if isinstance(ref, HeldKey) and ref.reference is None:
                    inline.append(key)
                if not isinstance(ref, KeySettings):
                    key_owners[key] = ConfigKey(self, ref)
                    key_sources[key] = self.describe(ref)
                elif key not in key_owners:
                    unresolved.append({"key": key, "reason": NO_SUCH_KEY})
                    continue
                if not ref.masked:
                    key_sources[key] = {**key_sources[key], "masked": False}
                reason = self.unresolved(ref, name, key)
                if reason:
                    unresolved.append({"key": key, "reason": reason})
            entry["keys"] = sorted(key_owners)
            entry["key_sources"] = key_sources
            if unresolved:
                entry["keys_unresolved"] = unresolved
            if inline:
                entry["inline_keys"] = inline
            entries[name] = entry
            owners[name] = key_owners
        return from_config


class WorkspaceMappings(SecretKind):
    """`secrets.entries` in a workspace's `workspace.yaml`: whole secrets of
    that workspace alone, merged over nothing.

    Each is built as `ConfigEntries` builds a secret no directory has, its
    origin naming the workspace's file, and each key is read at the moment it
    is used. It may read any file or variable the server's process can, except
    the server's own credentials that `Configs` refuses (SEC-84). A refused
    file, or a name that cannot be a folder, maps nothing.
    """

    kind = "workspace"
    role = "source"
    scope = "workspace"
    wants = ("connections",)

    @classmethod
    def build(
        cls,
        settings: SecretsSettings,
        *,
        config_file: str | None,
        configs=None,
        connections: Connections | None = None,
    ) -> list[Any]:
        if configs is None or not configs.enabled or connections is None:
            return []
        return [cls(configs, connections)]

    def __init__(self, configs, connections: Connections):
        self.configs = configs
        self.connections = connections
        # (workspace, secret, key, reason) already logged (ERR-30).
        self._warned: set[tuple[str, str, str, str]] = set()
        self._warned_lock = threading.Lock()

    def _reader(self, workspace: str) -> Callable[[str, str, str], str]:
        """How ``workspace``'s keys are read: through kubed-mcp, with SEC-84's
        rule at every read. A refusal raises `ReadRefused` with the rule's own
        reason, kept here, since kubed-mcp's error begins with the URL."""
        rule = self.configs.denied.rule

        def read(name: str, key: str, reference: str) -> str:
            refused: list[str] = []

            def checked(url: str) -> str | None:
                reason = rule(url)
                if reason is not None:
                    refused.append(reason)
                return reason

            try:
                return self.connections.read(reference, rule=checked)
            except ConfigError:
                if not refused:
                    raise
                self._warn_once(workspace, name, key, refused[0])
                raise ReadRefused(refused[0]) from None

        return read

    def _warn_once(self, workspace: str, name: str, key: str, reason: str) -> None:
        with self._warned_lock:
            if (workspace, name, key, reason) in self._warned:
                return
            self._warned.add((workspace, name, key, reason))
        log.warning(
            "workspace %s: secret %s key %s cannot be read: %s",
            sessions.logged(workspace),
            name,
            key,
            reason,
        )

    def _mapped(self, workspace: str) -> ConfigEntries | None:
        """The workspace's mappings as it is now, or None when it maps none."""
        try:
            loaded = self.configs.load(workspace)
        except InvalidName:
            return None
        if loaded.error is not None or loaded.config is None:
            return None
        section = loaded.config.secrets
        if section is None or not section.entries:
            return None
        return ConfigEntries(
            section.entries,
            f"{workspace}/{CONFIG_FILE}",
            source="workspace",
            read=self._reader(workspace),
        )

    def _built(self, workspace: str) -> dict[str, dict]:
        mapped = self._mapped(workspace)
        if mapped is None:
            return {}
        entries: dict[str, dict] = {}
        mapped.apply(entries, {})
        return entries

    def names(self, workspace: str) -> list[str]:
        return sorted(self._built(workspace))

    def entry(self, workspace: str, name: str) -> dict | None:
        return self._built(workspace).get(name)

    def value(self, workspace: str, name: str, key: str) -> str | None:
        mapped = self._mapped(workspace)
        conf = None if mapped is None else mapped.entries.get(name)
        ref = None if conf is None else conf.keys.get(key)
        return None if ref is None else mapped.value(ref, name, key)

    def stamp(self, workspace: str, name: str) -> tuple:
        mapped = self._mapped(workspace)
        conf = None if mapped is None else mapped.entries.get(name)
        if conf is None:
            return ()
        return tuple(ConfigEntries.stamp(ref) for _, ref in sorted(conf.keys.items()))

    def token(self, workspace: str) -> Hashable:
        """The file's revision: one `stat` when warm, moved by every save."""
        try:
            return self.configs.load(workspace).revision
        except InvalidName:
            return None

    def workspaces(self) -> list[str]:
        """The workspaces that keep a config, which is where a mapping lives."""
        return self.configs.kept_names()


class View:
    """One workspace's secrets: the global ones and its own, as one snapshot.

    Taken once, when `Catalogue.view` builds it, so every method answers from
    the same entries and the same owners. A value is still read live from its
    owner: the snapshot fixes which secret and which owner, not what is in the
    file.

    `listing` holds the global secrets and this workspace's own, a clash
    included: a workspace secret named as a global one is listed refused, and
    is never in `entry`, `value` or the scrub's forms. So is a shadowed global
    temp secret, listed after the secret that holds its name.
    """

    def __init__(
        self,
        workspace: str,
        shared: dict,
        owned: dict,
        clashes: list,
        owners: dict,
        revision: int,
        off: bool,
        shadowed: Sequence = (),
    ):
        self.workspace = workspace
        self._shared = shared  # the global entries, never edited here
        self._owned = owned  # this workspace's own usable-or-refused entries
        self._clashes = clashes  # its entries refused for a global name
        # Global entries refused for a name another global secret holds.
        self._shadowed = list(shadowed)
        self._entries = {**shared, **owned} if owned else shared
        self._owners = owners
        self._revision = revision
        self._off = off

    @property
    def empty(self) -> bool:
        """Whether it holds no usable secret: nothing to mask, nothing to bind."""
        return not any(_usable(entry) for entry in self._entries.values())

    @property
    def off(self) -> bool:
        """Whether no global secret is configured or held and this workspace
        maps or holds none, refused entries included."""
        return self._off

    def listing(self) -> dict:
        """The view, as a caller may see it: by name, then global first, a
        shadowed entry after the one holding its name. Names and keys, never
        values."""
        # Sorted is stable: a shadowed entry, global too, stays after its holder.
        listed = sorted(
            [*self._entries.values(), *self._shadowed, *self._clashes],
            key=lambda e: (e["name"], e.get("scope") != "global"),
        )
        return {"count": len(listed), "workspace": self.workspace, "secrets": listed}

    def own(self) -> list[dict]:
        """This workspace's own entries, clashes included, by name."""
        return sorted([*self._owned.values(), *self._clashes], key=lambda e: e["name"])

    def shared(self) -> list[dict]:
        """The global entries by name, a shadowed one after its holder."""
        return sorted(
            [*(self._shared[name] for name in sorted(self._shared)), *self._shadowed],
            key=lambda e: e["name"],
        )

    def entry(self, name: str) -> dict | None:
        return self._entries.get(name)

    def value(self, name: str, key: str) -> str | None:
        """One value, for the binding path. No surface reaches this.

        Read now, so a rotated password is the one typed. The snapshot fixes
        which secret and which owner, not what is inside it.
        """
        owner = self._owners.get(name, {}).get(key)
        if owner is None:
            return None
        return owner.value(name, key)

    def used(self, name: str, key: str) -> None:
        """A bind used this key: tell its owner, if it marks a use (a temp
        secret's TTL slides). A failure is logged by its type and never fails
        the bind."""
        used = getattr(self._owners.get(name, {}).get(key), "used", None)
        if used is None:
            return
        try:
            used(name, key)
        except Exception as exc:  # noqa: BLE001 - a use is best effort
            log.warning("could not mark %s/%s used: %s", name, key, type(exc).__name__)

    def unresolved(self, name: str, key: str) -> str | None:
        """Why a config-defined key has no value, or None."""
        entry = self.entry(name) or {}
        return next(
            (u["reason"] for u in entry.get("keys_unresolved", []) if u["key"] == key),
            None,
        )

    def allows(self, name: str, url: str) -> bool:
        """Whether this secret may be used on the page the browser is on.

        No leash, or one that does not parse, means nowhere; such a secret
        carries `refused` in its listing entry.
        """
        entry = self.entry(name)
        if entry is None or not _usable(entry):
            return False
        allowed = entry.get("allowed_urls") or []
        return bool(allowed) and origin(url) in allowed

    def revision(self) -> int:
        """Moves when a usable secret's key file is replaced, or its leash names
        other origins, or a global token moved.

        A stat-based hash computed with the snapshot, so it lags a rotation by
        at most `CACHE_SECONDS`. It carries no value.
        """
        return self._revision

    def _forms(self, wanted, read=None) -> Forms:
        """The forms of every usable secret `wanted(entry)` accepts, one read per key.

        A refused or unleashed secret is never read. A key that cannot be read
        adds nothing, and is logged by its exception's type alone: a value must
        not reach a log line, and a secret never read cannot have been typed. A temp
        secret's failed read raises instead: it can fail after it was typed.
        ``read`` reads one value, `value` unless the catalogue's own methods
        pass theirs.
        """
        read = read or self.value
        forms = Forms()
        for name, entry in self._entries.items():
            if not _usable(entry) or not wanted(entry):
                continue
            for key in entry["keys"]:
                if not masked(entry, key):
                    continue
                try:
                    value = read(name, key)
                except Exception as exc:  # one key must not fail all
                    log.warning(
                        "could not read %s/%s: %s", name, key, type(exc).__name__
                    )
                    if entry.get("temp"):
                        raise
                    continue
                forms = forms | Forms.of(value, (name, key))
        return forms

    def forms_for(self, origin_: str) -> Forms:
        """Every form of every secret allowed on this origin, read now: origin
        activation, and rotation rebuilding the current origin's set.

        ``origin_`` is an origin already, as `urls.scope_origin` spells it, and
        is compared as it is with the leash's lines: parsed again, an IPv6 host,
        unbracketed there, is no origin at all, and a secret `allows` would type
        would be in scope nowhere.
        """
        return self._forms_for(origin_)

    def _forms_for(self, origin_: str, read=None) -> Forms:
        if not isinstance(origin_, str) or not origin_:
            return Forms()
        return self._forms(
            lambda entry: origin_ in (entry.get("allowed_urls") or []), read
        )

    def leashed(self) -> Forms:
        """Every form of every usable secret: the unknown-origin fail-closed
        read. A refused secret has no scope and is never read."""
        return self._forms(lambda entry: True)


class Catalogue:
    """Every source, as one list of secrets per workspace.

    A secret is global or a workspace's own. Global sources are consulted in
    order and the first match wins, the way PATH resolves a command. The entry
    says which source and directory it came from. Overlays come after the
    sources and edit what they collected. An owner of a key is anything with
    `value(name, key)` and, optionally, `stamp(name)`.

    Global secrets are in every workspace's view: a directory carries no labels
    to scope it by. A workspace source's secrets are in that workspace's view
    alone, the first match among them winning. `view(workspace)` takes both as
    one snapshot. A workspace secret is never merged over a global one: one
    named as a global secret is refused whole, and the global secret is left
    as it is, so the scrub masks it everywhere and every marker means one
    secret.

    Nothing is shadowed silently. A source that sets `shadowed_listed` (the
    temp kinds) has a name an earlier source or an overlay holds listed with
    `SHADOWED`, never used; an overlay never merges onto one of its entries.

    The catalogue's own `entry`, `value`, `unresolved`, `allows`, `revision`,
    `forms_for` and `leashed` answer for the global view, `shared_view()`.
    """

    def __init__(
        self,
        sources: list[SecretSource],
        ttl: int = CACHE_SECONDS,
        clock=time.monotonic,
        config: ConfigEntries | None = None,
        overlays: Sequence[SecretOverlay] = (),
        workspace_sources: Sequence[WorkspaceSource] = (),
    ):
        self.sources = list(sources)
        self._ttl = ttl
        self._clock = clock
        self.overlays: list[SecretOverlay] = [
            *overlays,
            *([config] if config is not None else []),
        ]
        self.workspace_sources: list[WorkspaceSource] = list(workspace_sources)
        # The global snapshot: expiry, entries, owners, revision, the tokens it
        # was built at, and the shadowed entries. None means rebuild.
        self._cache: tuple[float, dict, dict, int, tuple, list] | None = None
        self._warned: set[str] = set()  # refused names already logged
        self._warned_shadowed: set[str] = set()  # shadowed names already logged
        # (why, workspace, name) already logged, for a workspace's own entries.
        self._warned_in: set[tuple[str, str, str]] = set()
        # (source, workspace) -> (token, expiry, entries, owners, revision)
        self._parts: LRUCache = LRUCache(maxsize=PARTS)
        self._parts_lock = threading.Lock()

    @property
    def config(self) -> ConfigEntries | None:
        """The `secrets.entries` overlay, for a caller that reaches into it."""
        return next((o for o in self.overlays if isinstance(o, ConfigEntries)), None)

    @property
    def active(self) -> bool:
        """Whether any kind built anything, global or workspace. No I/O."""
        return bool(self.sources or self.overlays or self.workspace_sources)

    @property
    def off(self) -> bool:
        """Whether no global kind built anything that holds secrets for good:
        a source or overlay with a `token` (the temp kind) can hold none, so
        it alone leaves this on, and a view is off until it holds one. No I/O."""
        return not any(not hasattr(p, "token") for p in (*self.sources, *self.overlays))

    @property
    def _tokened(self) -> list:
        """Every global source and overlay with a `token`."""
        return [p for p in (*self.sources, *self.overlays) if hasattr(p, "token")]

    @staticmethod
    def _refusal(entry: dict, leash_from_config: bool) -> str | None:
        """Why a secret cannot be used for its leash, naming where to fix it."""
        if entry["origins"] and entry["origins"][0]["source"] == "temp":
            if (
                entry.get("restricted")
                and entry.get("allowed_urls")
                and not entry.get("allowed_urls_rejected")
            ):
                return None
            return UNPARSED.format(fix=_TEMP_UNPARSED)
        mapped = next((o for o in entry["origins"] if o["source"] == "workspace"), None)
        if mapped is not None:
            fill = {"name": entry.get("name"), "location": mapped["location"]}
            if not entry.get("restricted"):
                return UNLEASHED.format(fix=_WORKSPACE_UNLEASHED.format(**fill))
            if entry.get("allowed_urls_rejected") or not entry.get("allowed_urls"):
                return UNPARSED.format(fix=_WORKSPACE_UNPARSED.format(**fill))
            return None
        in_directory = any(o["source"] != "config" for o in entry["origins"])
        directory = in_directory and not leash_from_config
        if not entry.get("restricted"):
            return UNLEASHED.format(
                fix=_DIRECTORY_UNLEASHED if directory else _CONFIG_UNLEASHED
            )
        if entry.get("allowed_urls_rejected") or not entry.get("allowed_urls"):
            return UNPARSED.format(
                fix=_DIRECTORY_UNPARSED if directory else _CONFIG_UNPARSED
            )
        return None

    def _snapshot(self) -> tuple[dict, dict, int, list]:
        """Every global secret, the source of each of its keys, the revision,
        and the shadowed entries.

        The entries and the owners come from one read, so a bind checks the
        leash of the same secret whose value it returns. Owners are per key:
        `secrets.entries` can replace one key of a directory's secret and leave
        the others to the filesystem.

        The revision is a hash of the stamps of every usable secret's key files
        and of its leash, so it moves when a key is rotated or `allowed_urls`
        changes, at most every `CACHE_SECONDS`. A source or overlay with a
        `token()` has it read once per call: one that moved rebuilds at once,
        and the tokens join the revision. A token that raises fails the call.

        A `shadowed_listed` source's entry whose name an earlier source holds,
        or an overlay makes an entry of, is shadowed: listed refused, never in
        the entries or the owners. Its entries are taken out before the
        overlays run, so an overlay never merges onto one.
        """
        tokened = self._tokened
        tokens = tuple(p.token() for p in tokened)
        now = self._clock()
        cached = self._cache
        if cached is not None and now < cached[0] and cached[4] == tokens:
            return cached[1], cached[2], cached[3], cached[5]
        entries: dict[str, dict] = {}
        owners: dict[str, dict] = {}
        from_config: set[str] = set()  # leash declared by an overlay
        listed: list[dict] = []  # entries to list shadowed
        # A `shadowed_listed` source's entries, kept out of the overlays.
        aside: dict[str, tuple[dict, dict]] = {}
        for source in self.sources:
            shadowed_listed = getattr(source, "shadowed_listed", False)
            for name in source.names():
                held = name in entries or name in aside
                if held and not shadowed_listed:
                    continue  # first match wins
                entry = source.entry(name)
                if entry is None:
                    continue
                if held:
                    listed.append(entry)
                elif shadowed_listed:
                    aside[name] = (entry, dict.fromkeys(entry["keys"], source))
                else:
                    entries[name] = entry
                    owners[name] = dict.fromkeys(entry["keys"], source)
        for overlay in self.overlays:
            from_config |= overlay.apply(entries, owners)
        for name, (entry, owned) in aside.items():
            if name in entries:  # an overlay made an entry of it
                listed.append(entry)
            else:
                entries[name] = entry
                owners[name] = owned
        shadowed = [self._shadow(entry, entries[entry["name"]]) for entry in listed]
        for name, entry in entries.items():
            entry["scope"] = "global"
            refused = self._refusal(entry, name in from_config)
            if refused:
                entry["refused"] = refused
                if name not in self._warned:
                    self._warned.add(name)
                    log.warning("secret %s cannot be used: %s", name, refused)
        stamped = (
            tuple(sorted(self._stamps(entries, owners))),
            tuple(self._leashes(entries)),
        )
        revision = hash((*stamped, tokens) if tokened else stamped)
        self._cache = (now + self._ttl, entries, owners, revision, tokens, shadowed)
        return entries, owners, revision, shadowed

    def _shadow(self, entry: dict, holder: dict) -> dict:
        """``entry``, shadowed by ``holder``: listed refused, logged once by its
        name and the holder's source."""
        name = entry["name"]
        if name not in self._warned_shadowed:
            self._warned_shadowed.add(name)
            log.warning(
                "secret %s cannot be used: a %s secret holds its name",
                name,
                holder["origins"][0]["source"] if holder["origins"] else "?",
            )
        return {
            **entry,
            "scope": "global",
            "refused": SHADOWED.format(name=name),
        }

    def _part(self, source: WorkspaceSource, workspace: str) -> tuple[dict, dict, int]:
        """One workspace source's secrets in ``workspace``: entries, owners and
        revision, kept while its token holds and for at most `CACHE_SECONDS`,
        so a save is seen at the next view and a `file` key is stamped again."""
        token = source.token(workspace)
        now = self._clock()
        ident = (source, workspace)
        with self._parts_lock:
            cached = self._parts.get(ident)
        if cached is not None and cached[0] == token and now < cached[1]:
            return cached[2], cached[3], cached[4]
        entries: dict[str, dict] = {}
        owners: dict[str, dict] = {}
        owner = WorkspaceOwner(source, workspace)
        for name in source.names(workspace):
            if name in entries:
                continue
            entry = source.entry(workspace, name)
            if entry is None:
                continue
            entries[name] = {**entry, "scope": "workspace", "workspace": workspace}
            owners[name] = dict.fromkeys(entry["keys"], owner)
        for name, entry in entries.items():
            refused = self._refusal(entry, False)
            if refused:
                entry["refused"] = refused
                self._warn_once(
                    "refused",
                    workspace,
                    name,
                    "secret %s in workspace %s cannot be used: %s",
                    refused,
                )
        revision = hash(
            (
                tuple(sorted(self._stamps(entries, owners))),
                tuple(self._leashes(entries)),
                self._references(entries),
            )
        )
        with self._parts_lock:
            self._parts[ident] = (token, now + self._ttl, entries, owners, revision)
        return entries, owners, revision

    def _warn_once(
        self, why: str, workspace: str, name: str, message: str, *rest
    ) -> None:
        """Log one workspace entry's refusal once per process, by name only."""
        if (why, workspace, name) in self._warned_in:
            return
        self._warned_in.add((why, workspace, name))
        log.warning(message, name, sessions.logged(workspace), *rest)

    def view(self, workspace: str) -> View:
        """``workspace``'s secrets as one snapshot: the global ones, then each
        workspace source's own, checked for a clash before they are combined.
        An empty name is refused: the global secrets alone are `shared_view()`.

        A token that raises fails the view, and nothing serves the old one.
        """
        if not workspace:
            raise ValueError("a secrets view needs a workspace name")
        return self._build(workspace)

    def shared_view(self) -> View:
        """The global secrets alone, no workspace's own."""
        return self._build("")

    def _build(self, workspace: str) -> View:
        """The view of ``workspace``, or of no workspace when it is empty."""
        shared, shared_owners, revision, shadowed = self._snapshot()
        owned: dict[str, dict] = {}
        owned_owners: dict[str, dict] = {}
        revisions = []
        clashes = []
        if workspace:
            for source in self.workspace_sources:
                entries, owners, part = self._part(source, workspace)
                revisions.append(part)
                shadowed_listed = getattr(source, "shadowed_listed", False)
                for name, entry in entries.items():
                    if name not in owned:  # first match wins
                        owned[name] = entry
                        owned_owners[name] = owners[name]
                    elif shadowed_listed:  # never dropped silently
                        clashes.append({**entry, "refused": SHADOWED.format(name=name)})
                        self._warn_once(
                            "shadowed",
                            workspace,
                            name,
                            "secret %s in workspace %s cannot be used: another "
                            "of its secrets holds its name",
                        )
        for name in sorted(owned):
            if name not in shared:
                continue
            entry = owned.pop(name)
            clash = CLASH_TEMP if entry.get("temp") else CLASH
            clashes.append({**entry, "refused": clash.format(name=name)})
            del owned_owners[name]
            self._warn_once(
                "clash",
                workspace,
                name,
                "secret %s in workspace %s cannot be used: a global secret has "
                "its name",
            )
        owners = {**shared_owners, **owned_owners} if owned_owners else shared_owners
        return View(
            workspace,
            shared,
            owned,
            clashes,
            owners,
            hash((revision, hash(tuple(revisions)))),
            off=self.off and not shared and not (owned or clashes),
            shadowed=shadowed,
        )

    @staticmethod
    def _references(entries: dict) -> tuple:
        """Where every usable secret's keys are read from, never a value: a
        key moved to another file or variable must move the revision even
        when its stamp is `()`."""
        return tuple(
            sorted(
                (
                    name,
                    json.dumps(
                        entry.get("key_sources") or {}, sort_keys=True, default=str
                    ),
                )
                for name, entry in entries.items()
                if _usable(entry)
            )
        )

    @staticmethod
    def _leashes(entries: dict) -> list:
        """Every usable secret's leash, each with its name: a browser's set for
        an origin is built from the leash, so an origin added to it must
        rebuild the sets as a rotation does, or the value is typed there and
        read back raw."""
        return sorted(
            (name, tuple(sorted(entry.get("allowed_urls") or [])))
            for name, entry in entries.items()
            if _usable(entry)
        )

    def _stamps(self, entries: dict, owners: dict) -> list:
        """The stamps of every usable secret's key files, each with its name."""
        stamps = []
        for name, entry in entries.items():
            if not _usable(entry):
                continue
            seen = set()
            for owner in owners[name].values():
                if id(owner) in seen:
                    continue
                seen.add(id(owner))
                # An owner without `stamp` stamps `()`: it never notices a rotation.
                stamp = getattr(owner, "stamp", lambda _name: ())(name)
                stamps.append((name, stamp))
        return stamps

    def listing(self, workspace: str) -> dict:
        """``workspace``'s view, as a caller may see it. Names and keys, never
        values."""
        return self.view(workspace).listing()

    def listing_all(self, workspaces: Iterable[str]) -> dict:
        """Every secret on the server: the global ones by name, then each
        workspace's own by workspace and name. For the admin, never scrubbed.

        A workspace whose view cannot be built is logged by its name and the
        failure's type, and left out: one broken store never hides the rest.
        The global view's failure is the listing's."""
        listed = list(self.shared_view().shared())
        for workspace in sorted(set(workspaces)):
            # Outside the try: a global failure is the listing's, not a skip.
            self._snapshot()
            try:
                own = self.view(workspace).own()
            except Exception as exc:  # noqa: BLE001 - one workspace, logged and skipped
                log.warning(
                    "secrets: the secrets of workspace %s cannot be listed (%s)",
                    workspace,
                    type(exc).__name__,
                )
                continue
            listed.extend(own)
        return {"count": len(listed), "secrets": listed}

    def refuse_clash(self, workspace: str, config) -> None:
        """Refuse a workspace config that names a global secret, or one of the
        workspace's temp secrets, in its `secrets.entries`: one clause per name,
        by name. A config with none passes."""
        section = None if config is None else getattr(config, "secrets", None)
        entries = None if section is None else getattr(section, "entries", None)
        if not entries:
            return
        shared = self.shared_view()
        clauses = {
            name: CLASH.format(name=name)
            for name in entries
            if shared.entry(name) is not None
        }
        for source in self.workspace_sources:
            if not getattr(source, "shadowed_listed", False):
                continue
            for name in source.names(workspace):
                if name in entries:
                    clauses.setdefault(name, TEMP_HELD.format(name=name))
        if clauses:
            raise ValueError(
                "; ".join(
                    f"`secrets.entries.{name}`: {clauses[name]}"
                    for name in sorted(clauses)
                )
            )

    def holders(self) -> list[str]:
        """Every workspace a workspace source holds secrets for: a config that
        maps them, a temp secret. For the admin listing. Reads the stores."""
        held: set[str] = set()
        for source in self.workspace_sources:
            held.update(getattr(source, "workspaces", list)())
        return sorted(held)

    def holder_of(self, name: str, workspace: str | None = None) -> str | None:
        """Who holds ``name``, as a 409 says it, or None: a global secret,
        shadowed ones included, and then, with ``workspace``, that workspace's
        own, clashes included. Read from the entry's first origin."""
        shared = self.shared_view()
        entry = shared.entry(name) or next(
            (e for e in shared._shadowed if e["name"] == name), None
        )
        if entry is not None:
            return _GLOBAL_HOLDERS.get(_first_source(entry), "a global secret")
        if workspace:
            entry = next(
                (e for e in self.view(workspace).own() if e["name"] == name), None
            )
            if entry is not None:
                return _OWN_HOLDERS.get(
                    _first_source(entry), "a secret in this workspace"
                )
        return None

    def entry(self, name: str) -> dict | None:
        return self.shared_view().entry(name)

    def value(self, name: str, key: str) -> str | None:
        """One value, for the binding path. No surface reaches this."""
        return self.shared_view().value(name, key)

    def unresolved(self, name: str, key: str) -> str | None:
        """Why a config-defined key has no value, or None."""
        return self.shared_view().unresolved(name, key)

    def allows(self, name: str, url: str) -> bool:
        """Whether this global secret may be used on the page the browser is on."""
        return self.shared_view().allows(name, url)

    def revision(self) -> int:
        """The global view's revision (`View.revision`)."""
        return self.shared_view().revision()

    def forms_for(self, origin_: str) -> Forms:
        """The global view's forms for this origin (`View.forms_for`), each
        value read through `value`."""
        return self.shared_view()._forms_for(origin_, self.value)

    def leashed(self) -> Forms:
        """Every form of every usable global secret (`View.leashed`), each value
        read through `value`."""
        return self.shared_view()._forms(lambda entry: True, self.value)


def _first_source(entry: dict) -> str | None:
    origins = entry.get("origins") or []
    return origins[0]["source"] if origins else None


# `holder_of`'s answers, by the holding entry's first origin's source. The temp
# two are public: the admin's delete tells its own holder by them.
TEMP_GLOBAL_HOLDER = "a global temp secret"
TEMP_OWN_HOLDER = "a temp secret in this workspace"
_GLOBAL_HOLDERS = {
    "filesystem": "a secret in secrets.dirs",
    "config": "a secret in secrets.entries",
    "temp": TEMP_GLOBAL_HOLDER,
}
_OWN_HOLDERS = {
    "workspace": "a secret this workspace maps in its workspace.yaml",
    "temp": TEMP_OWN_HOLDER,
}


def kinds() -> list[type[SecretKind]]:
    """The registered kinds in the order they are applied: global, then
    workspace; within each, sources then overlays, each by `order` and then
    name. A built-in kind missing, or a kind with no known role or scope, stops
    the boot."""
    discovered = SECRET_KINDS.discover()
    for name in BUILT_IN:
        if name not in discovered:
            raise RuntimeError(
                f"{GROUP}: the built-in kind {name!r} is not installed; install "
                "kubed-selenium-flow (pip install -e . in a checkout)"
            )
    found = list(discovered.values())
    for kind in found:
        role = getattr(kind, "role", None)
        scope = getattr(kind, "scope", None)
        if role not in ROLES:
            raise TypeError(
                f"{GROUP}: {kind.kind!r} has role {role!r}; "
                f"a kind is one of {', '.join(ROLES)}"
            )
        if scope not in SCOPES:
            raise TypeError(
                f"{GROUP}: {kind.kind!r} has scope {scope!r}; "
                f"a kind's scope is one of {', '.join(SCOPES)}"
            )
        if scope == "workspace" and role != "source":
            raise TypeError(
                f"{GROUP}: {kind.kind!r} is a workspace kind with role {role!r}; "
                "a workspace kind is a source, and never merges over another secret"
            )
    return sorted(
        found,
        key=lambda k: (SCOPES.index(k.scope), ROLES.index(k.role), k.order, k.kind),
    )


def from_settings(
    conf: SecretsSettings,
    config_file: str | None = None,
    configs=None,
    temp=None,
    references: Mapping[str, str] | None = None,
    connections: Connections | None = None,
) -> Catalogue:
    """The catalogue built from the registered kinds, always: inactive when
    none of them made anything. ``configs`` is the server's workspace configs,
    which a workspace kind reads; ``temp`` is the temp secrets' store, which a
    kind that `wants` it is given, and without which the temp kinds build
    nothing; ``references`` is the loaded config's record of its references
    (`QuickMCP.config_references`), and ``connections`` kubed-mcp's
    `Connections`, without which the workspace kind builds nothing, are offered
    the same way."""
    extra = {
        "temp": temp,
        "references": references or {},
        "connections": connections,
    }
    sources: list[Any] = []
    overlays: list[Any] = []
    workspace_sources: list[Any] = []
    for kind in kinds():
        for k in getattr(kind, "wants", ()):
            if k not in extra:
                raise TypeError(
                    f"secret kind {kind.kind!r} wants {k!r}, which this server "
                    "does not give"
                )
        given = {k: extra[k] for k in getattr(kind, "wants", ())}
        if kind.scope == "workspace":
            workspace_sources.extend(
                kind.build(conf, config_file=config_file, configs=configs, **given)
            )
            continue
        made = kind.build(conf, config_file=config_file, **given)
        (sources if kind.role == "source" else overlays).extend(made)
    if not (sources or overlays or workspace_sources):
        log.info(
            "secrets: none configured (set secrets.dirs or secrets.entries, or "
            "map one in a workspace's workspace.yaml)"
        )
    else:
        mapped = any(s.kind == "workspace" for s in workspace_sources)
        held = (
            ""
            if temp is None
            else f", temp in {temp.engine}" + (", encrypted" if temp.encrypted else "")
        )
        log.info(
            "secrets: %s director%s, %s from config%s%s",
            len(conf.dirs),
            "y" if len(conf.dirs) == 1 else "ies",
            len(conf.entries),
            ", mapped per workspace" if mapped else "",
            held,
        )
    return Catalogue(sources, overlays=overlays, workspace_sources=workspace_sources)


# ---------------------------------------------------------------------------
# The surface: one read. No tool and no Token-door route gets one, creates,
# updates or deletes a secret: an agent that could write a secret could write
# one whose _allowed_urls it chose. The admin adds temp secrets (SEC-80), and no
# agent ever chooses a leash.

LIST_URI = "secret://secrets"

# A `keys` entry with only settings, naming a key no directory has.
NO_SUCH_KEY = "no directory provides it"

# A listing entry's `refused`, with `{fix}` naming the source to fix.
UNLEASHED = "no allowed sites are declared, so it cannot be used: {fix}"
UNPARSED = "its allowed sites do not parse, so it cannot be used: {fix}"

_DIRECTORY_UNLEASHED = (
    "add an `_allowed_urls` file to its directory with one origin per line "
    "(such as `https://app.example.com`), or `allowed_urls` to its "
    "`secrets.entries` entry."
)
_CONFIG_UNLEASHED = (
    "add `allowed_urls` to its `secrets.entries` entry, one origin per item "
    "(such as `https://app.example.com`)."
)
_DIRECTORY_UNPARSED = (
    "fix the lines listed in `allowed_urls_rejected`, or, when none are listed "
    "(an empty `_allowed_urls` file), add one origin per line (such as "
    "`https://app.example.com`)."
)
_CONFIG_UNPARSED = (
    "fix `allowed_urls` in its `secrets.entries` entry, which names no usable site."
)
_WORKSPACE_UNLEASHED = (
    "add `allowed_urls` to `secrets.entries.{name}` in {location}, one origin per "
    "item (such as `https://app.example.com`)."
)
_WORKSPACE_UNPARSED = (
    "fix `secrets.entries.{name}.allowed_urls` in {location}, which names no "
    "usable site."
)
_TEMP_UNPARSED = "delete this temp secret and add it again with its sites."

# A workspace secret's `refused` when a global secret has its name, and the
# clause a save naming one is refused with. Global wins: never merged.
CLASH = "a global secret is named `{name}`: rename this one in the workspace's config"
# The same, for a workspace's temp secret, which is not in its config.
CLASH_TEMP = (
    "a global secret is named `{name}`: delete this temp secret and add it under "
    "another name"
)
# A temp secret's `refused` when a mounted, configured or mapped secret holds its
# name: listed, never used, and never dropped silently.
SHADOWED = (
    "a mounted or configured secret is named `{name}`: delete this temp secret and "
    "add it under another name"
)
# A save's clause when it maps a name one of the workspace's temp secrets holds.
TEMP_HELD = "a temp secret in this workspace is named `{name}`: delete it first"

LIST_DESCRIPTION = (
    "The secrets you can bind to a field, by name.\n\n"
    "You never see a value — not here, not anywhere. Each entry gives the "
    "secret's name, the keys inside it, what it is for, and the sites it may "
    "be used on.\n\n"
    "To use one, do NOT ask for it: name it where the value would go. Pass "
    "write a secret instead of text — secret={'name': ..., 'key': ...} — or "
    "in a saved flow put the same thing in that step's args. The server reads "
    "it and types it; it never passes through you, which is the point.\n\n"
    "Every secret names the sites it may be used on (allowed_urls), and only "
    "there. One that carries `refused` cannot be used at all until an operator "
    "fixes it, and the sentence says how. "
    "A value you typed comes back as [secret:name/key] in every later read on "
    "its sites, unless its key_sources entry says masked: false."
)


def register(mcp, catalogue, token: str | None, prefix: str = "", configs=None) -> None:
    """Serve the catalogue's endpoint. Its resource is
    `mcp.libraries.SecretLibrary`'s: secret:// is a library."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse

    from . import errors, faults
    from .http import auth
    from .workspace.workspaces import Caller, values_of

    def listing(caller) -> dict:
        if not catalogue.active:
            raise ValueError(OFF)
        view = catalogue.view(caller.name)
        if view.off:
            raise ValueError(OFF)
        return view.listing()

    @mcp.custom_route(f"{prefix}/secrets", methods=["GET"], name="secrets")
    async def secrets_route(request):
        if not auth.authorized(request, token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            caller = Caller.from_request(*values_of(request))
            if configs is not None and caller.named:
                configs.check(caller.named)
            return JSONResponse(await run_in_threadpool(listing, caller))
        except Exception as exc:  # noqa: BLE001 - errors.py decides what it means
            return JSONResponse(
                {"error": faults.message(exc)}, status_code=errors.status_for(exc)
            )


# ---------------------------------------------------------------------------
# Binding: the one path that returns a value.

# Raised by the listing and by the bind, as different exception types.
OFF = (
    "secrets are not enabled for this workspace: the server has no secrets.dirs, "
    "secrets.entries or global temp secret, and this workspace maps none in its "
    "workspace.yaml and has no temp secret"
)

# Only `write` types a value into a field. `execute_script` could read it back,
# and `navigate` would put it in history, the referrer and the workspace record.
BINDABLE = {"write"}
NOT_YET = {"upload_file"}  # a credentials file is a plausible later case


class Refused(ValueError):
    """A binding this server will not perform.

    A ValueError so `errors.py` returns 400: every one of these is something
    the caller or the operator can fix, and none of them is our failure.
    """


def check(view, reference, tool: str = "write") -> dict:
    """The entry a `secret` reference names in ``view``, or refuse.

    Everything that needs no page: the reference's shape, the tool, the
    view, the entry, the key, and the leash being usable at all. `bind`
    asks it first, and `binding.bind_into` asks it before the page is read, so
    a refused secret costs no WebDriver round trip.
    """
    # The HTTP surface passes raw JSON in, so the shape is checked here too, by
    # the flow validator's rule: a reference with a field this reads nothing
    # from asks for a different binding than the one that would run.
    from .flows.document import reference_problems

    problems = reference_problems(reference)
    if problems:
        raise Refused("; ".join(problems))
    name, key = reference["name"], reference["key"]

    if tool in NOT_YET:
        raise Refused(
            f"{tool} cannot take a secret yet — only {', '.join(sorted(BINDABLE))} can"
        )
    if tool not in BINDABLE:
        raise Refused(
            f"a secret cannot be bound into {tool}: only "
            f"{', '.join(sorted(BINDABLE))} may receive one, because it is the "
            "only action that types a value into a field and nothing else"
        )
    if view is None or view.off:
        raise Refused(OFF)
    entry = view.entry(name)
    if entry is None:
        raise Refused(
            f"there is no secret called {name!r}. secret://secrets shows what there is."
        )
    if key not in entry["keys"]:
        raise Refused(
            f"the secret {name!r} has no key {key!r}. It has: "
            f"{', '.join(entry['keys']) or 'none'}"
        )
    if entry.get("refused"):
        # Identifiers only.
        log.warning(
            "REFUSED binding secret %s/%s: no usable allowed sites",
            entry.get("name") or "?",
            key,
        )
        raise Refused(f"the secret {name!r} cannot be used: {entry['refused']}")
    return entry


def bind(view, reference, url: str | tuple[str, ...], tool: str = "write") -> str:
    """The value a `secret` reference names, or refuse.

    The only function in this package that returns a secret value, to the one
    surface about to type it into a field. Read fresh, so a rotated credential
    is the one typed; not cached, not logged, and not put in any result.

    ``url`` is the page the browser is on, read at the moment of the bind. In a
    frame it is the top page and then the frame's origin (`binding.receiving`),
    and each must be allowed, so the frame only tightens. A refusal names the
    first one that is not. A secret with no usable leash is refused before any
    page is considered (`check`).

    ``view`` is the caller's workspace view (`Catalogue.view`), the one
    `check` was asked of.
    """
    entry = check(view, reference, tool)
    name, key = reference["name"], reference["key"]

    # The audit lines name the secret as the catalogue resolved it, so nothing
    # they log comes from the request, and a scanner does not read a field of
    # the caller's `{"secret": ...}` as the secret itself.
    known = entry.get("name") or "?"
    known_key = next((k for k in entry["keys"] if k == key), "?")

    pages = (url,) if isinstance(url, str) else tuple(url)
    for here in pages:
        if view.allows(name, here):
            continue
        log.warning(
            "REFUSED binding secret %s/%s on %s: not an allowed site",
            known,
            known_key,
            origin(here) or "an unknown page",
        )
        allowed = ", ".join(entry.get("allowed_urls") or [])
        raise Refused(
            f"the secret {name!r} may not be used on "
            f"{origin(here) or 'this page'}. It allows: "
            # A directory's `_allowed_urls` that does not parse, or a config
            # `allowed_urls: []`.
            + (allowed or "nowhere — its allowed_urls list is empty or does not parse")
        )

    value = view.value(name, key)
    if value is None:
        reason = view.unresolved(name, key)
        raise Refused(
            f"the secret {name!r} cannot read {key!r}: {reason}"
            if reason
            else f"the secret {name!r} has no readable value for {key!r}"
        )
    # Only a bind slides a temp secret's TTL. A view without the hook (a fake,
    # an older one) marks nothing; `View.used` never raises.
    used = getattr(view, "used", None)
    if used is not None:
        used(name, key)

    # The audit trail: what was used, where, by which action. Never `value`.
    log.info(
        "bound secret %s/%s on %s for %s",
        known,
        known_key,
        " in ".join(reversed([origin(p) for p in pages])),
        tool,
    )
    return value


def perform_write(
    catalogue,
    actions,
    workspaces,
    name: str,
    kwargs: dict,
    *,
    surface: str = "mcp",
    own: str | None = None,
) -> dict:
    """A whole bound write (resolve, type, redact, remember) on either surface.

    Not routed through ``Workspaces.act``, which touches the workspace with the
    URL the action returned: ``submit=True`` can land the browser on
    ``?q=<what was typed>``, and the record would hold the credential before it
    was redacted. It settles like any other action, through
    ``Workspaces.settle``, with the page withheld when the value reached it.

    The page read, the leash check and the keystrokes are one turn on the
    browser (`workspace.locks`), so no other call can navigate or switch frames
    between the check and the typing.

    It is a call like any other (`workspace.calls`), begun inside that turn and
    refused there while a person holds the browser (`faults.Controlled`). The
    value's every spelling is handed to capture before the keystrokes, so a page
    that echoes it is masked from its first event, and with capture on the
    result carries ``page`` like `Workspaces.act`'s.

    The tabs are followed at both ends, as `Workspaces._said` follows them:
    the check before comes before the page is read, so the leash is asked of
    the tab the keystrokes reach, and the check after is merged into the
    result. With sites lists, a check that clears a tab refuses the write:
    before the page is read, so nothing is typed (WS-105), and after it
    (WS-104).

    ``own`` is the caller's own session (`Workspaces.own`): the hint names the
    session ``name`` when that is another, as `Workspaces.act`'s does.
    """
    from . import binding, faults
    from .core import tabs

    calls = workspaces.calls
    resolved, kind = workspaces.resolved(name)
    hidden = Forms()
    failure = None
    try:
        with locks.driving(resolved), workspaces.acting_in(name):
            try:
                moved = workspaces.followed(name, resolved)
                # A write names no URL: it refuses one already.
                tabs.refuse_moved(moved, names_url=False)
            except Exception as exc:  # noqa: BLE001 - re-raised below, scrubbed
                failure = exc
            if failure is not None:
                # Before anything was typed; its page is unknown.
                workspaces.scrubber.error(name, resolved, failure, [None])
                raise failure
            # The scrub checks the secrets in scope where the browser was before
            # the call as well as where it landed.
            before = workspaces.origins.current(name, resolved)
            begun = None
            try:
                # Refused here while a person holds the browser: after the turn,
                # before the page is read, beginning nothing.
                begun = calls.begin(name, resolved, browser=kind, tool="write", own=own)
                given, guarded = binding.bind_into(
                    kwargs,
                    catalogue,
                    lambda: binding.receiving(actions.page(resolved)),
                    "write",
                    binding.DIRECT,
                    workspace=sessions.split(name)[0],
                )
                hidden = binding.forms_of(given, guarded)
                calls.bound(name, hidden)
                rest = {k: v for k, v in given.items() if k not in ("text", "url")}
                result = actions.write(resolved, given["text"], **rest)
            except Exception as exc:  # noqa: BLE001 - re-raised below, scrubbed
                if begun is not None:
                    calls.end(
                        begun, tool="write", surface=surface, browser=kind, error=exc
                    )
                failure = exc
            page = None
            tabs_after: dict = {}
            if begun is not None:
                if failure is None:
                    page = calls.end(begun, tool="write", surface=surface, browser=kind)
                try:
                    tabs_after = workspaces.followed(
                        name, resolved, failure, after=True
                    )
                    tabs.refuse_landed(tabs_after, "write", failure)
                except (faults.TabClosed, faults.SiteLanded) as said:
                    failure = said
            if failure is not None:
                # A move the checks kept is said, or no call would say it.
                faults.note_moved(failure, moved, tabs_after, ran=begun is not None)
                # Scrubbed in place, never swallowed or rewrapped, so it keeps its
                # type and status: an action puts its arguments in its error
                # text. Outside the `except`, so a failed scrub is never chained
                # to the original.
                _scrub_typed(failure, hidden)
                workspaces.scrubber.error(name, resolved, failure, [before, None])
                raise failure
            result = tabs.merged(result, moved, tabs_after)
            # The page it landed on is heard whether or not it is recorded: the
            # origin is what scopes the secrets, and it never carries a value.
            # Heard as a call's is, so a move's ``in_frame: false`` is too.
            after = workspaces._arrived(name, resolved, result)
            shown = binding.after({**result, "text_from": "secret"}, guarded, hidden)
            origins = [before, after]
            if "opened" in result:
                # The pages of tabs the write was not on: every usable secret.
                origins.append(None)
            shown, carried = workspaces.scrubber.result(name, resolved, shown, origins)
        # Only remember a page no value reached, typed or in scope there: a
        # later reattach would navigate to it. `settle` touches either way, so a
        # withheld page still slides the TTL, and puts on `shown` what a silent
        # reopen brought back.
        safe = None if carried else binding.safe_url(result, hidden)
        workspaces.settle(name, shown, url=safe, browser=resolved, own=own)
        if page is not None:
            shown["page"] = page
    except Exception as exc:
        # Scrubbed above before it was raised; the note `failed` adds is this
        # server's fixed words and a count, never a page's.
        workspaces.failed(name, exc, browser=resolved)
        raise
    return shown


def _scrub_typed(exc: BaseException, hidden) -> None:
    """Scrub ``exc`` of the value just typed, in place; `faults.ScrubFailed`,
    from nothing, when that cannot be done (`redaction.Unscrubbed`)."""
    from . import faults, redaction

    failed = False
    try:
        redaction.scrub_error(exc, hidden)
    except redaction.Unscrubbed:
        failed = True
    if failed:
        log.warning("a failed write could not be scrubbed: Unscrubbed")
        raise faults.ScrubFailed() from None


def matching_secrets(secrets: list[dict] | None, host: str) -> list[dict]:
    """The secrets allowed on ``host``, names and keys only. One that carries
    `refused` or `allowed_urls_rejected` is usable nowhere, its valid lines
    included (`Catalogue.allows`), so it is not listed."""
    return [
        {
            "name": s["name"],
            "description": s.get("description") or "",
            "keys": list(s.get("keys") or []),
        }
        for s in secrets or []
        if not s.get("refused")
        and not s.get("allowed_urls_rejected")
        and any(host_of(u) == host for u in s.get("allowed_urls") or [])
    ]


def process_environ() -> Mapping[str, str]:
    """The process's environment. This module is the one that reads it."""
    return os.environ
