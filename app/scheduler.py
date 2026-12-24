"""The worker: scheduled checks, rechecks, alerts, reports and housekeeping in one process."""
from __future__ import annotations

import asyncio
import logging
import random
import signal
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app import evidence
from app.adapters.base import CONCLUSIVE
from app.adapters.factory import build_adapters
from app.alerts.service import AlertService, channels_from_env
from app.checker import check
from app.config import Settings, get_settings
from app.db.models import DropCandidate, Listing, Location, Observation, ScrapeRun, Sku
from app.db.session import new_session
from app.detection.episodes import close_stale
from app.pipeline import Pipeline, purge_raw
from app.providers.base import ScreenshotUnsupported
from app.timeutil import IST, utcnow

log = logging.getLogger(__name__)
SPREAD = 0.85  # finish starting checks before the window ends, so slow ones don't spill over


def offsets(count: int, window_seconds: float, jitter_pct: float, rng=random) -> list[float]:
    """Start times spread evenly over the window, each moved by up to ±jitter% of the spacing."""
    if count == 0:
        return []
    step = window_seconds * SPREAD / count
    return [max(0.0, (i + rng.uniform(-jitter_pct, jitter_pct) / 100) * step) for i in range(count)]


class Worker:
    def __init__(self, settings: Settings | None = None, platforms: list[str] | None = None,
                 adapters=None, session_factory=new_session, store=None, channels=None):
        self.settings = settings or get_settings()
        if adapters is None:
            self.adapters, self.providers = build_adapters(self.settings, platforms)
        else:
            self.adapters, self.providers = adapters, []
        self.new_session = session_factory
        self.store = store or evidence.get_store()
        self.channels = channels or channels_from_env()
        self.slots = {c: asyncio.Semaphore(self.settings.platforms[c].concurrency) for c in self.adapters}
        self.tasks: set[asyncio.Task] = set()

    def _pipeline(self, s) -> Pipeline:
        return Pipeline(s, self.settings, self.store, AlertService(s, self.settings, self.channels))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("background task failed", exc_info=task.exception())

    # --- checks -----------------------------------------------------------------------------

    def targets(self, s, platform: str) -> list[tuple[Listing, Location]]:
        listings = s.scalars(select(Listing).join(Sku).where(
            Listing.platform_code == platform, Listing.active, Sku.active, Sku.is_simulated.is_(False))
            .order_by(Listing.id)).all()
        query = select(Location).where(Location.active).order_by(Location.id)
        if not self.settings.platforms[platform].is_quick_commerce:
            query = query.where(Location.is_marketplace_default)
        locations = s.scalars(query).all()
        # Pincode by pincode: consecutive checks reuse the same browser context.
        return [(listing, loc) for loc in locations for listing in listings]

    async def run_platform(self, platform: str, window_seconds: float | None = None) -> int | None:
        """One round over every listing on a platform. Returns the scrape_runs ID."""
        cfg = self.settings.platforms[platform]
        window = cfg.interval_minutes * 60 if window_seconds is None else window_seconds
        with self.new_session() as s:
            targets = self.targets(s, platform)
            if not targets:
                return None
            run = ScrapeRun(platform_code=platform, started_at=utcnow(), attempted=0, succeeded=0, failed=0, blocked=0)
            s.add(run)
            s.commit()
            run_id = run.id
        starts = offsets(len(targets), window, self.settings.fetch["jitter_pct"])

        async def one(delay, listing, location):
            await asyncio.sleep(delay)
            return await self.check_one(listing.id, location.id, run_id=run_id)

        results = await asyncio.gather(*(one(d, *t) for d, t in zip(starts, targets)), return_exceptions=True)
        statuses = []
        for result in results:
            if isinstance(result, BaseException):
                log.error("check crashed", exc_info=result)
                statuses.append("crashed")
            else:
                statuses.append(result)
        with self.new_session() as s:
            run = s.get(ScrapeRun, run_id)
            run.finished_at = utcnow()
            run.attempted = len(statuses)
            run.succeeded = sum(x in CONCLUSIVE for x in statuses)
            run.failed = run.attempted - run.succeeded
            run.blocked = statuses.count("blocked")
            s.commit()
            log.info("%s round: %d/%d succeeded, %d blocked", platform, run.succeeded, run.attempted, run.blocked)
            AlertService(s, self.settings, self.channels).check_health(utcnow())
        return run_id

    async def check_one(self, listing_id: int, location_id: int, *, run_id: int | None = None,
                        is_recheck: bool = False) -> str:
        # Never hold a database connection while waiting on a website: a full round has far more
        # checks in flight than the pool has connections.
        with self.new_session() as s:
            listing, location = s.get(Listing, listing_id), s.get(Location, location_id)
        platform = listing.platform_code
        async with self.slots[platform]:
            result = await check(self.adapters[platform], listing, location, self.settings.fetch)
        with self.new_session() as s:
            out = self._pipeline(s).ingest(s.merge(listing, load=False), s.merge(location, load=False), result,
                                           utcnow(), is_recheck=is_recheck, run_id=run_id)
            candidate = out.detection.candidate
            if candidate:
                log.info("possible %s: %s on %s at %s, rechecking", candidate.kind, listing.sku.name,
                         platform, out.observation.selling_price)
                self._spawn(self.recheck(candidate.id))
            if out.wants_screenshot:
                self._spawn(self.take_screenshot(out.observation.id))
            if out.closed_episode:
                self._spawn(self.build_pack(out.closed_episode.id))
            return out.observation.status

    async def recheck(self, candidate_id: int) -> None:
        """Check again in 3 to 5 minutes. If the recheck itself fails, try again; after the last
        attempt the next scheduled check settles it."""
        for _ in range(self.settings.detection["recheck_max_attempts"]):
            with self.new_session() as s:
                candidate = s.get(DropCandidate, candidate_id)
                if candidate is None or candidate.state != "pending":
                    return
                wait = (candidate.recheck_due_at - utcnow()).total_seconds()
                listing_id, location_id = candidate.listing_id, candidate.location_id
            await asyncio.sleep(max(0, wait))
            with self.new_session() as s:
                candidate = s.get(DropCandidate, candidate_id)
                if candidate.state != "pending":  # a scheduled check got there first
                    return
                candidate.attempts += 1
                candidate.recheck_due_at = utcnow() + timedelta(
                    minutes=random.uniform(*self.settings.detection["recheck_after_minutes"]))
                s.commit()
            await self.check_one(listing_id, location_id, is_recheck=True)

    async def take_screenshot(self, obs_id: int) -> None:
        with self.new_session() as s:
            obs = s.get(Observation, obs_id)
            listing, location = s.get(Listing, obs.listing_id), s.get(Location, obs.location_id)
        adapter = self.adapters[listing.platform_code]
        for attempt in range(2):
            try:
                async with self.slots[listing.platform_code]:
                    png = await asyncio.wait_for(adapter.screenshot(listing, location), 90)
            except ScreenshotUnsupported as exc:
                log.warning("no screenshot for observation %s: %s", obs_id, exc)
                return
            except Exception as exc:
                log.warning("screenshot attempt %d for observation %s failed: %s",
                            attempt + 1, obs_id, type(exc).__name__)
                continue
            with self.new_session() as s:
                self._pipeline(s).attach_screenshot(s.get(Observation, obs_id), png)
            return

    # --- housekeeping -----------------------------------------------------------------------

    async def tick(self) -> None:
        """Every minute: release waiting alerts and close finished price wars."""
        now = utcnow()
        with self.new_session() as s:
            await asyncio.to_thread(AlertService(s, self.settings, self.channels).flush, now)
            closed = [e.id for e in close_stale(s, now, self.settings)]
            s.commit()
        for episode_id in closed:
            self._spawn(self.build_pack(episode_id))

    async def build_pack(self, episode_id: int) -> None:
        from app.reports.evidence_pack import build_and_store

        def work():
            with self.new_session() as s:
                build_and_store(s, episode_id, self.settings, self.store)
        await asyncio.to_thread(work)
        log.info("evidence pack ready for episode %s", episode_id)

    async def weekly_report(self) -> None:
        from app.reports.weekly import send_weekly

        def work():
            with self.new_session() as s:
                return send_weekly(s, self.settings, AlertService(s, self.settings, self.channels))
        log.info("weekly report: %s", await asyncio.to_thread(work))

    async def purge(self) -> None:
        with self.new_session() as s:
            n = purge_raw(s, self.store, utcnow(), self.settings.evidence["raw_retention_days"])
        log.info("removed %d raw payloads past retention", n)

    # --- lifecycle --------------------------------------------------------------------------

    def schedule(self) -> AsyncIOScheduler:
        # max_instances=2: a round that overruns must not cost the next one its slot.
        sched = AsyncIOScheduler(timezone=IST, job_defaults={"coalesce": True, "max_instances": 2,
                                                              "misfire_grace_time": 120})
        now = datetime.now(IST)
        for platform in self.adapters:
            sched.add_job(self.run_platform, "interval", args=[platform], id=platform, next_run_time=now,
                          minutes=self.settings.platforms[platform].interval_minutes)
        sched.add_job(self.tick, "interval", minutes=1, id="tick", max_instances=1)
        sched.add_job(self.weekly_report, CronTrigger.from_crontab(
            self.settings.reports["weekly_cron"], timezone=IST), id="weekly", misfire_grace_time=3600)
        sched.add_job(self.purge, "cron", hour=3, minute=20, id="purge", misfire_grace_time=3600)
        return sched

    async def resume(self) -> None:
        """Pick up rechecks that were waiting when the worker last stopped."""
        with self.new_session() as s:
            waiting = s.scalars(select(DropCandidate).join(Listing, Listing.id == DropCandidate.listing_id)
                                .join(Sku).where(DropCandidate.state == "pending", Sku.is_simulated.is_(False),
                                                 Listing.platform_code.in_(list(self.adapters)))).all()
        for candidate in waiting:
            self._spawn(self.recheck(candidate.id))

    async def run_forever(self, stop_after_seconds: float | None = None) -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        sched = self.schedule()
        await self.resume()
        sched.start()
        log.info("worker started: %s", ", ".join(self.adapters))
        try:
            await asyncio.wait_for(stop.wait(), stop_after_seconds)
        except asyncio.TimeoutError:
            pass
        sched.shutdown(wait=False)
        for task in list(self.tasks):
            task.cancel()
        for provider in self.providers:
            await provider.close()


