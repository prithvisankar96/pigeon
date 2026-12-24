"""Drive the real pipeline with synthetic prices.

Simulated SKUs have codes starting SIM- and `is_simulated` set. They appear only in the dashboard's
Simulated view, and their alerts and reports say so.
"""
from __future__ import annotations

import argparse
import heapq
import logging
import random
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app import evidence
from app.adapters.base import CONCLUSIVE
from app.adapters.mock import MockAdapter
from app.alerts.base import ConsoleChannel
from app.alerts.service import AlertService, channels_from_env
from app.config import Settings, get_settings
from app.db.models import (
    Alert, DropCandidate, Episode, EpisodeParticipant, Listing, Location, Observation, PriceEvent,
    ScrapeRun, Sku,
)
from app.detection.episodes import close_stale
from app.pipeline import Pipeline
from app.seed import seed_locations, seed_platforms, upsert_sku
from app.timeutil import UTC, ist_day_start, utcnow
from sim.world import World, scenario_names

log = logging.getLogger(__name__)
RECHECK = timedelta(minutes=4)


def seed_world(s: Session, world: World) -> tuple[Sku, list[tuple[Listing, list[Location]]]]:
    code = f"SIM-{world.name.upper().replace('_', '-')}"
    sku = upsert_sku(
        s, sku_code=code, name=world.spec["sku"]["name"], category=world.spec["sku"].get("category"),
        mrp=world.spec["sku"]["mrp"], is_simulated=True,
        listings={p: (f"{code}-{p}", f"https://example.invalid/{p}/{code}") for p in world.platforms})
    s.commit()
    default = s.scalar(select(Location).where(Location.is_marketplace_default))
    per_city: dict[str, Location] = {}
    for loc in s.scalars(select(Location).where(Location.active).order_by(Location.id)):
        per_city.setdefault(loc.city, loc)
    quick = [loc for city, loc in per_city.items() if world.cities is None or city in world.cities]
    targets = []
    for listing in s.scalars(select(Listing).where(Listing.sku_id == sku.id, Listing.active)):
        targets.append((listing, [default] if listing.platform.kind == "marketplace" else quick))
    return sku, targets


def wipe(s: Session, sku_code: str | None = None, store: evidence.EvidenceStore | None = None) -> int:
    """Delete simulated history, for one SKU or all. Live data is never touched."""
    skus = select(Sku.id).where(Sku.is_simulated)
    if sku_code:
        skus = skus.where(Sku.sku_code == sku_code)
    listings = select(Listing.id).where(Listing.sku_id.in_(skus))
    episodes = select(Episode.id).where(Episode.sku_id.in_(skus))
    events = select(PriceEvent.id).where(PriceEvent.listing_id.in_(listings))
    if store:
        refs = [r for pair in s.execute(select(Observation.raw_ref, Observation.screenshot_ref).where(
            Observation.listing_id.in_(listings))) for r in pair if r]
        store.delete(refs)
    s.execute(delete(Alert).where(Alert.kind.in_(("drop", "follower")), Alert.ref_id.in_(events)))
    s.execute(delete(EpisodeParticipant).where(EpisodeParticipant.episode_id.in_(episodes)))
    s.execute(delete(DropCandidate).where(DropCandidate.listing_id.in_(listings)))
    s.execute(update(PriceEvent).where(PriceEvent.listing_id.in_(listings)).values(episode_id=None))
    s.execute(delete(PriceEvent).where(PriceEvent.listing_id.in_(listings)))
    s.execute(delete(Episode).where(Episode.sku_id.in_(skus)))
    removed = s.execute(delete(Observation).where(Observation.listing_id.in_(listings))).rowcount
    if sku_code is None:
        s.execute(delete(Alert).where(Alert.payload["simulated"].as_boolean().is_(True)))
        s.execute(delete(ScrapeRun).where(ScrapeRun.is_simulated))
        s.execute(update(Listing).where(Listing.sku_id.in_(skus)).values(active=False))
        s.execute(update(Sku).where(Sku.is_simulated).values(active=False))
    s.commit()
    return removed


