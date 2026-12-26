"""Temp secrets: values an admin types in, kept only in the store, for a while.

An operator gives an agent a credential for an afternoon without mounting a
directory or restarting: the admin API adds a temp secret to one workspace or
to every workspace (`global`), and it goes away after a stretch without use.
Our code never writes one to disk. The records live in the configured store
engine, as the workspace records do: process memory (`MemoryKeys`), lost on
restart, or Redis, through kubed-mcp's sync client, bound when serving starts.

Under ``P = <store_prefix>:secrets:``, with ``<scope>`` ``global`` or a
workspace's name:

- ``P temp:<scope>:<name>``: the record, JSON, expiring natively at
  ``max(created_at, used_at) + ttl``. Only a bind slides it (`used`);
- ``P temp-gen:<scope>``: a counter every add, delete and move bumps, which
  the catalogue reads as the scope's token;
- ``P temp-index:<scope>``: the scope's names, pruned lazily;
- ``P temp-scopes``: the workspaces that hold one.

With a key (`secrets.temp.key`), each value is sealed with AES-256-GCM, its
associated data the scope and name from the store key, the key's name and the
sorted leash, so a sealed record copied into another scope, renamed or given a
wider leash does not open and is refused (`UNSEALED`). A move to `global` opens
and seals each value again for its new scope.

No value is logged, listed, put in an error or kept past one read: `value`
reads the store live and opens the one key asked for.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import (
    SecretsSettings,
    TempKeyEnv,
    TempKeyFile,
    TempSettings,
    bare_origins,
    key_names,
)
from .names import valid_name
from .secrets import SecretKind, _shown, declared_origin

log = logging.getLogger(__name__)

# The TTL a temp secret may ask for, in seconds: an hour to 90 days, a day
# unless asked.
MIN_TTL = 3600
MAX_TTL = 7_776_000
DEFAULT_TTL = 86_400
CIPHER = "aes-256-gcm"
NONCE_BYTES = 12
KEY_BYTES = 32
GLOBAL = "global"
SOURCE = "temp"

FIELDS = ("name", "description", "keys", "allowed_urls", "ttl")

# A listing entry's `refused` when a sealed record will not open.
UNSEALED = (
    "its value cannot be decrypted with this server's key, so it cannot be "
    "used: delete it and add it again"
)

# `parse`'s refusals, in the order it checks: each names a field or a key,
# never a value.
NOT_AN_OBJECT = "a temp secret is a JSON object with name, keys and allowed_urls"
NOT_A_FIELD = (
    "`{field}` is not a field of a temp secret: it takes name, description, "
    "keys, allowed_urls and ttl"
)
NO_KEYS = "`keys` names no key: add at least one key and its value"
NO_VALUE = "key `{key}` has no value: each key's value is a non-empty string"
NO_SITES = (
    "`allowed_urls` names no site: list one origin per item, such as "
    "`https://app.example.com`"
)
BAD_TTL = "`ttl` is a whole number of seconds from 3600 (an hour) to 7776000 (90 days)"
BAD_DESCRIPTION = "`description` is text"

# `read_key`'s refusals: the source, never the content.
KEY_UNREADABLE = "secrets.temp.key: the file {path} cannot be read ({type})"
KEY_UNSET = "secrets.temp.key: env {name} is not set"
KEY_NOT_32 = "secrets.temp.key: the key in {where} is not base64 of 32 bytes"

UNBOUND = "the temp secrets' Redis client is bound when serving starts"


class MemoryKeys:
    """The part of redis-py's client `TempStore` uses, in process memory.

    The workspace `MemoryStore`'s rule: each key has an expiry stamp, and a
    lapsed key is absent and dropped when met. Values come back as bytes and a
    set's members are bytes, as redis-py's do; a set with no members is absent.
    One lock.
    """

    def __init__(self, clock=time.time):
        self._clock = clock
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def _live(self, name: str):
        held = self._data.get(name)
        if held is None:
            return None
        if self._clock() >= held[0]:
            del self._data[name]
            return None
        return held[1]

    def _until(self, ex) -> float:
        return math.inf if ex is None else self._clock() + ex

    @staticmethod
    def _bytes(value) -> bytes:
        return value if isinstance(value, bytes) else str(value).encode()

    def get(self, name: str) -> bytes | None:
        with self._lock:
            value = self._live(name)
        if isinstance(value, set):
            raise TypeError(f"{name} holds a set")
        return value

    def mget(self, names) -> list:
        return [self.get(name) for name in names]

    def set(self, name: str, value: str | bytes, ex=None, nx=False, xx=False):
        with self._lock:
            live = self._live(name) is not None
            if (nx and live) or (xx and not live):
                return None
            self._data[name] = (self._until(ex), self._bytes(value))
            return True

    def delete(self, *names: str) -> int:
        with self._lock:
            gone = [name for name in names if self._live(name) is not None]
            for name in gone:
                del self._data[name]
            return len(gone)

    def incr(self, name: str) -> int:
        with self._lock:
            held = self._data.get(name)
            value = self._live(name)
            count = int(value or 0) + 1
            # INCR keeps the key's expiry, as Redis does.
            until = held[0] if value is not None else math.inf
            self._data[name] = (until, str(count).encode())
            return count

    def expire(self, name: str, time) -> bool:
        with self._lock:
            value = self._live(name)
            if value is None:
                return False
            self._data[name] = (self._until(time), value)
            return True

    def sadd(self, name: str, *values) -> int:
        with self._lock:
            held = self._data.get(name)
            members = self._live(name)
            until = held[0] if members is not None else math.inf
            members = set(members or ())
            added = {self._bytes(v) for v in values} - members
            self._data[name] = (until, members | added)
            return len(added)

    def srem(self, name: str, *values) -> int:
        with self._lock:
            members = self._live(name)
            if not members:
                return 0
            gone = {self._bytes(v) for v in values} & members
            left = members - gone
            if left:
                self._data[name] = (self._data[name][0], left)
            else:
                del self._data[name]
            return len(gone)

    def smembers(self, name: str) -> set[bytes]:
        with self._lock:
            return set(self._live(name) or ())


@dataclass(frozen=True)
class NewTempSecret:
    """A temp secret as an admin gave it, checked by `parse`."""

    name: str
    description: str
    # Never in a repr: a repr finds its way into logs and tracebacks.
    keys: dict[str, str] = field(repr=False)
    allowed_urls: list[str]
    ttl: int


def parse(body: object) -> NewTempSecret:
    """An add's body, or a ValueError naming the field or the key, never a
    value. The leash is rebuilt as bare origins, de-duplicated and sorted."""
    if not isinstance(body, dict):
        raise ValueError(NOT_AN_OBJECT)
    extra = sorted(set(body) - set(FIELDS))
    if extra:
        raise ValueError(NOT_A_FIELD.format(field=extra[0]))
    name = valid_name(body.get("name"), "secret name")
    keys = body.get("keys")
    if not isinstance(keys, dict) or not keys:
        raise ValueError(NO_KEYS)
    key_names(keys)
    for key, value in keys.items():
        if not isinstance(value, str) or not value:
            raise ValueError(NO_VALUE.format(key=key))
        try:
            # A lone surrogate: sealing or typing it would raise an error
            # that quotes it.
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(NO_VALUE.format(key=key)) from None
    urls = body.get("allowed_urls")
    if (
        not isinstance(urls, list)
        or not urls
        or not all(isinstance(url, str) for url in urls)
    ):
        raise ValueError(NO_SITES)
    allowed = sorted(set(bare_origins(urls)))
    ttl = body.get("ttl", DEFAULT_TTL)
    if type(ttl) is not int or not MIN_TTL <= ttl <= MAX_TTL:
        raise ValueError(BAD_TTL)
    description = body.get("description", "")
    if not isinstance(description, str):
        raise ValueError(BAD_DESCRIPTION)
    return NewTempSecret(name, description, dict(keys), allowed, ttl)


def read_key(
    ref: TempKeyFile | TempKeyEnv | None, environ: Mapping[str, str]
) -> bytes | None:
    """The 32-byte key ``ref`` names, or None when none is set.

    A ValueError names the file or the variable, never what it holds, and
    chains nothing: a decode error's message can quote the content.
    """
    if ref is None:
        return None
    if isinstance(ref, TempKeyFile):
        where = f"file {ref.file}"
        try:
            text = Path(ref.file).read_text().strip()
        except UnicodeDecodeError:
            raise ValueError(KEY_NOT_32.format(where=where)) from None
        except OSError as exc:
            raise ValueError(
                KEY_UNREADABLE.format(path=ref.file, type=type(exc).__name__)
            ) from None
    else:
        where = f"env {ref.env}"
        text = environ.get(ref.env, "").strip()
        if not text:
            raise ValueError(KEY_UNSET.format(name=ref.env))
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(KEY_NOT_32.format(where=where)) from None
    if len(key) != KEY_BYTES:
        raise ValueError(KEY_NOT_32.format(where=where))
    return key


def _aad(scope: str, name: str, key: str, allowed_urls) -> bytes:
    """What a sealed value is bound to: compact JSON, so a key name holding a
    newline cannot absorb a leash line as a joined string would."""
    return json.dumps(
        [scope, name, key, sorted(allowed_urls)], separators=(",", ":")
    ).encode()


def _expires(record: dict) -> float:
    return max(record["created_at"], record.get("used_at", 0)) + record["ttl"]


def _record(raw) -> dict | None:
    """A stored record, or None when it is gone or is not one."""
    if raw is None:
        return None
    try:
        record = json.loads(raw)
        _expires(record)
    except (ValueError, KeyError, TypeError) as exc:
        log.warning("a temp secret's record does not parse: %s", type(exc).__name__)
        return None
    return record if isinstance(record.get("keys"), dict) else None


def _text(raw) -> str:
    return raw.decode() if isinstance(raw, bytes) else str(raw)


class TempStore:
    """The temp secrets' records, generations and indexes, and the cipher.

    One per server, shared by both temp kinds. Every store error propagates:
    an answer read from a store that failed would read as no secret.
    """

    def __init__(
        self,
        client=None,
        *,
        engine: Literal["memory", "redis"],
        prefix: str,
        key: bytes | None = None,
        redis_auth: bool = False,
        clock=time.time,
    ):
        self._client = client
        self.engine = engine
        self._prefix = prefix
        self._key = key
        self._redis_auth = redis_auth
        self._clock = clock
        # The server's `store.retain`, called for each workspace a write or a
        # use touches. A no-op until the server sets it.
        self.retained: Callable[[str], None] = lambda scope: None
        # Per scope: how many expiries the token has stepped past, and the
        # soonest expiry the last build of its entries saw.
        self._epochs: dict[str, int] = {}
        self._soonest: dict[str, float] = {}
        self._lock = threading.Lock()

    def bind(self, client) -> None:
        """Give the store its connected client, once serving starts."""
        self._client = client

    @property
    def bound(self) -> bool:
        return self._client is not None

    @property
    def client(self):
        if self._client is None:
            raise RuntimeError(UNBOUND)
        return self._client

    @property
    def encrypted(self) -> bool:
        return self._key is not None

    def flag(self) -> dict:
        """What the admin listings say of the store, for the plaintext warning."""
        return {
            "engine": self.engine,
            "encrypted": self.encrypted,
            "warn_plaintext": (
                self.engine == "redis" and not self.encrypted and not self._redis_auth
            ),
        }

    # ---- keys ---------------------------------------------------------------

    def _record_key(self, scope: str, name: str) -> str:
        return f"{self._prefix}temp:{scope}:{name}"

    def _gen_key(self, scope: str) -> str:
        return f"{self._prefix}temp-gen:{scope}"

    def _index_key(self, scope: str) -> str:
        return f"{self._prefix}temp-index:{scope}"

    @property
    def _scopes_key(self) -> str:
        return f"{self._prefix}temp-scopes"

    # ---- the cipher ---------------------------------------------------------

    def _seal(self, scope: str, name: str, key: str, value: str, allowed) -> dict:
        nonce = os.urandom(NONCE_BYTES)
        sealed = AESGCM(self._key).encrypt(
            nonce, value.encode(), _aad(scope, name, key, allowed)
        )
        return {
            "nonce": base64.b64encode(nonce).decode(),
            "ct": base64.b64encode(sealed).decode(),
        }

    def _open(self, scope: str, name: str, record: dict, key: str) -> str | None:
        """One key's value, or None when it is not there or will not open."""
        held = record["keys"].get(key)
        if not isinstance(held, dict):
            return None
        if record.get("cipher") != CIPHER:
            plain = held.get("plain")
            return plain if isinstance(plain, str) else None
        if self._key is None:
            return None
        try:
            return (
                AESGCM(self._key)
                .decrypt(
                    base64.b64decode(held["nonce"]),
                    base64.b64decode(held["ct"]),
                    _aad(scope, name, key, record.get("allowed_urls") or []),
                )
                .decode()
            )
        except (InvalidTag, ValueError, KeyError, TypeError):
            return None

    def _read(self, raw) -> dict | None:
        """A stored record that is still live. One the store keeps a second past
        its own expiry (a moved record's `EX` rounds up) is gone too; the store
        expires it, so it is not deleted here."""
        record = _record(raw)
        if record is None or _expires(record) <= self._clock():
            return None
        return record

    # ---- writes -------------------------------------------------------------

    def _indexed(self, scope: str, name: str) -> None:
        """Index ``name`` in ``scope``, bump its generation, and give each key
        `MAX_TTL`, so none outlives the scope's last record by longer."""
        client = self.client
        index = self._index_key(scope)
        client.sadd(index, name)
        client.expire(index, MAX_TTL)
        if scope != GLOBAL:
            client.sadd(self._scopes_key, scope)
            client.expire(self._scopes_key, MAX_TTL)
        self._bump(scope)

    def _bump(self, scope: str) -> None:
        gen = self._gen_key(scope)
        self.client.incr(gen)
        self.client.expire(gen, MAX_TTL)

    def _retain(self, scope: str) -> None:
        if scope == GLOBAL:
            return
        try:
            self.retained(scope)
        except Exception as exc:  # noqa: BLE001 - the write is done; the keep is best effort
            log.warning(
                "temp secrets could not retain workspace %s: %s",
                scope,
                type(exc).__name__,
            )

    def add(self, scope: str, new: NewTempSecret) -> bool:
        """Keep ``new`` in ``scope``; False when the scope already holds its name."""
        client = self.client
        sealed = self._key is not None
        keys = {
            k: (
                self._seal(scope, new.name, k, v, new.allowed_urls)
                if sealed
                else {"plain": v}
            )
            for k, v in new.keys.items()
        }
        record = {
            "name": new.name,
            "description": new.description,
            "allowed_urls": sorted(new.allowed_urls),
            "ttl": new.ttl,
            "created_at": self._clock(),
            "version": uuid.uuid4().hex,
            **({"cipher": CIPHER} if sealed else {}),
            "keys": keys,
        }
        landed = client.set(
            self._record_key(scope, new.name), json.dumps(record), ex=new.ttl, nx=True
        )
        if not landed:
            return False
        self._indexed(scope, new.name)
        log.info("temp secret %s %s in %s", new.name, "added", scope)
        self._retain(scope)
        return True

    def delete(self, scope: str, name: str) -> bool:
        """Remove ``name`` from ``scope``; whether there was one."""
        client = self.client
        if not client.delete(self._record_key(scope, name)):
            return False
        client.srem(self._index_key(scope), name)
        self._bump(scope)
        log.info("temp secret %s %s in %s", name, "deleted", scope)
        self._retain(scope)
        return True

    def move(
        self, scope: str, name: str, to: str
    ) -> Literal["moved", "absent", "taken", "unsealed"]:
        """Move ``name`` from ``scope`` to ``to``, keeping its leash, version
        and time left. A sealed record is opened and sealed again for ``to``;
        one that will not open stays where it is."""
        client = self.client
        raw = client.get(self._record_key(scope, name))
        record = _record(raw)
        if record is None:
            return "absent"
        left = math.ceil(_expires(record) - self._clock())
        if left <= 0:
            return "absent"
        if record.get("cipher") == CIPHER:
            if not record["keys"]:
                return "unsealed"
            allowed = record.get("allowed_urls") or []
            keys = {}
            for key in sorted(record["keys"]):
                value = self._open(scope, name, record, key)
                if value is None:
                    return "unsealed"
                keys[key] = self._seal(to, name, key, value, allowed)
                del value
            raw = json.dumps({**record, "keys": keys})
        landed = client.set(self._record_key(to, name), raw, ex=left, nx=True)
        if not landed:
            return "taken"
        self._indexed(to, name)
        log.info("temp secret %s %s in %s", name, f"moved to {to}", scope)
        self._retain(to)
        self.delete(scope, name)
        return "moved"

    def used(self, scope: str, name: str) -> None:
        """A bind used ``name``: its expiry starts again. Moves no token."""
        client = self.client
        key = self._record_key(scope, name)
        # The GET and the SET XX are two commands: a delete and a re-add landing
        # between them lets this old record overwrite the new one. Accepted: the
        # window is narrow, the admin controls its timing, and nothing the store
        # holds would make a transaction worth it.
        record = self._read(client.get(key))
        if record is None:
            return
        record["used_at"] = self._clock()
        if client.set(key, json.dumps(record), ex=record["ttl"], xx=True):
            # A use is a write: the scope's index, generation and list live on,
            # but the generation is not bumped, so no token moves.
            client.expire(self._index_key(scope), MAX_TTL)
            client.expire(self._gen_key(scope), MAX_TTL)
            if scope != GLOBAL:
                client.expire(self._scopes_key, MAX_TTL)
            self._retain(scope)

    # ---- reads --------------------------------------------------------------

    def _live(self, scope: str) -> dict[str, dict]:
        """The scope's records by name, pruning names whose record is gone."""
        client = self.client
        index = self._index_key(scope)
        names = sorted(_text(m) for m in client.smembers(index))
        if not names:
            return {}
        raws = client.mget([self._record_key(scope, n) for n in names])
        records, gone = {}, []
        for name, raw in zip(names, raws, strict=True):
            record = self._read(raw)
            if record is None:
                gone.append(name)
            else:
                records[name] = record
        if gone:
            client.srem(index, *gone)
            # An admin may have re-added a pruned name after the MGET, when its
            # SADD was a no-op: index back any that are live now.
            again = client.mget([self._record_key(scope, n) for n in gone])
            back = [n for n, raw in zip(gone, again, strict=True) if self._read(raw)]
            if back:
                client.sadd(index, *back)
                client.expire(index, MAX_TTL)
        return records

    def names(self, scope: str) -> list[str]:
        if not self.bound:
            return []
        return sorted(self._live(scope))

    def entry(self, scope: str, name: str) -> dict | None:
        """What may be published about one temp secret. Never a value."""
        record = self._read(self.client.get(self._record_key(scope, name)))
        if record is None:
            return None
        expires = _expires(record)
        with self._lock:
            self._soonest[scope] = min(self._soonest.get(scope, math.inf), expires)
        keys = sorted(record["keys"])
        allowed, rejected = [], []
        for line in record.get("allowed_urls") or []:
            parsed = declared_origin(line) if isinstance(line, str) else None
            if parsed:
                allowed.append(parsed)
            else:
                rejected.append(_shown(line if isinstance(line, str) else ""))
        sealed = record.get("cipher") == CIPHER
        entry = {
            "name": name,
            "keys": keys,
            "description": record.get("description") or "",
            "allowed_urls": allowed,
            "restricted": True,
            "origins": [{"source": SOURCE, "location": scope}],
            "key_sources": {k: {"from": SOURCE} for k in keys},
            "temp": True,
            "ttl": record["ttl"],
            "expires_at": math.ceil(expires),
            "encrypted": sealed,
        }
        if rejected:
            entry["allowed_urls_rejected"] = rejected
        # A whole entry is refused, so one key is opened to check, and its
        # plaintext dropped at once.
        if sealed and (not keys or self._open(scope, name, record, keys[0]) is None):
            entry["refused"] = UNSEALED
            log.info("temp secret %s %s in %s", name, "refused", scope)
        return entry

    def value(self, scope: str, name: str, key: str) -> str | None:
        """One value, read now; None when the secret is gone or will not open."""
        record = self._read(self.client.get(self._record_key(scope, name)))
        if record is None:
            return None
        return self._open(scope, name, record, key)

    def stamp(self, scope: str, name: str) -> tuple:
        record = self._read(self.client.get(self._record_key(scope, name)))
        return () if record is None else (record.get("version"),)

    def token(self, scope: str) -> Hashable:
        """The scope's generation and expiry epoch: one GET. An add, a delete or
        a move moves the generation; the first call after the soonest expiry
        the last build saw steps the epoch, once."""
        if not self.bound:
            return ("unbound",)
        gen = self.client.get(self._gen_key(scope))
        now = self._clock()
        with self._lock:
            if now >= self._soonest.get(scope, math.inf):
                self._epochs[scope] = self._epochs.get(scope, 0) + 1
                del self._soonest[scope]
            return (gen, self._epochs.get(scope, 0))

    def held(self, scope: str) -> tuple[int, float | None]:
        """How many live records ``scope`` holds, refused ones included, and the
        latest expiry among them, or ``(0, None)``."""
        records = self._live(scope)
        if not records:
            return 0, None
        return len(records), max(_expires(r) for r in records.values())

    def scopes(self) -> list[str]:
        """The workspaces holding a live temp secret, pruning the rest."""
        client = self.client
        held, gone = [], []
        for scope in sorted(_text(m) for m in client.smembers(self._scopes_key)):
            (held if self.held(scope)[0] else gone).append(scope)
        if gone:
            client.srem(self._scopes_key, *gone)
            # A scope that took a write since its check is listed again.
            back = [s for s in gone if self.held(s)[0]]
            if back:
                client.sadd(self._scopes_key, *back)
                client.expire(self._scopes_key, MAX_TTL)
                held = sorted(held + back)
        return held


