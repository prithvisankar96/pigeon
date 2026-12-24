import pandas as pd
import streamlit as st

from app import queries
from app.evidence import get_store, read_raw
from app.timeutil import fmt_ist
from dashboard.charts import price_chart
from dashboard.common import NAMES, open_session, sku_names, table

f, s = st.session_state.filters, open_session()
names = sku_names(s, f.simulated)
choices = [i for i in names if i in f.sku_ids]
if not choices:
    st.title("SKU detail")
    st.info("No SKUs yet. Run `make seed`.")
    st.stop()

wanted = st.query_params.get("sku")
index = choices.index(int(wanted)) if wanted and wanted.isdigit() and int(wanted) in choices else 0
head, city_box = st.columns([3, 1], vertical_alignment="bottom")
sku_id = head.selectbox("SKU", choices, index=index, format_func=names.get)
LOWEST = "Lowest across pincodes"
city = city_box.selectbox("Quick commerce price", [LOWEST, *f.cities])
st.title(names[sku_id])

series = queries.price_series(s, sku_id, f.start, f.end)
series = series[series.platform.isin(f.platforms)]
quick = series.platform.isin([p for p in NAMES if p in ("blinkit", "zepto")])
series = series[~quick | series.city.isin(f.cities if city == LOWEST else [city])]
events = [e for e in queries.list_events(s, sku_id=sku_id, start=f.start, end=f.end)
          if e.listing.platform_code in f.platforms
          and (e.listing.platform.kind == "marketplace" or e.location.city in (f.cities if city == LOWEST else [city]))]
leaders = {p.first_event_id for e in queries.list_episodes(s, f.simulated, sku_id=sku_id)
           for p in e.participants if p.role == "leader"}

if series.empty:
    st.info("No valid prices for this SKU in these dates.")
else:
    st.plotly_chart(price_chart(queries.lowest_across_pincodes(series), NAMES, [e for e in events if e.kind == "drop"], leaders),
                    width="stretch", config={"displaylogo": False})
    st.caption("Triangles mark confirmed drops, placed when the new price was first seen. Times are IST.")

st.subheader("Events")
rows = pd.DataFrame([{
    "event": e.id, "first seen (IST)": pd.Timestamp(e.first_seen_new_at), "platform": NAMES[e.listing.platform_code],
    "city": e.location.city, "pincode": e.location.pincode, "kind": e.kind.replace("_", " "),
    "old price": float(e.old_price) if e.old_price else None, "new price": float(e.new_price) if e.new_price else None,
    "change %": float(e.change_pct) if e.change_pct is not None else None,
    "last seen at old price (IST)": pd.Timestamp(e.last_seen_old_at),
    "seller": f"{e.old_seller} → {e.new_seller}" if e.new_seller and e.old_seller != e.new_seller else e.new_seller,
    "seller-driven": e.seller_driven, "window widened": bool(e.gap_flag), "price war": e.episode_id,
} for e in reversed(events)])
if not rows.empty:
    for col in ("first seen (IST)", "last seen at old price (IST)"):
        rows[col] = pd.to_datetime(rows[col], utc=True)
table(rows, f"events_{sku_id}", empty="No price, stock or seller changes in these dates.")

proof = {e.id: e for e in reversed(events) if e.screenshot_ref or e.raw_ref}
if proof:
    st.subheader("Proof")
    pick = st.selectbox("Event", list(proof), format_func=lambda i: (
        f"{NAMES[proof[i].listing.platform_code]}, {proof[i].location.city}: {proof[i].kind.replace('_', ' ')}, {fmt_ist(proof[i].first_seen_new_at)}"))
    event, store = proof[pick], get_store()
    raw = read_raw(store, event.raw_ref) if event.raw_ref else None
    if raw:
        ext = event.raw_ref.split(".")[1]
        st.download_button("Download raw response", raw, f"event_{pick}.{ext}", "text/plain", key="raw")
    png = store.get(event.screenshot_ref) if event.screenshot_ref else None
    if png:
        st.image(png, width=900)
    else:
        st.caption("No screenshot for this event. Screenshots are taken for price drops.")