async def smoke_check(platforms: list[str] | None = None, sku_code: str | None = None,
                      screenshots: bool = False) -> bool:
    """One live check per platform. Prints what was read and stores nothing."""
    from app.timeutil import fmt_inr
    settings = get_settings()
    with new_session() as s:
        jobs = []
        for platform in platforms or settings.platforms:
            query = select(Listing).join(Sku).where(Listing.platform_code == platform, Listing.active,
                                                    Sku.is_simulated.is_(False)).order_by(Listing.id)
            if sku_code:
                query = query.where(Sku.sku_code == sku_code)
            jobs.append((platform, s.scalars(query).first()))
        location = s.scalar(select(Location).where(Location.is_marketplace_default))
        adapters, providers = build_adapters(settings, [p for p, listing in jobs if listing])

        async def one(platform, listing):
            started = asyncio.get_running_loop().time()
            result = await check(adapters[platform], listing, location, {**settings.fetch, "max_retries": 1})
            took = asyncio.get_running_loop().time() - started
            shot = ""
            if screenshots and result.status == "ok":
                try:
                    png = await adapters[platform].screenshot(listing, location)
                    path = evidence.ROOT / "out" / f"check_{platform}.png"
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(png)
                    shot = f"\n  screenshot  {path} ({len(png) // 1024} KB)"
                except Exception as exc:
                    shot = f"\n  screenshot  failed: {type(exc).__name__}"
            return result, took, shot

        results = await asyncio.gather(*(one(p, x) for p, x in jobs if x))
        for provider in providers:
            await provider.close()
    good, answers = True, iter(results)
    for platform, listing in jobs:
        if listing is None:
            print(f"{platform}: no listing in config/skus.csv, skipped\n")
            continue
        r, took, shot = next(answers)
        good &= r.status in CONCLUSIVE
        print(f"{platform}: {r.status} in {took:.1f}s at {location.pincode}" + (f"  [{r.note}]" if r.note else ""))
        print(f"  sku         {listing.sku.sku_code}\n  title       {r.title}\n  price       {fmt_inr(r.selling_price)}"
              f"   MRP {fmt_inr(r.mrp)}\n  in stock    {r.in_stock}   seller {r.seller}\n  offer       {r.offer_text}{shot}\n")
    return good
