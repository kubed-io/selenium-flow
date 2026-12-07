"""`waited` keeps a waiting call alive with kubed-mcp's `heartbeat`, and a failed
report is one WARNING by the exception's type."""

from __future__ import annotations

import logging

import anyio
import pytest

from kubed.selenium_flow.mcp import progress, waiting

pytestmark = pytest.mark.unit


class Ctx:
    def __init__(self, background=False, fails=False):
        self.is_background_task = background
        self.fails = fails
        self.reports = []

    async def report_progress(self, progress, total=None, message=None):
        if self.fails:
            raise RuntimeError("https://u:pw@example.com/secret")
        self.reports.append((progress, total, message))


async def _value(cap):
    return cap


@pytest.fixture(autouse=True)
def _short_heartbeat(monkeypatch):
    monkeypatch.setattr(progress, "HEARTBEAT", 0.05)


async def test_waited_reports_at_once_and_on_every_beat():
    ctx = Ctx()

    async def work(cap):
        assert ctx.reports, "no report before the work began"
        await anyio.sleep(0.22)
        return cap

    assert await waiting.waited(ctx, work, cap=90, message=lambda: "waiting") == 90
    values = [v for v, _, _ in ctx.reports]
    assert len(values) >= 4 and values == sorted(values) and len(set(values)) == len(values)
    assert {t for _, t, _ in ctx.reports} == {90} and {m for *_, m in ctx.reports} == {"waiting"}


async def test_in_a_task_there_is_no_cap_and_no_total():
    ctx = Ctx(background=True)
    assert await waiting.waited(ctx, lambda cap: _value(cap), cap=90, message=lambda: "w") is None
    assert {t for _, t, _ in ctx.reports} == {None}


async def test_the_work_s_exception_comes_out_unwrapped():
    async def work(cap):
        raise ValueError("no")

    with pytest.raises(ValueError, match=r"^no$"):
        await waiting.waited(Ctx(), work, cap=90, message=lambda: "w")


async def test_cancelling_the_wait_cancels_the_work():
    cancelled = anyio.Event()

    async def work(cap):
        try:
            await anyio.sleep(10)
        except anyio.get_cancelled_exc_class():
            cancelled.set()
            raise

    with anyio.move_on_after(0.1):
        await waiting.waited(Ctx(), work, cap=90, message=lambda: "w")
    assert cancelled.is_set()


async def test_with_no_context_nothing_is_reported():
    assert await waiting.waited(None, lambda cap: _value(cap), cap=90, message=lambda: "w") == 90


async def test_a_failed_report_warns_once_by_type(caplog):
    async def work(cap):
        await anyio.sleep(0.22)
        return "done"

    with caplog.at_level(logging.DEBUG):
        assert await waiting.waited(Ctx(fails=True), work, cap=90, message=lambda: "w") == "done"
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "RuntimeError" in warned[0].getMessage()
    assert sum(r.getMessage().count("example.com") for r in caplog.records) == 0
