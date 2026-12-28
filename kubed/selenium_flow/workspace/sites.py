"""The sites a workspace may visit: the verdict on one URL (WS-100, WS-101).

A value built from the workspace's `sites.allow` and `sites.block`, so one
config read judges every URL of a call. With neither list set it reads no URL.
The lists bound the pages a tab shows, not what a page loads (WS-100).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ..faults import SiteRefused
from ..flows.places import Site, site_matches
from ..urls import UrlSite, site_of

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

    def refusal(self, url: str) -> SiteRefused | None:
        """The refusal of ``url``, or None when it may be opened.

        Raises WS-102's ValueError, with a list set, for an http(s) URL whose
        host or port cannot be read."""
        if self.allow is None and self.block is None:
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


SitesRule.EVERYWHERE = SitesRule(None, None)


def _listed(entries: tuple[Site, ...], site: UrlSite) -> bool:
    return any(_matches(entry, site) for entry in entries)


def _matches(entry: Site, site: UrlSite) -> bool:
    """FLOW-20's match, but a wildcard never matches a host with an empty label,
    which is no subdomain (a fullwidth dot can make one). It never matches an
    address either: a wildcard whose host ends in a number is an address, and
    WS-99 refuses it before any rule holds it."""
    if entry.wildcard and "" in site.host.split("."):
        return False
    return site_matches(entry, site.host, site.port)
