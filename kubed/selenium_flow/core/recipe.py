"""The road every browser action takes.

Check what it was asked, reattach to the session's browser (putting it on
``url`` first when one was named and it is somewhere else), wait for the element
it acts on, act, and report where the page ended up. An action is its own
argument checks plus a body for `Recipe.run`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, NamedTuple

from selenium.common.exceptions import (
    StaleElementReferenceException,
    UnexpectedAlertPresentException,
    WebDriverException,
)

from .. import faults
from ..urls import allowed_navigation
from ..workspace import locks
from . import browser, cancel
from .coerce import as_int

# Under the name it has always logged as: operators filter by logger name.
log = logging.getLogger("kubed.selenium_flow.core.actions")

# How long a locator waits for its element: the default on both surfaces, and
# the fallback for an unreadable value.
WAIT_TIMEOUT = 30

# A native dialog is open or it is not; there is nothing to load.
DIALOG_TIMEOUT = 10

# What the element has to be before the body gets it: present for anything that
# only reads, clickable for anything that acts. Shown is the pointer target that
# is not pressed (hover, scroll_to, drag's `to`): the first displayed match,
# else the first.
PRESENCE = "presence"
CLICKABLE = "clickable"
SHOWN = "shown"


@contextmanager
def node_answering():
    """Say so when the browser's Grid node stops answering mid-call.

    The hub's text quotes the node's address and the Grid's session id, which
    no result or log line may carry, so it becomes `faults.NodeLost` and is
    dropped with its context. Every road to a browser takes this.
    """
    try:
        yield
    except WebDriverException as exc:
        if not faults.lost(exc):
            raise
        raise faults.NodeLost() from None


class At(NamedTuple):
    """What a body is handed: the browser, and what the recipe found in it."""

    driver: Any
    # What the wait found, or None for a recipe that does not wait.
    element: Any
    # The selector as the (strategy, value) pair Selenium wants, or None.
    target: tuple[str, str] | None
    # `wait_timeout`, read: for a body that waits for something else itself.
    timeout: int
    # Reads where the page is. See `Recipe.run` for when a body calls it.
    state: Callable[[], dict]
    # Which match the wait settled on, or None for a recipe that does not wait.
    found: browser.Found | None = None


@contextmanager
def _dialog_blocks():
    """A dialog already open makes the driver refuse the call outright: nothing
    was done, so it is a failure, not a success carrying page state. The
    dialog's text is the page's and stays out of the message, which is logged."""
    try:
        yield
    except UnexpectedAlertPresentException:
        raise ValueError(
            "a dialog is open and blocked this call; nothing was done: "
            "read and answer it with dialog"
        ) from None


class Recipe:
    """One action's road: validate, reconnect, wait, body, page state.

    ``reconnect(session_id, url, look=)`` reattaches to the session's browser
    and, when ``url`` is given, puts it there unless it is already there
    (``Actions._at``, the seam tests reattach through). It calls
    ``look(driver)`` once reattached and before it moves anything, so the page
    state can tell a same-document navigation the call made (`browser.landed`);
    a seam that never calls it only goes without that wait. ``wait`` is
    ``PRESENCE``, ``CLICKABLE``, ``SHOWN`` or None. ``retry_stale`` finds the
    element and runs the body once more when the page replaced the element
    between the two. ``navigable(url)`` refuses a ``url`` the caller may not
    open: the scheme check, and the host's own (`Actions._navigable`).
    ``readable(url)`` is called each time the page state is read, and raises
    when nothing read from that page may be returned.
    """

    __slots__ = ("navigable", "readable", "reconnect", "retry_stale", "wait")

    def __init__(
        self,
        reconnect,
        wait=None,
        retry_stale=False,
        navigable=allowed_navigation,
        readable=None,
    ):
        if wait not in (None, PRESENCE, CLICKABLE, SHOWN):
            raise ValueError(f"unknown wait {wait!r}")
        if retry_stale and wait is None:
            # The retry re-runs the wait; without one it would reuse the dead
            # reference and fail the same way twice.
            raise ValueError("a stale retry finds the element again: it needs a wait")
        self.reconnect = reconnect
        self.wait = wait
        self.retry_stale = retry_stale
        self.navigable = navigable
        self.readable = readable

    def run(
        self,
        session_id: str,
        body: Callable[[At], dict],
        *,
        url=None,
        selector=None,
        wait_timeout=WAIT_TIMEOUT,
    ) -> dict:
        """The body's fields, then where the page ended up.

        The selector and the ``url`` are checked before the browser is touched.
        A recipe that waits always needs a selector; one that does not resolves
        whatever selector it was given, for a body that waits on its own terms.

        The page state (`browser.landed`) is read once. A body that has to know
        where the page is before it can answer (an assertion's failure names
        the page) reads it through ``at.state`` as its last act, and that
        reading is the one reported; otherwise the recipe reads it after the
        body.

        From the reconnect to that page state the session's browser is this
        call's alone (`workspace.locks`). A host (`Workspaces.act`, a flow step,
        a bound write) already holds it and takes it again for free; called on
        its own, the checks above are made before it waits.
        """
        target = browser.locator(selector) if self.wait or selector else None
        timeout = as_int(wait_timeout, WAIT_TIMEOUT)
        if url:
            self.navigable(url)

        reached: list = []  # the driver, once reattached
        before: list[dict | None] = []

        def look(found_driver):
            reached.append(found_driver)
            before.append(browser.document(found_driver))

        with (
            locks.driving(session_id),
            node_answering(),
            _dialog_blocks(),
            self._no_refused_text(reached),
        ):
            driver = self.reconnect(session_id, url, look=look)
            seen = before[0] if before else None

            read: list[dict] = []

            def state() -> dict:
                landed = browser.landed(driver, seen)
                if self.readable is not None:
                    self.readable(landed.get("url"))
                read.append(landed)
                return landed

            chosen: list[browser.Found | None] = []

            def attempt() -> dict:
                found = None
                if self.wait == CLICKABLE:
                    found = browser.wait_for_clickable(driver, target, timeout)
                elif self.wait == SHOWN:
                    found = browser.wait_for_shown(driver, target, timeout)
                elif self.wait == PRESENCE:
                    found = browser.Found(
                        browser.wait_for_element(driver, target, timeout), 0, 1
                    )
                chosen.append(found)
                element = found.element if found else None
                return body(At(driver, element, target, timeout, state, found))

            if self.retry_stale:
                fields = self._once_more_if_stale(attempt)
            else:
                fields = attempt()
            found = chosen[-1] if chosen else None
            return {
                **fields,
                **(found.fields() if found else {}),
                **(read[-1] if read else state()),
            }

    @contextmanager
    def _no_refused_text(self, reached: list):
        """A failure on a page the lists refuse is `faults.SiteUnread`: a
        driver's error, and a wait's, quote the page's URL. ``reached`` holds
        the driver once there is one."""
        failure = None
        try:
            yield
        except cancel.Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - re-raised or replaced below
            failure = exc
        if failure is None:
            return
        # Outside the `except`, so a replacement carries nothing of it.
        refusal = self._refused_page(reached)
        if refusal is None:
            raise failure
        # By type: its text can quote the page.
        log.debug(
            "a call failed on a page off the sites lists: %s", type(failure).__name__
        )
        raise refusal from None

    def _refused_page(self, reached: list) -> faults.SiteUnread | None:
        """The refusal of the page the browser is on, or None."""
        if self.readable is None or not reached:
            return None
        try:
            url = reached[0].current_url
        except Exception:  # noqa: BLE001 - a page that cannot be read is not judged
            return None
        try:
            self.readable(url)
        except faults.SiteUnread as unread:
            return unread
        return None

    @staticmethod
    def _once_more_if_stale(attempt):
        """Find the element and act on it, once more if it goes stale first.

        A page that repaints replaces the element between the wait and the act.
        The wait is part of the retry, since the act alone would reuse the dead
        reference, and the whole body is retried, pointer move included. Once,
        because a page that replaces an element faster than it can be acted on
        is a real finding a loop would bury.
        """
        try:
            return attempt()
        except StaleElementReferenceException:
            log.info("element went stale before it could be used; finding it again")
            return attempt()
