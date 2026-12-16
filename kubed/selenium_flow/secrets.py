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

import logging
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol
from urllib.parse import urlsplit

from kubed.mcp.entrypoints import Group
from pydantic import BaseModel

from .config import (
    FromEnv,
    FromFile,
    FromValue,
    KeySettings,
    SecretEntry,
    SecretsSettings,
)
from .names import DISTRIBUTION, InvalidName, valid_name
from .redaction import Forms
from .urls import host_of, scope_origin, scope_origin_of
from .workspace import locks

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


class SecretKind:
    """One place secrets come from, registered in the `GROUP` entry-point group.

    A source's secrets are whole and the first match wins; an overlay applies
    over every source's secrets. `build` reads the kind's part of
    `SecretsSettings` and returns what it makes, which may be nothing. `config`
    is for a kind's own settings model, later.
    """

    kind: ClassVar[str]
    role: ClassVar[Literal["source", "overlay"]]
    order: ClassVar[int] = 100
    config: ClassVar[type[BaseModel] | None] = None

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
            raise InvalidName(
                f"{name!r} does not resolve to itself inside {self.root}"
            )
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


class ConfigKey:
    """One key defined by `secrets.entries`, owned the way a source owns a key,
    so the catalogue reads it and stamps it without knowing its type."""

    def __init__(self, overlay: ConfigEntries, ref: FromFile | FromEnv | FromValue):
        self.overlay = overlay
        self.ref = ref

    def value(self, name: str, key: str) -> str | None:
        return self.overlay.value(self.ref)

    def stamp(self, name: str) -> tuple:
        return self.overlay.stamp(self.ref)


