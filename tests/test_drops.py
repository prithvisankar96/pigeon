from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.db.models import Alert, DropCandidate, Episode, Observation, PriceEvent, ScrapeRun
from app.detection.episodes import close_stale
from app.pipeline import purge_raw
from tests.conftest import Recorder, ist


def events(s, kind="drop"):
    return s.scalars(select(PriceEvent).where(PriceEvent.kind == kind).order_by(PriceEvent.id)).all()


def test_prd_worked_example_table(bench, s):
    """The PRD's table, row by row."""
    bench.see(ist("10:00"), "flipkart", 1499)
    bench.see(ist("10:10"), "flipkart", 1299)
    bench.see(ist("10:14"), "flipkart", 1299, recheck=True)
    bench.see(ist("10:30"), "amazon", 1499)
    bench.see(ist("10:30"), "blinkit", 1499)
    bench.see(ist("11:30"), "amazon", 1499)
    bench.see(ist("11:40"), "amazon", 1299)
    bench.see(ist("11:44"), "amazon", 1299, recheck=True)
    bench.see(ist("12:00"), "blinkit", 1499)
    bench.see(ist("12:30"), "blinkit", 1279)
    bench.see(ist("12:34"), "blinkit", 1279, recheck=True)
    episode = s.scalars(select(Episode)).one()
    assert (episode.leader_platform, episode.confidence) == ("flipkart", "clear")
    assert episode.confidence_reason == (
        "Amazon was still seen at ₹1,499 at 10:30, 20 min after Flipkart was seen at ₹1,299.")
    got = [(p.platform_code, p.role, p.lag_minutes, p.cities) for p in episode.participants]
    assert got == [("flipkart", "leader", 0, ["Bengaluru"]), ("amazon", "follower", 90, ["Bengaluru"]),
                   ("blinkit", "follower", 140, ["Bengaluru"])]


@pytest.mark.parametrize("old, new, is_candidate", [
    (1000, 970, True),    # exactly 3% and ₹30
    (1000, 971, False),   # 2.9%
    (200, 191, False),    # 4.5% but only ₹9
    (200, 190, True),     # exactly ₹10
])
def test_both_thresholds_apply(bench, old, new, is_candidate):
    bench.see(ist("10:00"), "amazon", old)
    out = bench.see(ist("10:10"), "amazon", new)
    assert bool(out.detection.candidate) is is_candidate


def test_recheck_is_due_in_three_to_five_minutes(bench):
    bench.see(ist("10:00"), "amazon", 1499)
    due = bench.see(ist("10:10"), "amazon", 1299).detection.candidate.recheck_due_at
    assert timedelta(minutes=3) <= due - ist("10:10") <= timedelta(minutes=5)


def test_drop_waits_for_confirmation_and_next_scheduled_check_can_confirm(bench, s):
    bench.see(ist("10:00"), "amazon", 1499)
    bench.see(ist("10:10"), "amazon", 1299)
    assert events(s) == []
    bench.see(ist("10:14"), "amazon", status="blocked", recheck=True)
    assert events(s) == []
    bench.see(ist("10:20"), "amazon", 1299)
    (event,) = events(s)
    assert (event.last_seen_old_at, event.first_seen_new_at, event.confirmed_at) == (
        ist("10:00"), ist("10:10"), ist("10:20"))


def test_recheck_at_a_third_price_restarts_from_the_old_baseline(bench, s):
    bench.see(ist("10:00"), "amazon", 1499)
    bench.see(ist("10:10"), "amazon", 1299)
    out = bench.see(ist("10:14"), "amazon", 1199, recheck=True)
    assert out.detection.glitch and out.detection.candidate
    bench.see(ist("10:18"), "amazon", 1199, recheck=True)
    (event,) = events(s)
    assert (event.old_price, event.new_price, event.last_seen_old_at) == (1499, 1199, ist("10:00"))


def test_high_glitch_does_not_make_the_return_to_normal_a_drop(bench, s):
    for at, price in [("10:00", 1499), ("10:10", 1999), ("10:14", 1499), ("10:20", 1499), ("10:30", 1499)]:
        bench.see(ist(at), "amazon", price)
    assert s.scalar(select(func.count(PriceEvent.id))) == 0


