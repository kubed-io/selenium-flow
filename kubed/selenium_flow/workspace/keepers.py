"""What keeps a workspace, and how long its record lasts because of it.

A keeper answers, for a workspace name, whether something of the workspace's
own holds it (a config, saved flows, files, a temporary secret) and how much
(WS-93). `Keepers` asks them all, and gives a record its lifetime from the
answers (WS-94): for ever when something keeps it with no end, until the
latest end when every keep has one, else the store's ``ttl``.

Imports only the standard library and `..names`, so the stores that ask it
depend on no protocol layer.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable
from typing import TYPE_CHECKING, NamedTuple, Protocol

from ..names import FILES_DIR, GLOBAL_WORKSPACE, InvalidName

if TYPE_CHECKING:
    from ..flows.store import FileStore, FlowStore
    from .config import Configs

log = logging.getLogger(__name__)


class Keep(NamedTuple):
    """One thing keeping a workspace: its ``kind``, how many of it there are,
    and the time it stops keeping (None for ever)."""

    kind: str
    count: int
    until: float | None = None


class Keeper(Protocol):
    kind: str

    def __call__(self, name: str) -> Keep | None:
        """What this keeper holds ``name`` for, or None when nothing."""
        ...


class Keepers:
    """The keepers of a workspace, asked together."""

    def __init__(self, keepers: Iterable[Keeper] = ()):
        self._keepers: list[Keeper] = list(keepers)

    def add(self, keeper: Keeper) -> None:
        self._keepers.append(keeper)

    def keeps(self, name: str) -> list[Keep]:
        """Every keep of ``name``, in the keepers' order. The shared library is
        never asked. A keeper that cannot say keeps for ever: deleting a
        workspace on a failed read would lose its files."""
        if name == GLOBAL_WORKSPACE:
            return []
        found = []
        for keeper in self._keepers:
            try:
                keep = keeper(name)
            except InvalidName:
                # A name that cannot be a folder holds nothing.
                continue
            except Exception as exc:  # noqa: BLE001 - any failure keeps
                log.warning(
                    "workspace %s: its %s keeper failed: %s",
                    name, keeper.kind, type(exc).__name__,
                )
                keep = Keep(keeper.kind, 0, None)
            if keep is not None:
                found.append(keep)
        return found

    def lifetime(self, name: str, ttl: int, now: float) -> int | None:
        """Seconds a record of ``name`` lasts from ``now``, None for no
        expiry. An ``until`` already past gives ``ttl``."""
        untils = []
        for keep in self.keeps(name):
            if keep.until is None:
                return None
            untils.append(keep.until)
        if not untils:
            return ttl
        return max(ttl, math.ceil(max(untils) - now))


class ConfigKeeper:
    """A workspace with a config is kept."""

    kind = "config"

    def __init__(self, configs: Configs):
        self._configs = configs

    def __call__(self, name: str) -> Keep | None:
        return Keep(self.kind, 1) if self._configs.kept(name) else None


class FlowsKeeper:
    """A workspace with saved flows is kept."""

    kind = "flows"

    def __init__(self, flows: FlowStore):
        self._flows = flows

    def __call__(self, name: str) -> Keep | None:
        count = len(self._flows.names(name))
        return Keep(self.kind, count) if count else None


class FilesKeeper:
    """A workspace with files is kept."""

    kind = "files"

    def __init__(self, files: FileStore):
        self._files = files

    def __call__(self, name: str) -> Keep | None:
        count = len(self._files.files(name, FILES_DIR))
        return Keep(self.kind, count) if count else None
