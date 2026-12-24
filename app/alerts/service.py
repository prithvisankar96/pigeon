"""Decides what to send, once per event, and keeps a row for every alert.

Marketplace drops go out at once. Quick commerce drops wait for the collapse window, so ten
pincodes make one message. Waiting alerts are rows with status `queued`, so a restart loses none.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.alerts.base import AlertChannel, ConsoleChannel
from app.alerts.slack import SlackChannel
from app.alerts.whatsapp import WhatsAppChannel
from app.config import Settings, env
from app.db.models import (
    Alert, Episode, EpisodeParticipant, Listing, Observation, Platform, PriceEvent, ScrapeRun, Sku,
)
from app.detection.drops import baseline_for
from app.timeutil import fmt_duration, fmt_inr, fmt_ist, utcnow

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


def channels_from_env() -> list[AlertChannel]:
    channels: list[AlertChannel] = []
    if env("SLACK_WEBHOOK_URL"):
        channels.append(SlackChannel(env("SLACK_WEBHOOK_URL")))
    if env("WHATSAPP_TOKEN") and env("WHATSAPP_PHONE_ID") and env("WHATSAPP_TO"):
        channels.append(WhatsAppChannel(env("WHATSAPP_TOKEN"), env("WHATSAPP_PHONE_ID"), env("WHATSAPP_TO")))
    return channels or [ConsoleChannel()]


def dashboard_link(page: str, **params) -> str | None:
    base = env("DASHBOARD_BASE_URL").rstrip("/")
    if not base:
        return None
    return f"{base}/{page}?" + "&".join(f"{k}={v}" for k, v in params.items())


class AlertService:
    def __init__(self, session: Session, settings: Settings, channels: list[AlertChannel],
                 simulated: bool = False):
        self.s = session
        self.settings = settings
        self.channels = channels
        self.simulated = simulated

    # --- drops ------------------------------------------------------------------------------

    def drop_confirmed(self, event: PriceEvent, episode: Episode, now: datetime) -> None:
        participant = self.s.get(EpisodeParticipant, (episode.id, event.listing.platform_code))
        follows = participant.role == "follower" and participant.first_event_id == event.id
        kind = "follower" if follows else "drop"
        already = self.s.scalar(select(Alert.id).where(
            Alert.kind.in_(("drop", "follower")), Alert.ref_id == event.id).limit(1))
        if already:
            return
        quick = event.listing.platform.kind == "quick_commerce"
        rows = []
        for channel in self.channels:
            row = Alert(kind=kind, ref_id=event.id, channel=channel.name, status="queued", payload={
                "queued_at": now.isoformat(), "attempts": 0, "sku_id": event.listing.sku_id,
                "platform": event.listing.platform_code, "collapse": quick})
            self.s.add(row)
            rows.append(row)
        self.s.flush()
        if not quick:
            for row in rows:
                self._send_group([row], now)

    def flush(self, now: datetime) -> int:
        """Send quick commerce groups whose window has passed, and retry failed sends."""
        window = timedelta(minutes=self.settings.alerts["qc_collapse_minutes"])
        rows = self.s.scalars(
            select(Alert).join(PriceEvent, PriceEvent.id == Alert.ref_id)
            .join(Listing, Listing.id == PriceEvent.listing_id).join(Sku, Sku.id == Listing.sku_id)
            .where(Alert.kind.in_(("drop", "follower")), Alert.status.in_(("queued", "failed")),
                   Alert.channel.in_([c.name for c in self.channels]),
                   Sku.is_simulated.is_(self.simulated)).order_by(Alert.id)).all()
        groups: dict[tuple, list[Alert]] = {}
        for row in rows:
            if row.payload.get("attempts", 0) >= MAX_ATTEMPTS:
                continue
            if row.payload.get("collapse"):
                key = (row.channel, row.payload["platform"], row.payload["sku_id"])
            else:
                key = (row.channel, row.id)
            groups.setdefault(key, []).append(row)
        sent = 0
        for group in groups.values():
            oldest = min(datetime.fromisoformat(r.payload["queued_at"]) for r in group)
            if group[0].payload.get("collapse") and now - oldest < window:
                continue
            sent += self._send_group(group, now)
        self.s.commit()
        return sent

    def _send_group(self, rows: list[Alert], now: datetime) -> bool:
        """One message for one or more events on the same platform and SKU."""
        events = sorted((self.s.get(PriceEvent, r.ref_id) for r in rows),
                        key=lambda e: e.first_seen_new_at)
        kind = "follower" if any(r.kind == "follower" for r in rows) else "drop"
        lead_row = next((r for r in rows if r.kind == kind), rows[0])
        main = self.s.get(PriceEvent, lead_row.ref_id)
        episode = self.s.get(Episode, main.episode_id)
        message = self._follower_text(main, episode) if kind == "follower" else self._drop_text(main, now)
        message += self._cities_text(events, main)
        message += self._context(main, now)
        link = dashboard_link("price_wars", episode=episode.id)
        return self._deliver(rows, message, link, now, event_ids=[e.id for e in events])

    def _deliver(self, rows: list[Alert], message: str, link: str | None, now: datetime, **extra) -> bool:
        if self.simulated:
            message = "[SIMULATED] " + message
        channel = next(c for c in self.channels if c.name == rows[0].channel)
        try:
            channel.send(message, link)
            status, error = "sent", None
        except Exception as exc:
            # httpx puts the URL in its error text, and a Slack webhook URL is a secret.
            status, error = "failed", type(exc).__name__
            log.error("alert on %s failed: %s", channel.name, error)
        for row in rows:
            attempts = row.payload.get("attempts", 0) + 1
            row.payload = {**row.payload, **extra, "message": message, "link": link,
                           "attempts": attempts, "error": error}
            row.status = status
            row.sent_at = now if status == "sent" else None
        self.s.flush()
        return status == "sent"

    def _name(self, code: str) -> str:
        return self.settings.platforms[code].name

    def _drop_text(self, e: PriceEvent, now: datetime) -> str:
        text = (f"Price drop: {e.listing.sku.name} on {self._name(e.listing.platform_code)}, "
                f"{fmt_inr(e.old_price)} → {fmt_inr(e.new_price)} (−{abs(round(e.change_pct))}%). "
                f"First seen {fmt_ist(e.first_seen_new_at, with_date=False)}.")
        others = self._others(e, now)
        return f"{text} {others}" if others else text

    def _others(self, e: PriceEvent, now: datetime) -> str:
        """Where the other platforms stand: 'Amazon, Blinkit and Zepto still at ₹1,499.'"""
        by_price: dict[str, list[str]] = {}
        for code in self.settings.platforms:
            if code == e.listing.platform_code:
                continue
            prices = []
            for listing in self.s.scalars(select(Listing).where(
                    Listing.sku_id == e.listing.sku_id, Listing.platform_code == code, Listing.active)):
                for location_id in self.s.scalars(
                        select(Observation.location_id).where(Observation.listing_id == listing.id,
                                                              Observation.observed_at > now - timedelta(hours=24))
                        .distinct()):
                    if base := baseline_for(self.s, listing.id, location_id, now):
                        prices.append(base.selling_price)
            if prices:
                by_price.setdefault(fmt_inr(min(prices)), []).append(self._name(code))
        parts = []
        for price, names in by_price.items():
            joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            still = "still " if price == fmt_inr(e.old_price) else ""
            parts.append(f"{joined} {still}at {price}")
        return "; ".join(parts) + "." if parts else ""

    def _follower_text(self, e: PriceEvent, episode: Episode) -> str:
        p = self.s.get(EpisodeParticipant, (episode.id, e.listing.platform_code))
        leader = self._name(episode.leader_platform)
        lead = self.s.get(EpisodeParticipant, (episode.id, episode.leader_platform))
        verb = "matched" if e.new_price == lead.new_price else (
            "undercut" if e.new_price < lead.new_price else "closely followed")
        price = f"{fmt_inr(e.old_price)} → {fmt_inr(e.new_price)}"
        return (f"{self._name(e.listing.platform_code)} {verb} {leader} on {e.listing.sku.name}: {price}, "
                f"{fmt_duration(p.lag_minutes)} after {leader}. Leader confidence: {episode.confidence}.")

    def _cities_text(self, events: list[PriceEvent], main: PriceEvent) -> str:
        if main.listing.platform.kind != "quick_commerce":
            return ""
        cities = list(dict.fromkeys(e.location.city for e in events))
        low, high = min(e.new_price for e in events), max(e.new_price for e in events)
        spread = f", from {fmt_inr(low)} to {fmt_inr(high)}" if low != high else ""
        return f" Seen in {', '.join(cities)}{spread}."

    def _context(self, e: PriceEvent, now: datetime) -> str:
        notes = []
        if e.seller_driven:
            notes.append(f"Seller changed too: {e.old_seller} → {e.new_seller}")
        recent = self.s.scalars(
            select(PriceEvent).join(Listing, Listing.id == PriceEvent.listing_id).where(
                Listing.sku_id == e.listing.sku_id, PriceEvent.kind == "out_of_stock",
                PriceEvent.first_seen_new_at > now - timedelta(hours=24))).all()
        platforms = dict.fromkeys(self._name(r.listing.platform_code) for r in recent)
        if platforms:
            notes.append(f"Went out of stock in the last 24 h on {', '.join(platforms)}")
        return "".join(f" {n}." for n in notes)

    # --- scraper health ---------------------------------------------------------------------

    def check_health(self, now: datetime) -> list[str]:
        """Alert once per outage: silent again until the platform has had a healthy run."""
        cfg, problems = self.settings.alerts, []
        for platform in self.s.scalars(select(Platform)):
            runs = self.s.scalars(select(ScrapeRun).where(
                ScrapeRun.platform_code == platform.code, ScrapeRun.finished_at.is_not(None),
                ScrapeRun.attempted > 0, ScrapeRun.is_simulated.is_(self.simulated))
                .order_by(ScrapeRun.started_at.desc()).limit(2)).all()
            if not runs:
                continue
            rates = [r.succeeded / r.attempted * 100 for r in runs]
            low = len(runs) == 2 and all(r < cfg["health_min_success_pct"] for r in rates)
            last_ok = self.last_ok(platform.code)
            first_run = self.s.scalar(select(func.min(ScrapeRun.started_at)).where(
                ScrapeRun.platform_code == platform.code, ScrapeRun.is_simulated.is_(self.simulated)))
            silent = now - (last_ok or first_run) > timedelta(minutes=cfg["health_no_ok_minutes"])
            if not (low or silent) or self._already_reported(platform.code):
                continue
            if low:
                pct = sum(r.succeeded for r in runs) / sum(r.attempted for r in runs) * 100
                detail = f"{pct:.0f}% success over the last 2 runs"
            else:
                detail = f"no successful check since {fmt_ist(last_ok)}" if last_ok else "no successful check yet"
            message = (f"{platform.name} scraper degraded: {detail}. "
                       f"Price wars on {platform.name} may be missed.")
            for channel in self.channels:
                row = Alert(kind="scraper_health", ref_id=runs[0].id, channel=channel.name,
                            status="queued", payload={"platform": platform.code, "simulated": self.simulated})
                self.s.add(row)
                self._deliver([row], message, dashboard_link("scraper_health", platform=platform.code), now)
            problems.append(message)
        self.s.commit()
        return problems

    def last_ok(self, platform: str) -> datetime | None:
        return self.s.scalar(
            select(func.max(Observation.observed_at)).join(Listing, Listing.id == Observation.listing_id)
            .join(Sku, Sku.id == Listing.sku_id).where(
                Listing.platform_code == platform, Observation.status == "ok",
                Sku.is_simulated.is_(self.simulated)))

    def _already_reported(self, platform: str) -> bool:
        last = self.s.scalar(select(Alert).where(
            Alert.kind == "scraper_health", Alert.status == "sent",
            Alert.payload["platform"].astext == platform,
            Alert.payload["simulated"].as_boolean().is_(self.simulated))
            .order_by(Alert.id.desc()).limit(1))
        if last is None:
            return False
        recovered = self.s.scalar(select(ScrapeRun.id).where(
            ScrapeRun.platform_code == platform, ScrapeRun.is_simulated.is_(self.simulated),
            ScrapeRun.started_at > last.sent_at, ScrapeRun.attempted > 0,
            ScrapeRun.succeeded * 100 >= ScrapeRun.attempted * self.settings.alerts["health_min_success_pct"],
        ).limit(1))
        return recovered is None

    # --- reports ----------------------------------------------------------------------------

    def report_ready(self, summary: str, now: datetime | None = None) -> None:
        now = now or utcnow()
        for channel in self.channels:
            row = Alert(kind="weekly_report", channel=channel.name, status="queued", payload={})
            self.s.add(row)
            self._deliver([row], summary, dashboard_link("price_wars", view="week"), now)
        self.s.commit()