def test_confirmed_rise_is_logged_without_an_alert(bench, s, channel):
    bench.drop(ist("10:10"), "amazon", 1299, 1499, ist("10:14"), before=ist("10:00"))
    assert len(events(s, "rise")) == 1 and channel.sent == [] and s.scalars(select(Episode)).all() == []


def test_gap_flag_needs_more_than_twice_the_interval(bench, s):
    bench.drop(ist("10:20"), "amazon", 1499, 1299, ist("10:24"), before=ist("10:00"))
    bench.drop(ist("10:21"), "flipkart", 1499, 1299, ist("10:25"), before=ist("10:00"))
    assert [e.gap_flag for e in events(s)] == [False, True]


def test_sanity_rules(bench):
    assert bench.see(ist("10:00"), "amazon", 1499).observation.status == "ok"
    assert bench.see(ist("10:10"), "amazon", 500).observation.status == "suspect"          # −67%
    assert bench.see(ist("10:20"), "amazon", 3000).observation.status == "suspect"         # over 1.1 × MRP
    assert bench.see(ist("10:30"), "amazon", 0).observation.status == "parse_error"
    assert bench.see(ist("10:30"), "amazon", 0).observation.selling_price is None
    assert bench.see(ist("10:40"), "amazon", 1299, title="Prestige cooker").observation.status == "listing_mismatch"
    assert bench.see(ist("10:50"), "amazon", 1499, mrp=3995).detection.candidate is None   # MRP change alone


def test_accepted_suspect_price_still_needs_a_recheck(bench, s):
    bench.see(ist("10:00"), "amazon", 1499)
    suspect = bench.see(ist("10:10"), "amazon", 499).observation
    assert bench.pipeline.accept_suspect(suspect.id).detection.candidate
    assert events(s) == []
    assert bench.see(ist("10:20"), "amazon", 499).observation.status == "ok"
    (event,) = events(s)
    assert event.first_seen_new_at == ist("10:10")


def test_every_failure_is_logged(bench, s):
    for i, status in enumerate(["blocked", "timeout", "not_found", "parse_error", "not_serviceable"]):
        bench.see(ist(f"10:{i}0"), "zepto", status=status)
    assert s.scalar(select(func.count(Observation.id))) == 5


def test_raw_payload_kept_on_change_and_once_a_day(bench):
    kept = [bench.see(ist(at, day), "amazon", price, raw="<html>").observation.raw_ref is not None
            for at, day, price in [("10:00", 0, 1499), ("10:10", 0, 1499), ("10:20", 0, 1495), ("10:00", 1, 1495)]]
    assert kept == [True, False, True, True]


def test_retention_keeps_payloads_behind_events(bench, s, store):
    bench.see(ist("10:00"), "flipkart", 999, raw="x")
    for at, price in [("10:00", 1499), ("10:10", 1299), ("10:14", 1299)]:
        bench.see(ist(at), "amazon", price, raw="x")
    assert purge_raw(s, store, ist("10:00") + timedelta(days=91), 90) == 2
    assert store.get(events(s)[0].raw_ref)


# --- episodes ---------------------------------------------------------------------------------

def test_episode_window_is_72_hours(bench, s, settings):
    bench.drop(ist("10:10"), "flipkart", 1499, 1399, ist("10:14"), before=ist("10:00"))
    bench.drop(ist("10:00", 3), "amazon", 1499, 1399, ist("10:04", 3), before=ist("09:50", 3))  # 71 h 50 min
    assert s.scalar(select(func.count(Episode.id))) == 1
    out = bench.drop(ist("10:00", 6), "zepto", 1499, 1399, ist("10:04", 6), before=ist("09:30", 6))  # 72 h
    assert out.closed_episode.status == "closed" and out.closed_episode.closed_at == ist("10:00", 6)
    assert s.scalar(select(func.count(Episode.id))) == 2
    assert close_stale(s, ist("09:59", 9), settings) == []
    assert [e.id for e in close_stale(s, ist("10:00", 9), settings)] == [out.episode.id]


