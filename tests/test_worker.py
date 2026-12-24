"""The live worker's loop, with a scripted adapter in place of a website."""
import asyncio
import dataclasses
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import CheckResult
from app.checker import check
from app.db.models import DropCandidate, Listing, Observation, PriceEvent, ScrapeRun
from app.scheduler import Worker, offsets
from app.seed import seed_locations, seed_platforms, upsert_sku

PNG = b"\x89PNG fake"


class Provider:
    name = "scripted"

    def __init__(self):
        self.resets = 0

    async def reset(self, platform, location):
        self.resets += 1


class Scripted:
    """Answers each check with the next price or status in the script; the last one repeats."""

    def __init__(self, platform, script):
        self.platform, self.script, self.provider, self.calls = platform, list(script), Provider(), 0

    async def fetch(self, listing, location):
        self.calls += 1
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return CheckResult(status=step)
        return CheckResult(status="ok", selling_price=Decimal(step), mrp=Decimal(2495), in_stock=True, title="Pigeon", raw="<html>")

    async def screenshot(self, listing, location):
        return PNG


@pytest.fixture
def fast(settings):
    return dataclasses.replace(settings, fetch={**settings.fetch, "backoff_seconds": 0, "max_retries": 3},
                               detection={**settings.detection, "recheck_after_minutes": [0, 0.001]})


@pytest.fixture
def worker(s, engine, fast, store, channel):
    seed_platforms(s)
    seed_locations(s)
    upsert_sku(s, sku_code="W1", name="Pigeon kettle", mrp=2495, listings={"amazon": ("A1", "https://example.invalid/a")})
    upsert_sku(s, sku_code="SIM-X", name="Pigeon sim", mrp=2495, is_simulated=True,
               listings={"amazon": ("A2", "https://example.invalid/b")})
    s.commit()

    def make(script):
        return Worker(fast, adapters={"amazon": Scripted("amazon", script)}, store=store, channels=[channel],
                      session_factory=lambda: Session(engine, expire_on_commit=False))
    return make


async def rounds(worker, n, platform="amazon"):
    for _ in range(n):
        await worker.run_platform(platform, window_seconds=0)
        while worker.tasks:
            await asyncio.gather(*list(worker.tasks))
            await asyncio.sleep(0)  # let finished tasks leave the set


def test_a_live_drop_is_rechecked_screenshotted_and_alerted(worker, s, channel, store):
    asyncio.run(rounds(worker([1499, 1299, 1299]), 2))
    event = s.scalars(select(PriceEvent)).one()
    assert (event.kind, event.new_price) == ("drop", 1299)
    assert store.get(event.screenshot_ref) == PNG and event.raw_ref
    assert [o.is_recheck for o in s.scalars(select(Observation).order_by(Observation.id))] == [False, False, True]
    assert len(channel.sent) == 1 and channel.sent[0].startswith("Price drop: Pigeon kettle on Amazon")


def test_a_reverted_price_sends_nothing(worker, s, channel):
    asyncio.run(rounds(worker([1499, 1299, 1499]), 2))
    assert s.scalars(select(PriceEvent)).all() == [] and channel.sent == []


def test_failed_rechecks_leave_the_candidate_for_the_next_round(worker, s, channel):
    # The recheck gives up after 3 attempts of 4 tries each; the next scheduled check settles it.
    asyncio.run(rounds(worker([1499, 1299, *["blocked"] * 12, 1299]), 3))
    assert s.scalars(select(DropCandidate)).one().attempts == 3
    assert s.scalars(select(PriceEvent)).one().kind == "drop" and len(channel.sent) == 1


def test_rechecks_survive_a_restart(worker, s, channel):
    async def first_life():
        w = worker([1499, 1299])
        w.settings.detection["recheck_after_minutes"][:] = [1, 1]
        await w.run_platform("amazon", window_seconds=0)
        await w.run_platform("amazon", window_seconds=0)
        for task in list(w.tasks):
            task.cancel()
        w.settings.detection["recheck_after_minutes"][:] = [0, 0.001]
    asyncio.run(first_life())
    waiting = s.scalars(select(DropCandidate)).one()
    assert waiting.state == "pending"
    waiting.recheck_due_at = waiting.candidate.observed_at
    s.commit()

    async def second_life():
        w = worker([1299])
        await w.resume()
        await asyncio.gather(*list(w.tasks))
    asyncio.run(second_life())
    assert s.scalars(select(PriceEvent)).one().kind == "drop"


def test_round_is_counted_and_skips_simulated_listings(worker, s):
    asyncio.run(rounds(worker(["blocked"]), 1))
    run = s.scalars(select(ScrapeRun)).one()
    assert (run.attempted, run.succeeded, run.failed, run.blocked) == (1, 0, 1, 1) and run.finished_at
    assert s.scalars(select(Observation)).one().status == "blocked"


def test_retry_policy(fast, s, worker):
    worker([1])
    listing = s.scalars(select(Listing)).first()

    def run(script):
        adapter = Scripted("amazon", script)
        location = type("L", (), {"pincode": "560034"})()
        return adapter, asyncio.run(check(adapter, listing, location, fast.fetch))
    adapter, result = run(["blocked", "timeout", 999])
    assert (result.status, adapter.calls, adapter.provider.resets) == ("ok", 3, 2)
    adapter, result = run(["blocked"])
    assert (result.status, adapter.calls) == ("blocked", 4)
    adapter, result = run(["not_found"])
    assert adapter.calls == 1
    adapter, result = run([RuntimeError("boom")])
    assert result.status == "parse_error"


def test_checks_are_spread_over_the_window():
    starts = offsets(20, 600, 20)
    assert len(starts) == 20 and starts == sorted(starts) and starts[0] >= 0 and starts[-1] < 600
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert min(gaps) > 10 and max(gaps) < 40


def test_a_round_needs_few_database_connections(s, fast, engine, store, channel):
    """200 slow checks in flight must not each hold a connection."""
    from sqlalchemy import create_engine
    from app.db.models import Location
    seed_platforms(s)
    seed_locations(s)
    for i in range(20):
        upsert_sku(s, sku_code=f"Z{i}", name="Pigeon", mrp=2495, listings={"zepto": (f"z{i}", "https://example.invalid")})
    s.commit()
    assert len(s.scalars(select(Location)).all()) == 10

    class Slow(Scripted):
        async def fetch(self, listing, location):
            await asyncio.sleep(0.01)
            return await super().fetch(listing, location)

    small = create_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=2)
    worker = Worker(fast, adapters={"zepto": Slow("zepto", [999])}, store=store, channels=[channel],
                    session_factory=lambda: Session(small, expire_on_commit=False))
    asyncio.run(rounds(worker, 1, "zepto"))
    small.dispose()
    assert s.scalars(select(ScrapeRun)).one().succeeded == 200
