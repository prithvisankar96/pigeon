"""Group confirmed drops into price wars and decide who moved first."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import (
    Episode, EpisodeParticipant, Listing, Observation, PriceEvent,
)
from app.timeutil import fmt_duration, fmt_inr, fmt_ist, to_ist


def latest_drop_at(s: Session, episode_id: int) -> datetime:
    return s.scalar(select(func.max(PriceEvent.first_seen_new_at)).where(
        PriceEvent.episode_id == episode_id, PriceEvent.kind == "drop"))


def _close(s: Session, episode: Episode, window: timedelta) -> None:
    episode.status = "closed"
    episode.closed_at = latest_drop_at(s, episode.id) + window
    s.flush()


def attach_drop(s: Session, event: PriceEvent, settings: Settings) -> tuple[Episode, Episode | None]:
    """Put a confirmed drop in its episode. Returns (episode, an older episode this closed)."""
    window = timedelta(hours=settings.episodes["window_hours"])
    sku_id = s.get(Listing, event.listing_id).sku_id
    episode = s.scalar(select(Episode).where(Episode.sku_id == sku_id, Episode.status == "open"))
    closed = None
    if episode and event.first_seen_new_at - latest_drop_at(s, episode.id) >= window:
        _close(s, episode, window)
        episode, closed = None, episode
    if episode is None:
        episode = Episode(sku_id=sku_id, started_at=event.first_seen_new_at, status="open")
        s.add(episode)
        s.flush()
    event.episode_id = episode.id
    s.flush()
    recompute(s, episode, settings)
    return episode, closed


def close_stale(s: Session, now: datetime, settings: Settings, simulated: bool = False) -> list[Episode]:
    """Close every episode with no new drop inside the window. Returns the ones just closed."""
    from app.db.models import Sku
    window = timedelta(hours=settings.episodes["window_hours"])
    closed = []
    for episode in s.scalars(select(Episode).join(Sku).where(
            Episode.status == "open", Sku.is_simulated.is_(simulated))).all():
        if now - latest_drop_at(s, episode.id) >= window:
            _close(s, episode, window)
            closed.append(episode)
    return closed


def recompute(s: Session, episode: Episode, settings: Settings) -> None:
    """Rebuild participants, leader and confidence from the episode's drop events."""
    events = s.scalars(select(PriceEvent).where(
        PriceEvent.episode_id == episode.id, PriceEvent.kind == "drop")
        .order_by(PriceEvent.first_seen_new_at, PriceEvent.last_seen_old_at, PriceEvent.id)).all()
    first: dict[str, PriceEvent] = {}
    cities: dict[str, list[str]] = {}
    for event in events:
        platform = event.listing.platform_code
        first.setdefault(platform, event)
        city_list = cities.setdefault(platform, [])
        if event.location.city not in city_list:
            city_list.append(event.location.city)

    ordered = list(first.items())
    leader_platform, lead = ordered[0]
    ceiling = lead.new_price * (1 + Decimal(str(settings.episodes["follower_tolerance_pct"])) / 100)

    current = {p.platform_code: p for p in s.scalars(
        select(EpisodeParticipant).where(EpisodeParticipant.episode_id == episode.id))}
    for platform, event in ordered:
        row = current.get(platform) or EpisodeParticipant(episode_id=episode.id, platform_code=platform)
        is_leader = platform == leader_platform
        row.role = "leader" if is_leader else "follower" if event.new_price <= ceiling else "independent"
        row.first_event_id = event.id
        row.window_start, row.window_end = event.last_seen_old_at, event.first_seen_new_at
        row.old_price, row.new_price = event.old_price, event.new_price
        row.lag_minutes = 0 if is_leader else int(
            (event.first_seen_new_at - lead.first_seen_new_at).total_seconds() // 60)
        row.cities = cities[platform]
        s.add(row)

    episode.started_at = lead.first_seen_new_at
    episode.leader_platform = leader_platform
    episode.price_before = lead.old_price
    episode.lowest_price = min(e.new_price for e in events)
    episode.confidence, episode.confidence_reason = judge(s, ordered, settings)
    s.flush()
    s.expire(episode, ["participants"])


def judge(s: Session, ordered: list[tuple[str, PriceEvent]], settings: Settings) -> tuple[str, str]:
    """Confidence in the leader call, with the reason in one plain sentence.

    `inconclusive` is tested first: the rules can overlap, and this is evidence, so the weaker
    label wins.
    """
    names = {code: cfg.name for code, cfg in settings.platforms.items()}
    leader, lead = ordered[0]
    leader_name = names[leader]

    if len(ordered) == 1:
        if lead.gap_flag:
            return "likely", (f"Only {leader_name} has dropped, but missed checks or a stock-out "
                              f"widened its drop window to {_window(lead)}.")
        return "clear", f"Only {leader_name} has dropped so far."

    second_platform, second = ordered[1]
    second_name = names[second_platform]
    lead_minutes = (second.first_seen_new_at - lead.first_seen_new_at).total_seconds() / 60
    minimum = settings.episodes["clear_min_lead_minutes"]
    if lead_minutes < minimum:
        return "inconclusive", (
            f"{leader_name} and {second_name} were first seen at their new prices only "
            f"{fmt_duration(lead_minutes)} apart, under the {minimum}-minute minimum.")

    overlapping = [(p, e) for p, e in ordered[1:] if e.last_seen_old_at < lead.first_seen_new_at]
    if overlapping:
        gappy = next(((p, e) for p, e in [ordered[0], *overlapping] if e.gap_flag), None)
        platform, event = overlapping[0]
        if gappy:
            return "inconclusive", (
                f"Missed checks or a stock-out on {names[gappy[0]]} widened its drop window to "
                f"{_window(gappy[1])}, so it overlaps and the order can't be proven.")
        return "likely", (
            f"{leader_name} was seen first by {fmt_duration(lead_minutes)}, but {names[platform]} was "
            f"last seen at its old price at {_clock(event.last_seen_old_at, lead.first_seen_new_at)}, before "
            f"{leader_name} was seen at {fmt_inr(lead.new_price)} at {_clock(lead.first_seen_new_at)}.")

    if lead.gap_flag:
        return "likely", (
            f"{leader_name} was seen first by {fmt_duration(lead_minutes)}, but missed checks or a "
            f"stock-out widened its own drop window to {_window(lead)}.")

    witness = _first_old_price_sighting(s, second, lead.first_seen_new_at)
    minutes = int((witness - lead.first_seen_new_at).total_seconds() // 60)
    after = f"{fmt_duration(minutes)} after" if minutes else "in the same minute as"
    return "clear", (
        f"{second_name} was still seen at {fmt_inr(second.old_price)} at "
        f"{_clock(witness, lead.first_seen_new_at)}, {after} {leader_name} was seen at "
        f"{fmt_inr(lead.new_price)}.")


def _first_old_price_sighting(s: Session, event: PriceEvent, after: datetime) -> datetime:
    """When the follower was first re-checked, still at its old price, after the leader moved."""
    return s.scalar(select(func.min(Observation.observed_at)).where(
        Observation.listing_id == event.listing_id, Observation.location_id == event.location_id,
        Observation.status == "ok", Observation.selling_price == event.old_price,
        Observation.observed_at > after,
        Observation.observed_at <= event.last_seen_old_at)) or event.last_seen_old_at


def _clock(dt: datetime, relative_to: datetime | None = None) -> str:
    """Time of day in IST, with the date when it isn't the day being compared against."""
    same_day = relative_to is None or to_ist(dt).date() == to_ist(relative_to).date()
    return fmt_ist(dt, with_date=not same_day, suffix=False)


def _window(event: PriceEvent) -> str:
    return f"{_clock(event.last_seen_old_at)}–{_clock(event.first_seen_new_at, event.last_seen_old_at)}"


def sequence_line(episode: Episode, settings: Settings) -> str:
    """Flipkart 10:00–10:10 → Amazon 11:40 (+1 h 30 min) → Blinkit Bengaluru 12:30 (+2 h 20 min)"""
    parts = []
    start = None
    for p in episode.participants:
        cfg = settings.platforms[p.platform_code]
        label = cfg.name
        if cfg.is_quick_commerce and p.cities:
            label += " " + ", ".join(p.cities)
        if p.role == "leader":
            start = p.window_end
            parts.insert(0, f"{label} {_clock(p.window_start)}–{_clock(p.window_end, p.window_start)}")
        else:
            note = "" if p.role == "follower" else ", independent"
            parts.append(f"{label} {_clock(p.window_end, start)} (+{fmt_duration(p.lag_minutes)}{note})")
    return " → ".join(parts)