class ConfigEntries(SecretKind):
    """`secrets.entries` from the config file: policy over collected secrets,
    and whole new ones.

    A key's value is read at the moment it is bound, like a directory's: an
    env reference reads the environment then, and a file reference reads the
    file then. Only presence is checked when the listing is built.

    It is an overlay: the catalogue applies it after its sources. Each key it
    defines is owned by a `ConfigKey`, an owner with `value(name, key)` and
    `stamp(name)` like any source.
    """

    kind = "config"
    role = "overlay"

    @classmethod
    def build(cls, settings: SecretsSettings, *, config_file: str | None) -> list[Any]:
        return [cls(settings.entries, config_file)] if settings.entries else []

    def __init__(
        self, entries: dict[str, SecretEntry], location: str | None, environ=None
    ):
        self.entries = dict(entries)
        self.location = location or "config"
        self._environ = environ  # None: os.environ, read at the moment of use

    def _env(self):
        return os.environ if self._environ is None else self._environ

    @staticmethod
    def describe(ref) -> dict:
        if isinstance(ref, FromEnv):
            return {"from": "env", "name": ref.env}
        if isinstance(ref, FromFile):
            return {"from": "file", "path": ref.file}
        return {"from": "value"}

    def unresolved(self, ref) -> str | None:
        if isinstance(ref, FromEnv):
            return None if self._env().get(ref.env) else f"env {ref.env} is not set"
        if isinstance(ref, FromFile):
            return None if Path(ref.file).is_file() else f"file {ref.file} is missing"
        return None

    @staticmethod
    def stamp(ref) -> tuple:
        """A `FromFile`'s identity, shaped like `FilesystemSource.stamp` (a tuple
        of tuples, so the two sort together), else `()`.

        An env reference and an inline value are fixed for the process's life,
        so they never rotate.
        """
        if not isinstance(ref, FromFile):
            return ()
        try:
            st = Path(ref.file).stat()
        except OSError:
            return ()
        return ((ref.file, st.st_ino, st.st_mtime_ns, st.st_size),)

    def value(self, ref) -> str | None:
        if isinstance(ref, FromEnv):
            return self._env().get(ref.env) or None
        if isinstance(ref, FromFile):
            try:
                return Path(ref.file).read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as exc:
                log.warning("could not read %s: %s", ref.file, type(exc).__name__)
                return None
        return ref.value.get_secret_value()

    def apply(self, entries: dict[str, dict], owners: dict[str, dict]) -> set[str]:
        """Merge `secrets.entries` into the collected secrets, in place.

        Returns the names whose leash this overlay declared.
        """
        from_config: set[str] = set()
        for name, conf in self.entries.items():
            base = entries.get(name)
            entry = dict(base) if base else {
                "name": name, "keys": [], "description": "", "allowed_urls": [],
                "restricted": False, "origins": [], "key_sources": {},
            }
            entry["origins"] = [
                *entry["origins"],
                {"source": "config", "location": self.location},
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
            for key, ref in sorted(conf.keys.items()):
                if not isinstance(ref, KeySettings):
                    key_owners[key] = ConfigKey(self, ref)
                    key_sources[key] = self.describe(ref)
                elif key not in key_owners:
                    unresolved.append({"key": key, "reason": NO_SUCH_KEY})
                    continue
                if not ref.masked:
                    key_sources[key] = {**key_sources[key], "masked": False}
                reason = self.unresolved(ref)
                if reason:
                    unresolved.append({"key": key, "reason": reason})
            entry["keys"] = sorted(key_owners)
            entry["key_sources"] = key_sources
            inline = sorted(
                k for k, ref in conf.keys.items() if isinstance(ref, FromValue)
            )
            if unresolved:
                entry["keys_unresolved"] = unresolved
            if inline:
                entry["inline_keys"] = inline
            entries[name] = entry
            owners[name] = key_owners
        return from_config


class Catalogue:
    """Every source, as one list of secrets.

    Sources are consulted in order and the first match wins, the way PATH
    resolves a command. The entry says which source and directory it came from.
    Overlays come after the sources and edit what they collected. An owner of a
    key is anything with `value(name, key)` and, optionally, `stamp(name)`.

    Filesystem secrets are visible to every workspace: a directory carries no
    labels to scope it by.
    """

    def __init__(self, sources: list[SecretSource], ttl: int = CACHE_SECONDS,
                 clock=time.monotonic, config: ConfigEntries | None = None,
                 overlays: Sequence[SecretOverlay] = ()):
        self.sources = list(sources)
        self._ttl = ttl
        self._clock = clock
        self.overlays: list[SecretOverlay] = [
            *overlays, *([config] if config is not None else [])
        ]
        self._cache: tuple[float, dict, dict, int] | None = None
        self._warned: set[str] = set()  # refused names already logged

    @property
    def config(self) -> ConfigEntries | None:
        """The `secrets.entries` overlay, for a caller that reaches into it."""
        return next((o for o in self.overlays if isinstance(o, ConfigEntries)), None)

    @staticmethod
    def _refusal(entry: dict, leash_from_config: bool) -> str | None:
        """Why a secret cannot be used for its leash, naming where to fix it."""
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

    def _snapshot(self) -> tuple[dict, dict, int]:
        """Every secret, the source of each of its keys, and the revision.

        The entries and the owners come from one read, so a bind checks the
        leash of the same secret whose value it returns. Owners are per key:
        `secrets.entries` can replace one key of a directory's secret and leave
        the others to the filesystem.

        The revision is a hash of the stamps of every usable secret's key files
        and of its leash, so it moves when a key is rotated or `allowed_urls`
        changes, at most every `CACHE_SECONDS`.
        """
        now = self._clock()
        if self._cache is not None and now < self._cache[0]:
            return self._cache[1], self._cache[2], self._cache[3]
        entries: dict[str, dict] = {}
        owners: dict[str, dict] = {}
        from_config: set[str] = set()  # leash declared by an overlay
        for source in self.sources:
            for name in source.names():
                if name in entries:
                    continue  # first match wins
                entry = source.entry(name)
                if entry is not None:
                    entries[name] = entry
                    owners[name] = dict.fromkeys(entry["keys"], source)
        for overlay in self.overlays:
            from_config |= overlay.apply(entries, owners)
        for name, entry in entries.items():
            refused = self._refusal(entry, name in from_config)
            if refused:
                entry["refused"] = refused
                if name not in self._warned:
                    self._warned.add(name)
                    log.warning("secret %s cannot be used: %s", name, refused)
        revision = hash((
            tuple(sorted(self._stamps(entries, owners))),
            tuple(self._leashes(entries)),
        ))
        self._cache = (now + self._ttl, entries, owners, revision)
        return entries, owners, revision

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

    def _entries(self) -> dict:
        return self._snapshot()[0]

    def listing(self, workspace: str = "") -> dict:
        """The catalogue, as a caller may see it. Names and keys, never values."""
        entries = self._entries()
        return {
            "count": len(entries),
            "workspace": workspace,
            "secrets": [entries[name] for name in sorted(entries)],
        }

    def entry(self, name: str) -> dict | None:
        return self._entries().get(name)

    def value(self, name: str, key: str) -> str | None:
        """One value, for the binding path. No surface reaches this.

        Read now, so a rotated password is the one typed. The snapshot fixes
        which secret and which owner, not what is inside it.
        """
        _, owners, _ = self._snapshot()
        owner = owners.get(name, {}).get(key)
        if owner is None:
            return None
        return owner.value(name, key)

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
        other origins.

        A stat-based hash computed with the listing, so it lags a rotation by at
        most `CACHE_SECONDS`. It carries no value.
        """
        return self._snapshot()[2]

    def _forms(self, wanted) -> Forms:
        """The forms of every usable secret `wanted(entry)` accepts, one read per key.

        A refused or unleashed secret is never read. A key that cannot be read
        adds nothing, and is logged by its exception's type alone: a value must
        not reach a log line, and a secret never read cannot have been typed.
        """
        forms = Forms()
        for name, entry in self._entries().items():
            if not _usable(entry) or not wanted(entry):
                continue
            for key in entry["keys"]:
                if not masked(entry, key):
                    continue
                try:
                    value = self.value(name, key)
                except Exception as exc:  # noqa: BLE001 - one key must not fail all
                    log.warning(
                        "could not read %s/%s: %s", name, key, type(exc).__name__
                    )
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
        if not isinstance(origin_, str) or not origin_:
            return Forms()
        return self._forms(lambda entry: origin_ in (entry.get("allowed_urls") or []))

    def leashed(self) -> Forms:
        """Every form of every usable secret: the unknown-origin fail-closed
        read. A refused secret has no scope and is never read."""
        return self._forms(lambda entry: True)


def kinds() -> list[type[SecretKind]]:
    """The registered kinds in the order they are applied: sources, then
    overlays, each by `order` and then name."""
    found = list(SECRET_KINDS.discover().values())
    for kind in found:
        if kind.role not in ROLES:
            raise TypeError(
                f"{GROUP}: {kind.kind!r} has role {kind.role!r}; "
                f"a kind is one of {', '.join(ROLES)}"
            )
    return sorted(found, key=lambda k: (ROLES.index(k.role), k.order, k.kind))


def from_settings(
    conf: SecretsSettings, config_file: str | None = None
) -> Catalogue | None:
    """The catalogue built from the registered kinds, or None when none of them
    made anything."""
    sources: list[Any] = []
    overlays: list[Any] = []
    for kind in kinds():
        made = kind.build(conf, config_file=config_file)
        (sources if kind.role == "source" else overlays).extend(made)
    if not sources and not overlays:
        log.info("secrets: off (set secrets.dirs or secrets.entries to enable them)")
        return None
    log.info("secrets: %s director%s, %s from config", len(conf.dirs),
              "y" if len(conf.dirs) == 1 else "ies", len(conf.entries))
    return Catalogue(sources, overlays=overlays)


# ---------------------------------------------------------------------------
# The surface: one read. No get-one, create, update or delete: an agent that
# could write a secret could write one whose _allowed_urls it chose.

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


def register(
    mcp, catalogue, token: str | None, prefix: str = "", configs=None
) -> None:
    """Serve the catalogue's endpoint. Its resource is
    `mcp.libraries.SecretLibrary`'s: secret:// is a library."""
    from starlette.responses import JSONResponse

    from . import errors, faults
    from .http import auth
    from .workspace.workspaces import Caller, values_of

    def listing(caller) -> dict:
        if catalogue is None:
            raise ValueError(OFF)
        return catalogue.listing(caller.name)

    @mcp.custom_route(f"{prefix}/secrets", methods=["GET"], name="secrets")
    async def secrets_route(request):
        if not auth.authorized(request, token):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            caller = Caller.from_request(*values_of(request))
            if configs is not None and caller.named:
                configs.check(caller.named)
            return JSONResponse(listing(caller))
        except Exception as exc:  # noqa: BLE001 - errors.py decides what it means
            return JSONResponse(
                {"error": faults.message(exc)}, status_code=errors.status_for(exc)
            )


# ---------------------------------------------------------------------------
# Binding: the one path that returns a value.

# Raised by the listing and by the bind, as different exception types.
OFF = (
    "secrets are not enabled on this server: it was started with no "
    "secrets.dirs and no secrets.entries, so there is nowhere to read them from"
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


def check(catalogue, reference, tool: str = "write") -> dict:
    """The catalogue entry a `secret` reference names, or refuse.

    Everything that needs no page: the reference's shape, the tool, the
    catalogue, the entry, the key, and the leash being usable at all. `bind`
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
    if catalogue is None:
        raise Refused(OFF)
    entry = catalogue.entry(name)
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
            entry.get("name") or "?", key,
        )
        raise Refused(f"the secret {name!r} cannot be used: {entry['refused']}")
    return entry


def bind(catalogue, reference, url: str | tuple[str, ...], tool: str = "write") -> str:
    """The value a `secret` reference names, or refuse.

    The only function in this package that returns a secret value, to the one
    surface about to type it into a field. Read fresh, so a rotated credential
    is the one typed; not cached, not logged, and not put in any result.

    ``url`` is the page the browser is on, read at the moment of the bind. In a
    frame it is the top page and then the frame's origin (`binding.receiving`),
    and each must be allowed, so the frame only tightens. A refusal names the
    first one that is not. A secret with no usable leash is refused before any
    page is considered (`check`).
    """
    entry = check(catalogue, reference, tool)
    name, key = reference["name"], reference["key"]

    # The audit lines name the secret as the catalogue resolved it, so nothing
    # they log comes from the request, and a scanner does not read a field of
    # the caller's `{"secret": ...}` as the secret itself.
    known = entry.get("name") or "?"
    known_key = next((k for k in entry["keys"] if k == key), "?")

    pages = (url,) if isinstance(url, str) else tuple(url)
    for here in pages:
        if catalogue.allows(name, here):
            continue
        log.warning(
            "REFUSED binding secret %s/%s on %s: not an allowed site",
            known, known_key, origin(here) or "an unknown page",
        )
        allowed = ", ".join(entry.get("allowed_urls") or [])
        raise Refused(
            f"the secret {name!r} may not be used on "
            f"{origin(here) or 'this page'}. It allows: "
            # A directory's `_allowed_urls` that does not parse, or a config
            # `allowed_urls: []`.
            + (allowed or "nowhere — its allowed_urls list is empty or does not parse")
        )

    value = catalogue.value(name, key)
    if value is None:
        reason = catalogue.unresolved(name, key)
        raise Refused(
            f"the secret {name!r} cannot read {key!r}: {reason}" if reason
            else f"the secret {name!r} has no readable value for {key!r}"
        )

    # The audit trail: what was used, where, by which action. Never `value`.
    log.info(
        "bound secret %s/%s on %s for %s",
        known, known_key, " in ".join(reversed([origin(p) for p in pages])), tool,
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
    result.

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
        with locks.driving(resolved):
            try:
                moved = workspaces.followed(name, resolved)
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
                begun = calls.begin(
                    name, resolved, browser=kind, tool="write", own=own
                )
                given, guarded = binding.bind_into(
                    kwargs,
                    catalogue,
                    lambda: binding.receiving(actions.page(resolved)),
                    "write",
                    binding.DIRECT,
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
                except faults.TabClosed as closed:
                    failure = closed
            if failure is not None:
                # A move the checks kept is said, or no call would say it.
                faults.note_moved(
                    failure, moved, tabs_after, ran=begun is not None
                )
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
            shown, carried = workspaces.scrubber.result(
                name, resolved, shown, origins
            )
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
