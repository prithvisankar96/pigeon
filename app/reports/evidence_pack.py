"""The PDF a key account manager can send to a platform: one price war, with its proof."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import queries
from app.config import Settings
from app.db.models import Episode, Observation, PriceEvent
from app.detection.episodes import sequence_line
from app.evidence import EvidenceStore
from app.reports.render import inline_screenshot, render_html, to_pdf
from app.timeutil import fmt_ist, utcnow


def _before_screenshot(s: Session, event: PriceEvent) -> Observation | None:
    """The latest screenshot of this listing, at this pincode, still showing the old price."""
    return s.scalar(select(Observation).where(
        Observation.listing_id == event.listing_id, Observation.location_id == event.location_id,
        Observation.selling_price == event.old_price, Observation.screenshot_ref.is_not(None),
        Observation.observed_at <= event.last_seen_old_at)
        .order_by(Observation.observed_at.desc()).limit(1))


def _picture(store: EvidenceStore, ref: str | None) -> str | None:
    png = store.get(ref) if ref else None
    return inline_screenshot(png) if png else None


def build_html(s: Session, episode_id: int, settings: Settings, store: EvidenceStore) -> str:
    episode = s.get(Episode, episode_id)
    if episode is None:
        raise ValueError(f"no price war with ID {episode_id}")
    drops = [e for e in queries.list_events(s, episode_id=episode_id) if e.kind == "drop"]
    around = timedelta(hours=settings.reports["evidence_hours_around"])
    start, end = drops[0].first_seen_new_at - around, drops[-1].first_seen_new_at + around
    proofs = []
    for event in drops:
        before = _before_screenshot(s, event)
        proofs.append({"event": event,
                       "before": _picture(store, before.screenshot_ref) if before else None,
                       "before_at": before.observed_at if before else None,
                       "after": _picture(store, event.screenshot_ref)})
    log = queries.observation_log(s, episode.sku_id, start, end)
    rows = [{**r, "time": fmt_ist(r["observed_at"].to_pydatetime(), suffix=False)} for r in log.to_dict("records")]
    others = [e for e in queries.list_events(s, sku_id=episode.sku_id, start=start, end=end) if e.kind != "drop"]
    return render_html(
        "evidence_pack.html", episode=episode, sku=episode.sku, sequence=sequence_line(episode, settings),
        names={c: p.name for c, p in settings.platforms.items()}, platforms=settings.platforms, proofs=proofs,
        log=rows, start=start, end=end, others=others, depth=queries.depth_pct(episode), settings=settings,
        seller_driven=[e for e in drops if e.seller_driven], generated=utcnow(),
        simulated=episode.sku.is_simulated)


def build_and_store(s: Session, episode_id: int, settings: Settings, store: EvidenceStore) -> bytes:
    pdf = to_pdf(build_html(s, episode_id, settings, store))
    store.put(f"packs/episode_{episode_id}.pdf", pdf, "application/pdf")
    return pdf
