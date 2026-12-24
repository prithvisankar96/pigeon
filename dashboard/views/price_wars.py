from datetime import timedelta

import pandas as pd
import streamlit as st

from app import queries
from app.db.models import Episode
from app.detection.episodes import sequence_line
from app.evidence import get_store
from app.timeutil import fmt_duration, fmt_inr, fmt_ist, fmt_window
from dashboard.charts import price_chart
from dashboard.common import NAMES, open_session, settings, table

f, s = st.session_state.filters, open_session()
st.title("Price wars")

linked = st.query_params.get("episode")
target = s.get(Episode, int(linked)) if linked and linked.isdigit() else None
if target and target.sku.is_simulated != f.simulated:
    st.info(f"Price war {target.id} is in the {'Simulated' if target.sku.is_simulated else 'Live'} data. Switch in the sidebar to open it.")
    target = None

episodes = [e for e in queries.list_episodes(s, f.simulated, f.start, f.end) if e.sku_id in f.sku_ids
            and any(p.platform_code in f.platforms for p in e.participants)
            and any(p.first_event.listing.platform.kind == "marketplace" or set(p.cities) & set(f.cities) for p in e.participants)]
if target and target not in episodes:
    episodes.insert(0, target)
if not episodes:
    st.info("No price wars in these dates.")
    st.stop()


def followers(e: Episode) -> str:
    return ", ".join(f"{NAMES[p.platform_code]} (+{fmt_duration(p.lag_minutes)})" for p in e.participants if p.role == "follower") or "none"


listing = pd.DataFrame([{
    "price war": e.id, "SKU": e.sku.name, "started (IST)": pd.Timestamp(e.started_at), "leader": NAMES[e.leader_platform],
    "confidence": e.confidence, "followers and lag": followers(e), "depth %": round(queries.depth_pct(e), 1),
    "status": e.status} for e in episodes])
listing["started (IST)"] = pd.to_datetime(listing["started (IST)"], utc=True)
table(listing, "price_wars", column_config={"followers and lag": st.column_config.Column(width="medium"),
                                              "price war": st.column_config.Column(width="small")})

ids = [e.id for e in episodes]
by_id = {e.id: e for e in episodes}
pick = st.selectbox("Open a price war", ids, index=ids.index(target.id) if target else 0,
                    format_func=lambda i: f"{by_id[i].sku.name}, {fmt_ist(by_id[i].started_at)}")
e = by_id[pick]

st.header(e.sku.name)
st.markdown(f"**{sequence_line(e, settings)}**")
a, b, c, d = st.columns(4)
a.metric("First seen dropping", NAMES[e.leader_platform])
b.metric("Confidence", e.confidence.capitalize())
c.metric("Price before", fmt_inr(e.price_before))
d.metric("Lowest price", fmt_inr(e.lowest_price), f"-{queries.depth_pct(e):.0f}%", delta_color="off")
st.write(e.confidence_reason)

table(pd.DataFrame([{
    "platform": NAMES[p.platform_code], "role": p.role + (", seller-driven" if p.first_event.seller_driven else ""),
    "old price": float(p.old_price), "new price": float(p.new_price), "drop window (IST)": fmt_window(p.window_start, p.window_end),
    "lag": "–" if p.role == "leader" else fmt_duration(p.lag_minutes),
    "cities": ", ".join(p.cities) if p.first_event.listing.platform.kind == "quick_commerce" else "Marketplace",
    "window widened": bool(p.first_event.gap_flag)} for p in e.participants]), f"participants_{e.id}")

drops = [x for x in queries.list_events(s, episode_id=e.id) if x.kind == "drop"]
around = timedelta(hours=settings.reports["evidence_hours_around"])
series = queries.price_series(s, e.sku_id, drops[0].first_seen_new_at - around, drops[-1].first_seen_new_at + around)
leader_events = {p.first_event_id for p in e.participants if p.role == "leader"}
if not series.empty:
    st.plotly_chart(price_chart(queries.lowest_across_pincodes(series), NAMES, drops, leader_events), width="stretch",
                    config={"displaylogo": False})
    st.caption("Quick commerce shows the lowest price across pincodes. Times are IST.")


def pack() -> bytes:
    from app.db.session import session_scope
    from app.reports.evidence_pack import build_and_store
    with session_scope() as own:  # runs after the page's own session has closed
        return build_and_store(own, pick, settings, get_store())


left, right = st.columns([1, 3])
left.download_button("Download evidence pack", pack, f"evidence_pack_{e.id}.pdf", "application/pdf", type="primary", key="pack")
if right.button("Open SKU detail and screenshots"):
    st.switch_page("views/sku_detail.py", query_params={"sku": str(e.sku_id)})
