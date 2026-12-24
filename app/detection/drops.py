"""Turn the observation log into confirmed price events.

A price move is a candidate until the next valid reading agrees with it. Until then it sits in
`drop_candidates`, and the comparison baseline stays at the last accepted reading, so a one-off
glitch can neither create an event nor hide a real one.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import DropCandidate, Listing, Observation, PriceEvent

log = logging.getLogger(__name__)


@dataclass
class Detection:
    candidate: DropCandidate | None = None       # new, waiting for its recheck
    confirmed: PriceEvent | None = None          # a drop or rise this reading confirmed
    glitch: DropCandidate | None = None          # a candidate this reading contradicted
    other_events: list[PriceEvent] = field(default_factory=list)


def is_valid(obs: Observation) -> bool:
    return obs.status == "ok" and obs.in_stock is not False and obs.selling_price is not None


def _earlier(obs: Observation):
    return and_(
        Observation.listing_id == obs.listing_id,
        Observation.location_id == obs.location_id,
        Observation.id != obs.id,
        Observation.observed_at <= obs.observed_at,
    )


def baseline_for(s: Session, listing_id: int, location_id: int, before: datetime,
                 exclude_id: int | None = None) -> Observation | None:
    """The last accepted price: valid, and not a pending or discarded candidate."""
    unaccepted = select(DropCandidate.candidate_obs_id).where(
        DropCandidate.listing_id == listing_id, DropCandidate.location_id == location_id,
        DropCandidate.state != "confirmed",
    )
    query = (
        select(Observation)
        .where(Observation.listing_id == listing_id, Observation.location_id == location_id,
               Observation.observed_at <= before, Observation.status == "ok",
               Observation.in_stock.is_not(False), Observation.selling_price.is_not(None),
               Observation.id.not_in(unaccepted))
        .order_by(Observation.observed_at.desc(), Observation.id.desc()).limit(1)
    )
    if exclude_id is not None:
        query = query.where(Observation.id != exclude_id)
    return s.scalar(query)


def pending_for(s: Session, listing_id: int, location_id: int) -> DropCandidate | None:
    return s.scalar(select(DropCandidate).where(
        DropCandidate.listing_id == listing_id, DropCandidate.location_id == location_id,
        DropCandidate.state == "pending"))


def pct_change(old: Decimal, new: Decimal) -> Decimal:
    return ((new - old) / old * 100).quantize(Decimal("0.01"))


def move_kind(old: Decimal, new: Decimal, cfg: dict) -> str | None:
    """'drop' or 'rise' when the move clears both thresholds, else None."""
    diff = abs(new - old)
    if diff < Decimal(str(cfg["drop_min_rupees"])):
        return None
    if diff * 100 < old * Decimal(str(cfg["drop_min_pct"])):
        return None
    return "drop" if new < old else "rise"


def within_pct(price: Decimal, target: Decimal, pct) -> bool:
    return abs(price - target) * 100 <= target * Decimal(str(pct))


def _went_out_of_stock(s: Session, a: Observation, b: Observation) -> bool:
    return s.scalar(
        select(Observation.id).where(
            Observation.listing_id == b.listing_id, Observation.location_id == b.location_id,
            Observation.status == "out_of_stock",
            Observation.observed_at > a.observed_at, Observation.observed_at < b.observed_at,
        ).limit(1)) is not None


def _stock_event(s: Session, obs: Observation) -> PriceEvent | None:
    if obs.status not in ("ok", "out_of_stock"):
        return None
    prev = s.scalar(select(Observation).where(
        _earlier(obs), Observation.status.in_(("ok", "out_of_stock")))
        .order_by(Observation.observed_at.desc(), Observation.id.desc()).limit(1))
    if prev is None or prev.status == obs.status:
        return None
    return PriceEvent(
        listing_id=obs.listing_id, location_id=obs.location_id,
        kind="out_of_stock" if obs.status == "out_of_stock" else "back_in_stock",
        old_price=prev.selling_price, new_price=obs.selling_price,
        last_seen_old_at=prev.observed_at, first_seen_new_at=obs.observed_at,
        confirmed_at=obs.observed_at, raw_ref=obs.raw_ref,
    )


def _seller_event(s: Session, obs: Observation, listing: Listing) -> PriceEvent | None:
    if listing.platform.kind != "marketplace" or not obs.seller:
        return None
    prev = s.scalar(select(Observation).where(
        _earlier(obs), Observation.status == "ok", Observation.seller.is_not(None))
        .order_by(Observation.observed_at.desc(), Observation.id.desc()).limit(1))
    if prev is None or prev.seller == obs.seller:
        return None
    return PriceEvent(
        listing_id=obs.listing_id, location_id=obs.location_id, kind="seller_change",
        old_price=prev.selling_price, new_price=obs.selling_price,
        old_seller=prev.seller, new_seller=obs.seller,
        last_seen_old_at=prev.observed_at, first_seen_new_at=obs.observed_at,
        confirmed_at=obs.observed_at, raw_ref=obs.raw_ref,
    )


def _event_from(candidate: DropCandidate, confirmed_by: Observation) -> PriceEvent:
    old, new = candidate.baseline, candidate.candidate
    return PriceEvent(
        listing_id=candidate.listing_id, location_id=candidate.location_id, kind=candidate.kind,
        old_price=old.selling_price, new_price=new.selling_price,
        change_pct=pct_change(old.selling_price, new.selling_price),
        old_seller=old.seller, new_seller=new.seller,
        last_seen_old_at=old.observed_at, first_seen_new_at=new.observed_at,
        confirmed_at=confirmed_by.observed_at, gap_flag=candidate.gap_flag,
        screenshot_ref=new.screenshot_ref, raw_ref=new.raw_ref,
    )


def detect(s: Session, obs: Observation, listing: Listing, settings: Settings,
           rng: random.Random | None = None) -> Detection:
    """Process one stored observation. `obs` must already be flushed, so it has an ID."""
    cfg = settings.detection
    out = Detection()

    if event := _stock_event(s, obs):
        out.other_events.append(event)
    if not is_valid(obs):
        s.add_all(out.other_events)
        return out
    if event := _seller_event(s, obs, listing):
        out.other_events.append(event)

    pending = pending_for(s, obs.listing_id, obs.location_id)
    if pending and pending.candidate_obs_id != obs.id:
        pending.resolved_at = obs.observed_at
        if within_pct(obs.selling_price, pending.candidate.selling_price, cfg["recheck_tolerance_pct"]):
            pending.state = "confirmed"
            out.confirmed = _event_from(pending, obs)
            s.add_all([out.confirmed, *out.other_events])
            s.flush()
            return out
        # Not the candidate's price. Discard it, then judge this reading against the old baseline.
        pending.state = "glitch"
        out.glitch = pending
        log.info("glitch discarded: listing %s at location %s read %s once at %s, then %s",
                 obs.listing_id, obs.location_id, pending.candidate.selling_price,
                 pending.candidate.observed_at.isoformat(), obs.selling_price)
        s.flush()

    baseline = baseline_for(s, obs.listing_id, obs.location_id, obs.observed_at, exclude_id=obs.id)
    kind = move_kind(baseline.selling_price, obs.selling_price, cfg) if baseline else None
    if kind:
        interval = settings.platforms[listing.platform_code].interval_minutes
        gap = obs.observed_at - baseline.observed_at > timedelta(minutes=cfg["gap_multiplier"] * interval)
        low, high = cfg["recheck_after_minutes"]
        delay = (rng or random).uniform(low, high)
        out.candidate = DropCandidate(
            listing_id=obs.listing_id, location_id=obs.location_id, kind=kind,
            baseline_obs_id=baseline.id, candidate_obs_id=obs.id,
            gap_flag=gap or _went_out_of_stock(s, baseline, obs),
            recheck_due_at=obs.observed_at + timedelta(minutes=delay), attempts=0, state="pending",
        )
        s.add(out.candidate)
    s.add_all(out.other_events)
    s.flush()
    return out