class TempSecrets(SecretKind):
    """The `global` temp secrets: a global source over the server's store.

    It comes after the directories (`order`), and a name one of them or
    `secrets.entries` holds is listed refused rather than dropped
    (`shadowed_listed`). Its token is the store's for `global`, so an add, a
    delete, a move or an expiry is seen at the next view.
    """

    kind = "temp"
    role = "source"
    scope = "global"
    order = 200
    config = TempSettings
    shadowed_listed = True
    wants = ("temp",)

    @classmethod
    def build(
        cls,
        settings: SecretsSettings,
        *,
        config_file: str | None,
        configs=None,
        temp: TempStore | None = None,
    ) -> list[Any]:
        return [cls(temp)] if temp is not None else []

    def __init__(self, temp: TempStore):
        self.temp = temp

    def names(self) -> list[str]:
        return self.temp.names(GLOBAL)

    def entry(self, name: str) -> dict | None:
        return self.temp.entry(GLOBAL, name)

    def value(self, name: str, key: str) -> str | None:
        return self.temp.value(GLOBAL, name, key)

    def stamp(self, name: str) -> tuple:
        return self.temp.stamp(GLOBAL, name)

    def token(self) -> Hashable:
        return self.temp.token(GLOBAL)

    def used(self, name: str, key: str) -> None:
        self.temp.used(GLOBAL, name)


