"""The Monday report: last week's price wars, by email with the same content as a PDF."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app import queries
from app.alerts.email import EmailSender, get_sender
from app.alerts.service import AlertService, channels_from_env, dashboard_link
from app.config import ROOT, Settings, get_settings
from app.detection.episodes import sequence_line
from app.reports.render import render_html, to_pdf
from app.timeutil import IST, previous_week, to_ist, utcnow


def build_context(s: Session, settings: Settings, start: datetime, end: datetime, simulated: bool = False) -> dict:
    episodes = sorted(queries.list_episodes(s, simulated, start, end), key=lambda e: e.started_at)
    lags = queries.follower_lags(episodes)
    led = Counter(e.leader_platform for e in episodes)
    led_clear = Counter(e.leader_platform for e in episodes if e.confidence == "clear")
    counts = {r["platform"]: r for r in queries.status_counts(s, simulated, start, end).to_dict("records")}
    gaps = {code: 0 for code in settings.platforms}
    for episode in episodes:
        for event in queries.list_events(s, episode_id=episode.id):
            gaps[event.listing.platform_code] += bool(event.gap_flag)
    platforms = []
    for code, cfg in settings.platforms.items():
        c = counts.get(code)
        platforms.append({
            "name": cfg.name, "led": led[code], "led_clear": led_clear[code], "followed": len(lags.get(code, [])),
            "median_lag": queries.median_or_none(lags.get(code, [])),
            "checks": c["checks"] if c else 0,
            "success": c["conclusive"] / c["checks"] * 100 if c else None, "gaps": gaps[code]})
    top_led = max(led.values(), default=0)
    hits = Counter(e.sku.name for e in episodes).most_common(3)
    last_day = end - timedelta(days=1)
    return {
        "episodes": [{"e": e, "sequence": sequence_line(e, settings), "depth": queries.depth_pct(e),
                      "link": dashboard_link("price_wars", episode=e.id)} for e in episodes],
        "names": {c: p.name for c, p in settings.platforms.items()}, "platforms": platforms,
        "leaders": [settings.platforms[c].name for c, n in led.items() if n == top_led],
        "top_led": top_led, "median_lag": queries.median_or_none([x for v in lags.values() for x in v]), "hits": hits,
        "period": f"{to_ist(start):%d %b} to {to_ist(last_day):%d %b %Y}", "generated": utcnow(), "simulated": simulated,
        "lowered": [e for e in episodes if e.confidence != "clear"],
    }


def subject(ctx: dict) -> str:
    n = len(ctx["episodes"])
    tag = "[SIMULATED] " if ctx["simulated"] else ""
    return f"{tag}Pigeon price wars, {ctx['period']}: {n or 'none'}" + (
        f", {ctx['leaders'][0]} led most" if n and len(ctx["leaders"]) == 1 else "")


def send_weekly(s: Session, settings: Settings, alerts: AlertService | None, *, now: datetime | None = None,
                simulated: bool = False, sender: EmailSender | None = None, recipients: list[str] | None = None) -> str:
    start, end = previous_week(now or utcnow())
    ctx = build_context(s, settings, start, end, simulated)
    html = render_html("weekly.html", **ctx)
    pdf = to_pdf(html)
    name = f"price_wars_{to_ist(start):%Y-%m-%d}{'_simulated' if simulated else ''}.pdf"
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    (out / name).write_bytes(pdf)
    if sender is None:
        sender, recipients = get_sender()
    outcome = sender.send(recipients or [], subject(ctx), html, [(name, pdf)])
    if alerts:
        n = len(ctx["episodes"])
        alerts.report_ready(f"Weekly price war report is ready: {n} price war{'' if n == 1 else 's'}, {ctx['period']}."
                            + ("" if sender.name == "file" else " It was emailed with the PDF attached."))
    return f"{out / name}. {outcome}"


def run_from_cli(s: Session, simulated: bool = False, week_of: str | None = None) -> str:
    settings = get_settings()
    now = datetime.fromisoformat(week_of).replace(tzinfo=IST) + timedelta(days=7) if week_of else None
    # A simulated report never pings the team's channels.
    alerts = None if simulated else AlertService(s, settings, channels_from_env())
    return "Wrote " + send_weekly(s, settings, alerts, now=now, simulated=simulated)
