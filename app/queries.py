"""Read-only queries shared by the dashboard and the reports. Every one is live or simulated, never both."""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

import pandas as pd
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.adapters.base import CONCLUSIVE
from app.db.models import Episode, PriceEvent, Sku

VALID = "o.status = 'ok' and o.in_stock is not false and o.selling_price is not null"


def frame(s: Session, sql: str, **params) -> pd.DataFrame:
    result = s.execute(text(sql), params)
    df = pd.DataFrame(result.fetchall(), columns=list(result.keys()))
    for col in df.columns:
        if col.endswith("price") or col in ("mrp", "change_pct"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        elif col.endswith("_at"):
            df[col] = pd.to_datetime(df[col], utc=True)
        else:  # keep missing text as None: pandas would turn it into NaN
            df[col] = df[col].astype(object).where(df[col].notna(), None)
    return df


def has_data(s: Session, simulated: bool) -> bool:
    return bool(s.scalar(text(
        "select exists(select 1 from observations o join listings l on l.id = o.listing_id "
        "join skus k on k.id = l.sku_id where k.is_simulated = :sim)"), {"sim": simulated}))


def latest_prices(s: Session, simulated: bool, now: datetime) -> pd.DataFrame:
    """One row per listing and pincode: the last check, the last valid price, and the price 24 h ago.

    Prices older than 24 hours are left out: they are history, not the current price.
    """
    return frame(s, f"""
        select k.id as sku_id, k.sku_code, k.name as sku, l.platform_code as platform, p.name as platform_name,
               p.kind, c.city, c.pincode, last.status, last.observed_at as checked_at,
               price.selling_price, price.mrp, price.offer_text, price.seller, price.observed_at as priced_at,
               before.selling_price as day_ago_price
        from skus k
        join listings l on l.sku_id = k.id and l.active
        join platforms p on p.code = l.platform_code
        join lateral (select distinct location_id from observations o
                      where o.listing_id = l.id and o.observed_at > :day_ago) seen on true
        join locations c on c.id = seen.location_id
        join lateral (select o.status, o.observed_at from observations o
                      where o.listing_id = l.id and o.location_id = c.id and o.observed_at <= :now
                      order by o.observed_at desc, o.id desc limit 1) last on true
        left join lateral (select o.* from observations o
                      where o.listing_id = l.id and o.location_id = c.id and {VALID}
                        and o.observed_at <= :now and o.observed_at > :day_ago
                      order by o.observed_at desc, o.id desc limit 1) price on true
        left join lateral (select o.selling_price from observations o
                      where o.listing_id = l.id and o.location_id = c.id and {VALID}
                        and o.observed_at <= :day_ago and o.observed_at > :two_days
                      order by o.observed_at desc, o.id desc limit 1) before on true
        where k.active and k.is_simulated = :sim
        order by k.sku_code, l.platform_code, c.city, c.pincode""",
        sim=simulated, now=now, day_ago=now - timedelta(hours=24), two_days=now - timedelta(hours=48))


def price_series(s: Session, sku_id: int, start: datetime, end: datetime) -> pd.DataFrame:
    return frame(s, f"""
        select o.id, l.platform_code as platform, c.city, c.pincode, o.observed_at, o.selling_price, o.offer_text
        from observations o join listings l on l.id = o.listing_id join locations c on c.id = o.location_id
        where l.sku_id = :sku and o.observed_at >= :a and o.observed_at < :b and {VALID}
        order by o.observed_at, o.id""", sku=sku_id, a=start, b=end)


def lowest_across_pincodes(series: pd.DataFrame) -> pd.DataFrame:
    """The lowest live price per platform over time, carrying each pincode's last price forward."""
    parts = []
    for platform, rows in series.groupby("platform"):
        wide = rows.pivot_table(index="observed_at", columns="pincode", values="selling_price", aggfunc="last").ffill()
        parts.append(pd.DataFrame({"platform": platform, "observed_at": wide.index,
                                   "selling_price": wide.min(axis=1).values}))
    return pd.concat(parts, ignore_index=True) if parts else series[["platform", "observed_at", "selling_price"]]


def observation_log(s: Session, sku_id: int, start: datetime, end: datetime) -> pd.DataFrame:
    return frame(s, """
        select o.id, o.observed_at, p.name as platform, c.city, c.pincode, o.status, o.selling_price, o.mrp,
               o.seller, o.offer_text, o.is_recheck, o.provider
        from observations o join listings l on l.id = o.listing_id join platforms p on p.code = l.platform_code
        join locations c on c.id = o.location_id
        where l.sku_id = :sku and o.observed_at between :a and :b
        order by o.observed_at, p.name, c.pincode, o.id""", sku=sku_id, a=start, b=end)


def list_events(s: Session, *, sku_id: int | None = None, episode_id: int | None = None,
                start: datetime | None = None, end: datetime | None = None) -> list[PriceEvent]:
    query = select(PriceEvent).order_by(PriceEvent.first_seen_new_at, PriceEvent.id)
    if sku_id is not None:
        query = query.where(PriceEvent.listing.has(sku_id=sku_id))
    if episode_id is not None:
        query = query.where(PriceEvent.episode_id == episode_id)
    if start is not None:
        query = query.where(PriceEvent.first_seen_new_at >= start)
    if end is not None:
        query = query.where(PriceEvent.first_seen_new_at < end)
    return list(s.scalars(query))


def list_episodes(s: Session, simulated: bool, start: datetime | None = None, end: datetime | None = None,
                  sku_id: int | None = None) -> list[Episode]:
    query = select(Episode).join(Sku).where(Sku.is_simulated.is_(simulated)).order_by(Episode.started_at.desc())
    if start is not None:
        query = query.where(Episode.started_at >= start)
    if end is not None:
        query = query.where(Episode.started_at < end)
    if sku_id is not None:
        query = query.where(Episode.sku_id == sku_id)
    return list(s.scalars(query))


def depth_pct(episode: Episode) -> float:
    return float((episode.price_before - episode.lowest_price) / episode.price_before * 100)


def follower_lags(episodes: list[Episode]) -> dict[str, list[int]]:
    lags: dict[str, list[int]] = {}
    for episode in episodes:
        for p in episode.participants:
            if p.role == "follower":
                lags.setdefault(p.platform_code, []).append(p.lag_minutes)
    return lags


def median_or_none(values: list[int]) -> float | None:
    return median(values) if values else None


def status_counts(s: Session, simulated: bool, start: datetime, end: datetime) -> pd.DataFrame:
    """Checks per platform with the success rate. A sold-out or undeliverable product is a good check."""
    df = frame(s, """
        select l.platform_code as platform, p.name as platform_name, o.status, count(*) as checks
        from observations o join listings l on l.id = o.listing_id join platforms p on p.code = l.platform_code
        join skus k on k.id = l.sku_id
        where k.is_simulated = :sim and o.observed_at >= :a and o.observed_at < :b
        group by 1, 2, 3""", sim=simulated, a=start, b=end)
    if df.empty:
        return pd.DataFrame(columns=["platform", "platform_name", "checks", "ok", "conclusive", "blocked"])
    df["ok"] = df.checks.where(df.status == "ok", 0)
    df["conclusive"] = df.checks.where(df.status.isin(CONCLUSIVE), 0)
    df["blocked"] = df.checks.where(df.status == "blocked", 0)
    return df.groupby(["platform", "platform_name"], as_index=False)[["checks", "ok", "conclusive", "blocked"]].sum()


def runs(s: Session, simulated: bool, since: datetime) -> pd.DataFrame:
    return frame(s, """
        select r.id, r.platform_code as platform, r.started_at, r.finished_at, r.attempted, r.succeeded, r.failed,
               r.blocked, round(100.0 * r.succeeded / nullif(r.attempted, 0), 1)::float as success_pct
        from scrape_runs r where r.started_at >= :a and r.is_simulated = :sim and r.finished_at is not null
        order by r.started_at""", a=since, sim=simulated)


def last_ok_per_platform(s: Session, simulated: bool) -> pd.DataFrame:
    return frame(s, """
        select p.code as platform, p.name as platform_name, max(o.observed_at) as last_ok_at
        from platforms p left join listings l on l.platform_code = p.code
             and exists (select 1 from skus k where k.id = l.sku_id and k.is_simulated = :sim)
        left join observations o on o.listing_id = l.id and o.status = 'ok'
        group by 1, 2 order by 1""", sim=simulated)


def failing_listings(s: Session, simulated: bool, now: datetime) -> pd.DataFrame:
    df = latest_prices(s, simulated, now)
    return df[~df.status.isin(CONCLUSIVE)][["sku_code", "sku", "platform_name", "city", "pincode", "status",
                                            "checked_at", "priced_at"]]


def needs_review(s: Session, simulated: bool, since: datetime) -> pd.DataFrame:
    return frame(s, """
        select o.id as observation, k.sku_code, p.name as platform, c.city, c.pincode, o.status, o.observed_at,
               o.selling_price, o.mrp, o.title, l.url
        from observations o join listings l on l.id = o.listing_id join skus k on k.id = l.sku_id
        join platforms p on p.code = l.platform_code join locations c on c.id = o.location_id
        where o.status in ('suspect', 'listing_mismatch') and k.is_simulated = :sim and o.observed_at >= :a
        order by o.observed_at desc limit 500""", sim=simulated, a=since)