class WorkspaceTempSecrets(SecretKind):
    """One workspace's temp secrets: a workspace source over the server's store.

    A workspace named `global` holds none: that scope is the global kind's.
    """

    kind = "temp-workspace"
    role = "source"
    scope = "workspace"
    order = 200
    shadowed_listed = True
    wants = ("temp",)

    @classmethod
    def build(
        cls,
        settings: SecretsSettings,
        *,
        config_file: str | None,
        configs=None,
        temp: TempStore | None = None,
    ) -> list[Any]:
        return [cls(temp)] if temp is not None else []

    def __init__(self, temp: TempStore):
        self.temp = temp

    def names(self, workspace: str) -> list[str]:
        return [] if workspace == GLOBAL else self.temp.names(workspace)

    def entry(self, workspace: str, name: str) -> dict | None:
        return self.temp.entry(workspace, name)

    def value(self, workspace: str, name: str, key: str) -> str | None:
        return self.temp.value(workspace, name, key)

    def stamp(self, workspace: str, name: str) -> tuple:
        return self.temp.stamp(workspace, name)

    def token(self, workspace: str) -> Hashable:
        return self.temp.token(workspace)

    def used(self, workspace: str, name: str, key: str) -> None:
        self.temp.used(workspace, name)

    def workspaces(self) -> list[str]:
        """The workspaces holding a live temp secret; none before the store is
        bound, as `names` has none."""
        return self.temp.scopes() if self.temp.bound else []


def from_settings(
    conf: TempSettings,
    *,
    engine: str,
    prefix: str,
    redis_auth: bool,
    environ: Mapping[str, str],
) -> TempStore:
    """The server's store: in memory now for `memory`, unbound for `redis`.
    A bad key raises `read_key`'s ValueError."""
    key = read_key(conf.key, environ)
    client = MemoryKeys() if engine == "memory" else None
    return TempStore(
        client, engine=engine, prefix=prefix, key=key, redis_auth=redis_auth
    )