def test_leader_changes_when_an_earlier_sighting_confirms_late(bench, s):
    bench.see(ist("10:00"), "flipkart", 1499)
    bench.see(ist("10:10"), "flipkart", 1299)
    bench.drop(ist("10:40"), "amazon", 1499, 1299, ist("10:44"), before=ist("10:30"))
    assert s.scalars(select(Episode)).one().leader_platform == "amazon"
    bench.see(ist("10:50"), "flipkart", 1299)
    episode = s.scalars(select(Episode)).one()
    assert (episode.leader_platform, episode.confidence) == ("flipkart", "clear")
    assert [(p.platform_code, p.role, p.lag_minutes) for p in episode.participants] == [
        ("flipkart", "leader", 0), ("amazon", "follower", 30)]


def test_follower_tolerance_boundary(bench, s):
    bench.drop(ist("10:10"), "flipkart", 1499, 1000, ist("10:14"), before=ist("10:00"))
    bench.drop(ist("11:10"), "amazon", 1499, 1020, ist("11:14"), before=ist("11:00"))
    bench.drop(ist("12:30"), "zepto", 1499, 1021, ist("12:34"), before=ist("12:00"))
    assert [p.role for p in s.scalars(select(Episode)).one().participants] == ["leader", "follower", "independent"]


# --- alerts -----------------------------------------------------------------------------------

def test_failed_alert_is_retried_once_and_leaks_no_url(s, settings, store):
    from tests.conftest import Bench
    channel = Recorder(fail_times=1)
    bench = Bench(s, settings, store, channel)
    bench.drop(ist("10:10"), "flipkart", 1499, 1299, ist("10:14"), before=ist("10:00"))
    row = s.scalars(select(Alert)).one()
    assert row.status == "failed" and "secret" not in str(row.payload)
    bench.alerts.flush(ist("10:15"))
    bench.alerts.flush(ist("10:16"))
    assert len(channel.sent) == 1 and s.scalars(select(Alert)).one().status == "sent"


def test_quick_commerce_waits_for_the_collapse_window(bench, channel):
    bench.drop(ist("10:30"), "blinkit", 1499, 1299, ist("10:34"), before=ist("10:00"))
    bench.drop(ist("10:35"), "blinkit", 1499, 1299, ist("10:39"), before=ist("10:05"), pin="400050")
    bench.alerts.flush(ist("11:03"))
    assert channel.sent == []
    bench.alerts.flush(ist("11:04"))
    assert len(channel.sent) == 1 and "Seen in Bengaluru, Mumbai" in channel.sent[0]


def _run(s, at, ok, total=10, platform="blinkit"):
    s.add(ScrapeRun(platform_code=platform, started_at=at, finished_at=at, attempted=total, succeeded=ok,
                    failed=total - ok, blocked=0))
    s.commit()


def test_health_alert_fires_once_per_outage(bench, s, channel):
    bench.see(ist("10:00"), "blinkit", 1499)
    _run(s, ist("10:00"), 4)
    assert bench.alerts.check_health(ist("10:01")) == []       # one bad run is not enough
    _run(s, ist("10:30"), 4)
    assert "40% success over the last 2 runs" in bench.alerts.check_health(ist("10:31"))[0]
    assert bench.alerts.check_health(ist("10:32")) == []       # already reported
    bench.see(ist("11:00"), "blinkit", 1499)
    _run(s, ist("11:00"), 10)                                  # recovered
    _run(s, ist("11:30"), 1)
    _run(s, ist("11:40"), 1)
    assert len(bench.alerts.check_health(ist("11:41"))) == 1   # a new outage


def test_health_alert_when_silent_for_an_hour(bench, s):
    bench.see(ist("10:00"), "blinkit", 1499)
    _run(s, ist("10:55"), 10)
    assert bench.alerts.check_health(ist("11:00")) == []
    assert "no successful check since" in bench.alerts.check_health(ist("11:01"))[0]
