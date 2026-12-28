"""The sites a workspace may visit: the verdict on one URL (WS-100, WS-101).

A value built from the workspace's `sites.allow` and `sites.block`, so one
config read judges every URL of a call. With neither list set it reads no URL.
The lists bound the pages a tab shows, not what a page loads (WS-100).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import ClassVar

from ..faults import SiteRefused
from ..flows.places import Site, site_covers, site_matches, sites_overlap
from ..urls import UrlSite, site_of
from .store import refused_with

# WS-102's 400: the fix is the caller's, so it ends with no config_url.
UNREADABLE = (
    "this URL's host or port cannot be read, so the sites this workspace may "
    "visit cannot allow it: check the URL"
)


@dataclass(frozen=True)
class SitesRule:
    """The parsed lists, each None when unset, and where an admin edits them."""

    allow: tuple[Site, ...] | None
    block: tuple[Site, ...] | None
    config_url: str | None = None

    EVERYWHERE: ClassVar[SitesRule]

    @property
    def bounds(self) -> bool:
        """Whether either list is set."""
        return self.allow is not None or self.block is not None

    def refusal(self, url: str) -> SiteRefused | None:
        """The refusal of ``url``, or None when it may be opened.

        Raises WS-102's ValueError, with a list set, for an http(s) URL whose
        host or port cannot be read."""
        if not self.bounds:
            return None
        try:
            site = site_of(url)
        except ValueError:
            raise ValueError(UNREADABLE) from None
        if site is None:
            return None
        if self.block is not None and _listed(self.block, site):
            return SiteRefused(site.shown, "block", self.config_url)
        if self.allow is not None and not _listed(self.allow, site):
            return SiteRefused(site.shown, "allow", self.config_url)
        return None

    def reaches(self, site: Site) -> bool:
        """Whether the lists let any of ``site`` be visited (FLOW-60).

        A block counts only when one entry of it covers all of ``site``: one
        that removes part of ``site`` leaves it reachable, even when that part
        is all an allow entry lets through."""
        if self.block is not None and any(site_covers(e, site) for e in self.block):
            return False
        return self.allow is None or any(sites_overlap(e, site) for e in self.allow)


SitesRule.EVERYWHERE = SitesRule(None, None)


class Refusals:
    """The refused sites waiting for their workspace's next record write, in
    this process only, since a refusal adds no write of its own (WS-106). Safe
    across threads. What is handed out is oldest first, as `refused_with` takes
    it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._waiting: dict[str, list] = {}

    def note(self, workspace: str, refused: SiteRefused) -> None:
        entry = {
            "site": refused.site,
            "list": refused.kept_by,
            "count": 1,
            "at": time.time(),
        }
        with self._lock:
            held = self._waiting.get(workspace, [])
            self._waiting[workspace] = refused_with(held, [entry])

    def take(self, workspace: str) -> list:
        with self._lock:
            return self._waiting.pop(workspace, [])[::-1]

    def back(self, workspace: str, entries: list) -> None:
        """Put ``entries``, taken and not written, behind any noted since."""
        if not entries:
            return
        with self._lock:
            since = self._waiting.get(workspace, [])[::-1]
            older = refused_with([], entries)
            self._waiting[workspace] = refused_with(older, since)

    def waiting(self, workspace: str) -> list:
        with self._lock:
            return self._waiting.get(workspace, [])[::-1]


def _listed(entries: tuple[Site, ...], site: UrlSite) -> bool:
    return any(site_matches(entry, site.host, site.port) for entry in entries)
