"""The single path from a check result to a stored, analysed observation.

The live worker, the simulator and the tests all go through `ingest`.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import evidence
from app.adapters.base import CheckResult
from app.alerts.service import AlertService
from app.config import Settings
from app.db.models import DropCandidate, Episode, Listing, Location, Observation, PriceEvent
from app.detection.drops import Detection, baseline_for, detect, pending_for, within_pct
from app.detection.episodes import attach_drop
from app.timeutil import ist_day_start

log = logging.getLogger(__name__)


@dataclass
class Ingested:
    observation: Observation
    detection: Detection
    episode: Episode | None = None
    closed_episode: Episode | None = None
    wants_screenshot: bool = False


def sanity_check(result: CheckResult, listing: Listing, baseline: Observation | None, cfg: dict,
                 pending: DropCandidate | None = None) -> str:
    """The status to store, after the PRD's sanity rules."""
    if result.status not in ("ok", "out_of_stock"):
        return result.status
    keyword = (listing.sku.title_keyword or "").lower()
    if result.title and keyword and keyword not in result.title.lower():
        return "listing_mismatch"
    if result.status == "out_of_stock":
        return result.status
    if result.selling_price is None or result.selling_price <= 0:
        return "parse_error"
    mrp = result.mrp or listing.sku.mrp
    if mrp and result.selling_price > mrp * Decimal(str(cfg["max_price_vs_mrp"])):
        return "suspect"
    # A person may have accepted a big move already (`accept_suspect`); its recheck must get through.
    accepted = pending is not None and within_pct(
        result.selling_price, pending.candidate.selling_price, cfg["recheck_tolerance_pct"])
    if baseline is not None and not accepted:
        move = abs(result.selling_price - baseline.selling_price) * 100
        if move > baseline.selling_price * Decimal(str(cfg["suspect_change_pct"])):
            return "suspect"
    return "ok"


def _snapshot(obs: Observation) -> tuple:
    return obs.status, obs.selling_price, obs.in_stock, obs.seller


class Pipeline:
    def __init__(self, session: Session, settings: Settings, store: evidence.EvidenceStore,
                 alerts: AlertService, rng: random.Random | None = None):
        self.s = session
        self.settings = settings
        self.store = store
        self.alerts = alerts
        self.rng = rng or random.Random()

    def ingest(self, listing: Listing, location: Location, result: CheckResult, observed_at: datetime,
               *, is_recheck: bool = False, run_id: int | None = None) -> Ingested:
        s = self.s
        baseline = baseline_for(s, listing.id, location.id, observed_at)
        status = sanity_check(result, listing, baseline, self.settings.detection,
                              pending_for(s, listing.id, location.id))
        obs = Observation(
            listing_id=listing.id, location_id=location.id, observed_at=observed_at, status=status,
            selling_price=result.selling_price, mrp=result.mrp, in_stock=result.in_stock,
            seller=result.seller, offer_text=result.offer_text, title=result.title,
            provider=result.provider, is_recheck=is_recheck, scrape_run_id=run_id,
        )
        previous = s.scalar(select(Observation).where(
            Observation.listing_id == listing.id, Observation.location_id == location.id)
            .order_by(Observation.observed_at.desc(), Observation.id.desc()).limit(1))
        s.add(obs)
        s.flush()

        daily = self._first_ok_today(obs)
        if result.raw and (daily or previous is None or _snapshot(previous) != _snapshot(obs)):
            try:
                obs.raw_ref = evidence.save_raw(self.store, obs.id, result.raw, result.raw_ext)
            except Exception:  # losing one payload must not lose the price reading
                log.exception("could not store raw payload for observation %s", obs.id)

        detection = detect(s, obs, listing, self.settings, self.rng)
        out = Ingested(obs, detection)
        # The daily screenshot is the "before" picture if a drop follows.
        out.wants_screenshot = status == "ok" and (
            daily or bool(detection.candidate and detection.candidate.kind == "drop"))

        event = detection.confirmed
        if event is not None and event.kind == "drop":
            out.episode, out.closed_episode = attach_drop(s, event, self.settings)
            self.alerts.drop_confirmed(event, out.episode, observed_at)
        s.commit()
        return out

    def _first_ok_today(self, obs: Observation) -> bool:
        if obs.status != "ok":
            return False
        return self.s.scalar(select(Observation.id).where(
            Observation.listing_id == obs.listing_id, Observation.location_id == obs.location_id,
            Observation.status == "ok", Observation.id != obs.id,
            Observation.observed_at >= ist_day_start(obs.observed_at),
            Observation.observed_at <= obs.observed_at).limit(1)) is None

    def attach_screenshot(self, obs: Observation, png: bytes) -> None:
        obs.screenshot_ref = evidence.save_screenshot(self.store, obs.id, png)
        # The recheck may already have confirmed the drop while the screenshot was taken.
        event = self.s.scalar(select(PriceEvent).where(
            PriceEvent.listing_id == obs.listing_id, PriceEvent.location_id == obs.location_id,
            PriceEvent.kind == "drop", PriceEvent.first_seen_new_at == obs.observed_at))
        if event:
            event.screenshot_ref = obs.screenshot_ref
        self.s.commit()

    def accept_suspect(self, obs_id: int) -> Ingested:
        """A person confirms a suspect price is real. It then goes through detection as usual."""
        obs = self.s.get(Observation, obs_id)
        if obs is None or obs.status != "suspect":
            raise ValueError(f"observation {obs_id} is not a suspect one")
        obs.status = "ok"
        self.s.flush()
        listing = self.s.get(Listing, obs.listing_id)
        out = Ingested(obs, detect(self.s, obs, listing, self.settings, self.rng))
        self.s.commit()
        return out


def purge_raw(s: Session, store: evidence.EvidenceStore, now: datetime, days: int) -> int:
    """Drop raw payloads past retention. Payloads and screenshots behind a price event are kept."""
    kept = select(PriceEvent.raw_ref).where(PriceEvent.raw_ref.is_not(None))
    in_candidates = select(DropCandidate.candidate_obs_id)
    old = s.scalars(select(Observation).where(
        Observation.raw_ref.is_not(None), Observation.observed_at < now - timedelta(days=days),
        Observation.raw_ref.not_in(kept), Observation.id.not_in(in_candidates)).limit(5000)).all()
    if old:
        store.delete([o.raw_ref for o in old])
        for obs in old:
            obs.raw_ref = None
        s.commit()
    return len(old)
