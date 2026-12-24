"""One test per simulator scenario: events, episode, leader, confidence, roles and lags."""
import pytest
from sqlalchemy import select

from app.db.models import Alert, DropCandidate, Episode, Observation, PriceEvent
from app.detection.episodes import sequence_line
from sim.simulate import simulate
from tests.conftest import DAY, ist


@pytest.fixture
def run(s, settings, store, channel):
    def _run(name, days=0.35):  # 09:00 to about 17:20
        simulate(s, name, days, day_one=DAY, settings=settings, store=store, channels=[channel])
        episodes = s.scalars(select(Episode)).all()
        drops = s.scalars(select(PriceEvent).where(PriceEvent.kind == "drop")
                          .order_by(PriceEvent.first_seen_new_at)).all()
        return episodes, drops, channel.sent
    return _run


def roles(episode):
    return {p.platform_code: (p.role, p.lag_minutes) for p in episode.participants}


def test_flipkart_leads_worked_example(run, settings):
    (episode,), drops, sent = run("flipkart_leads")
    assert episode.leader_platform == "flipkart"
    assert episode.confidence == "clear"
    assert episode.confidence_reason == (
        "Amazon was still seen at ₹1,499 at 10:20, 10 min after Flipkart was seen at ₹1,299.")
    assert roles(episode) == {"flipkart": ("leader", 0), "amazon": ("follower", 90), "blinkit": ("follower", 140)}
    lead = next(p for p in episode.participants if p.role == "leader")
    assert (lead.window_start, lead.window_end) == (ist("10:00"), ist("10:10"))
    assert drops[0].confirmed_at == ist("10:14")
    assert (episode.price_before, episode.lowest_price) == (1499, 1279)
    assert next(p for p in episode.participants if p.platform_code == "blinkit").cities == ["Bengaluru"]
    assert sequence_line(episode, settings) == (
        "Flipkart 10:00–10:10 → Amazon 11:40 (+1 h 30 min) → Blinkit Bengaluru 12:30 (+2 h 20 min)")
    assert sent[0].startswith("[SIMULATED] Price drop: Pigeon Favourite Pressure Cooker 3 L on Flipkart, "
                              "₹1,499 → ₹1,299 (−13%). First seen 10:10 IST. "
                              "Amazon, Blinkit and Zepto still at ₹1,499.")
    assert "Amazon matched Flipkart" in sent[1] and "1 h 30 min after Flipkart" in sent[1]
    assert len(sent) == 3


def test_overlap_is_likely(run):
    (episode,), _, _ = run("overlap_likely")
    assert (episode.leader_platform, episode.confidence) == ("flipkart", "likely")
    assert roles(episode) == {"flipkart": ("leader", 0), "blinkit": ("follower", 20), "zepto": ("independent", 140)}


def test_near_simultaneous_is_inconclusive(run):
    (episode,), _, _ = run("near_simultaneous")
    assert (episode.leader_platform, episode.confidence) == ("amazon", "inconclusive")
    assert roles(episode)["flipkart"] == ("follower", 10)


def test_glitch_creates_no_event_and_no_alert(run, s):
    episodes, drops, sent = run("glitch_reverts")
    assert (episodes, drops, sent) == ([], [], [])
    assert s.scalars(select(PriceEvent)).all() == [] and s.scalars(select(Alert)).all() == []
    assert [c.state for c in s.scalars(select(DropCandidate))] == ["glitch"]  # still on record
    assert s.scalar(select(Observation).where(Observation.selling_price == 149)) is not None


def test_out_of_stock_then_lower(run, s):
    (episode,), (drop,), _ = run("oos_then_lower")
    kinds = [e.kind for e in s.scalars(select(PriceEvent).order_by(PriceEvent.first_seen_new_at, PriceEvent.id))]
    assert sorted(kinds) == ["back_in_stock", "drop", "out_of_stock"]
    assert (drop.old_price, drop.new_price, drop.gap_flag) == (1999, 1799, True)
    assert (drop.last_seen_old_at, drop.first_seen_new_at) == (ist("11:00"), ist("15:10"))
    assert episode.confidence == "likely"


def test_seller_change_marks_drop_seller_driven(run, s):
    (episode,), (drop,), sent = run("seller_change")
    assert (drop.old_seller, drop.new_seller, drop.seller_driven) == ("OmniTechRetail", "KitchenKart Deals", True)
    assert s.scalar(select(PriceEvent).where(PriceEvent.kind == "seller_change")) is not None
    assert "Seller changed too: OmniTechRetail → KitchenKart Deals" in sent[0]


def test_data_gap_is_inconclusive(run):
    (episode,), drops, _ = run("data_gap")
    assert (episode.leader_platform, episode.confidence) == ("amazon", "inconclusive")
    flipkart = next(d for d in drops if d.listing.platform_code == "flipkart")
    assert flipkart.gap_flag and flipkart.last_seen_old_at == ist("10:00")
    assert "Flipkart" in episode.confidence_reason


def test_quick_commerce_cities_collapse_into_one_alert(run):
    (episode,), drops, sent = run("qc_multi_city")
    assert len(drops) == 5
    assert episode.leader_platform == "blinkit"
    blinkit, zepto = episode.participants
    assert blinkit.cities == ["Bengaluru", "Mumbai", "Hyderabad"]
    assert (zepto.role, zepto.lag_minutes, zepto.cities) == ("follower", 120, ["Bengaluru", "Chennai"])
    assert episode.lowest_price == 1679
    assert len(sent) == 2
    assert "Seen in Bengaluru, Mumbai, Hyderabad, from ₹1,679 to ₹1,699" in sent[0]
    assert "Seen in Bengaluru, Chennai" in sent[1]