def simulate(s: Session, name: str, days: float = 3, *, day_one: datetime | None = None,
             settings: Settings | None = None, store: evidence.EvidenceStore | None = None,
             channels=None, tick_seconds: float = 0, health: bool = False) -> Sku:
    """Run one scenario from 09:00 IST on day one. Every reading goes through the live pipeline."""
    settings = settings or get_settings()
    store = store or evidence.get_store()
    now_real = utcnow()
    day_one = day_one or ist_day_start(now_real) - timedelta(days=int(days))
    world = World.load(name, day_one)
    seed_platforms(s)
    seed_locations(s)
    sku, targets = seed_world(s, world)
    wipe(s, sku.sku_code, store)

    clock = {"now": world.day_one + timedelta(hours=9)}
    end = min(clock["now"] + timedelta(days=days), now_real)
    alerts = AlertService(s, settings, channels if channels is not None else [ConsoleChannel()], simulated=True)
    pipeline = Pipeline(s, settings, store, alerts, rng=random.Random(1))
    adapters = {p: MockAdapter(p, world, lambda: clock["now"]) for p in world.platforms}

    # Heap of (time, order, job). Scheduled rounds and rechecks share one virtual clock.
    queue: list[tuple[datetime, int, tuple]] = []
    order = 0

    def push(at: datetime, job: tuple) -> None:
        nonlocal order
        order += 1
        heapq.heappush(queue, (at, order, job))

    for listing, _ in targets:
        push(clock["now"], ("round", listing.platform_code))
    by_platform = {listing.platform_code: (listing, locs) for listing, locs in targets}

    def check(listing: Listing, loc: Location, run: ScrapeRun | None, is_recheck: bool = False) -> None:
        now = clock["now"].astimezone(UTC)
        adapter = adapters[listing.platform_code]
        out = pipeline.ingest(listing, loc, adapter.check(listing, loc), now, is_recheck=is_recheck,
                              run_id=run.id if run else None)
        if run:
            run.attempted += 1
            run.succeeded += out.observation.status in CONCLUSIVE
            run.failed += out.observation.status not in CONCLUSIVE
            run.blocked += out.observation.status == "blocked"
        if out.wants_screenshot:
            pipeline.attach_screenshot(out.observation, adapter.picture(listing, loc))
        if out.detection.candidate:
            push(clock["now"] + RECHECK, ("recheck", listing, loc))

    last_wait = clock["now"]
    while queue:
        at, _, job = heapq.heappop(queue)
        if at > end:
            break
        if tick_seconds and at - last_wait >= timedelta(minutes=10):
            time.sleep(tick_seconds)
            last_wait = at
        clock["now"] = at
        if job[0] == "recheck":
            check(job[1], job[2], None, is_recheck=True)
        else:
            listing, locs = by_platform[job[1]]
            run = ScrapeRun(platform_code=job[1], started_at=at, attempted=0, succeeded=0, failed=0,
                            blocked=0, is_simulated=True)
            s.add(run)
            s.flush()
            for loc in locs:
                check(listing, loc, run)
            run.finished_at = at
            push(at + timedelta(minutes=settings.platforms[job[1]].interval_minutes), job)
            alerts.flush(at)
            if health:
                alerts.check_health(at)
            close_stale(s, at, settings, simulated=True)
    alerts.flush(end + timedelta(hours=1))
    s.commit()
    return sku


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", help=f"one of: {', '.join(scenario_names())}, or all")
    parser.add_argument("--days", type=float, default=3)
    parser.add_argument("--fast", action="store_true", help="no waiting: 3 days run in under a minute")
    parser.add_argument("--tick-seconds", type=float, default=1.0,
                        help="without --fast, real seconds per 10 simulated minutes")
    parser.add_argument("--slack", action="store_true", help="send alerts to the real channels, tagged [SIMULATED]")
    parser.add_argument("--clear", action="store_true", help="delete simulated data and stop")
    args = parser.parse_args()

    from app.db.session import session_scope
    with session_scope() as s:
        if args.clear:
            print(f"Deleted {wipe(s, store=evidence.get_store())} simulated observations.")
            return
        names = scenario_names() if args.scenario == "all" else [args.scenario]
        for name in names:
            started = time.monotonic()
            sku = simulate(s, name, args.days, tick_seconds=0 if args.fast else args.tick_seconds,
                           channels=channels_from_env() if args.slack else None)
            n = len(s.scalars(select(Observation.id).join(Listing).where(Listing.sku_id == sku.id)).all())
            print(f"{name}: {n} observations in {time.monotonic() - started:.0f}s ({sku.sku_code})")


if __name__ == "__main__":
    main()
