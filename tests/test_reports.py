import io

import pytest
from pypdf import PdfReader
from sqlalchemy import select

from app.db.models import Alert, Episode
from app.detection.episodes import close_stale
from app.reports.evidence_pack import build_and_store, build_html
from app.reports.weekly import build_context, send_weekly
from app.timeutil import fmt_duration, fmt_inr, previous_week
from sim.simulate import simulate, wipe
from tests.conftest import DAY, ist


def pdf_text(data: bytes) -> str:
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages).split())


class Outbox:
    name = "outbox"

    def __init__(self):
        self.mail = []

    def send(self, to, subject, html, attachments):
        self.mail.append((to, subject, html, attachments))
        return "sent"


@pytest.fixture
def war(s, settings, store, channel):
    simulate(s, "flipkart_leads", 0.45, day_one=DAY, settings=settings, store=store, channels=[channel])
    return s.scalars(select(Episode)).one()


def test_evidence_pack(war, s, settings, store):
    html = build_html(s, war.id, settings, store)
    assert html.count("<img ") == 6                     # before and after, for three drops
    text = pdf_text(build_and_store(s, war.id, settings, store))
    assert store.get(f"packs/episode_{war.id}.pdf")
    for expected in ("SIMULATED DATA", "Flipkart dropped its price first",
                     "Flipkart 10:00–10:10 → Amazon 11:40 (+1 h 30 min) → Blinkit Bengaluru 12:30 (+2 h 20 min)",
                     "05 Jan 2026 04:10 IST to 05 Jan 2026 18:30 IST", "Amazon every 10 minutes"):
        assert expected in text, expected
    assert "nan" not in text.lower().split()


def test_evidence_pack_does_not_overclaim(s, settings, store, channel):
    simulate(s, "near_simultaneous", 0.35, day_one=DAY, settings=settings, store=store, channels=[channel])
    html = build_html(s, s.scalars(select(Episode)).one().id, settings, store)
    assert "first mover not proven" in html and "dropped its price first" not in html


def test_weekly_report(war, s, settings, store, tmp_path, monkeypatch):
    monkeypatch.setattr("app.reports.weekly.ROOT", tmp_path)
    outbox, monday = Outbox(), ist("09:00", day=7)
    send_weekly(s, settings, None, now=monday, simulated=True, sender=outbox, recipients=["a@example.com"])
    ((to, subject, html, ((name, pdf),)),) = outbox.mail
    assert to == ["a@example.com"] and subject == "[SIMULATED] Pigeon price wars, 05 Jan to 11 Jan 2026: 1, Flipkart led most"
    assert "median of 1 h 55 min to match. No SKU" in " ".join(html.split())
    assert "Pigeon Favourite Pressure Cooker 3 L" in pdf_text(pdf)


def test_live_report_never_includes_simulated_wars(war, s, settings):
    ctx = build_context(s, settings, *previous_week(ist("09:00", day=7)), simulated=False)
    assert ctx["episodes"] == [] and all(p["checks"] == 0 for p in ctx["platforms"])


def test_closing_and_wiping_simulated_data(war, s, settings, store):
    assert close_stale(s, ist("12:30", day=3), settings) == []                       # live pass ignores it
    assert [e.id for e in close_stale(s, ist("12:30", day=3), settings, simulated=True)] == [war.id]
    assert wipe(s, store=store) > 0
    assert s.scalars(select(Episode)).all() == [] and s.scalars(select(Alert)).all() == []


def test_week_boundaries_are_ist():
    start, end = previous_week(ist("00:10", day=7))    # Monday 00:10 IST is still Sunday in UTC
    assert (start, end) == (ist("00:00"), ist("00:00", day=7))


@pytest.mark.parametrize("value, text", [(1499, "₹1,499"), (103499, "₹1,03,499"), (12345678, "₹1,23,45,678"),
                                         (99.5, "₹99.50"), (999, "₹999"), (None, "–")])
def test_rupee_format(value, text):
    assert fmt_inr(value) == text


def test_duration_format():
    assert [fmt_duration(m) for m in (0, 45, 60, 90, 1500)] == ["0 min", "45 min", "1 h", "1 h 30 min", "1 d 1 h"]
