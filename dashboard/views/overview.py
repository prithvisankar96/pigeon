import html

import pandas as pd
import streamlit as st

from app import queries
from app.timeutil import fmt_inr
from dashboard.common import NAMES, ist_text, open_session, table

f, s = st.session_state.filters, open_session()
st.title("Current prices")

open_wars = [e for e in queries.list_episodes(s, f.simulated) if e.status == "open"]
if open_wars:
    left, right = st.columns([5, 1], vertical_alignment="center")
    left.info(f"**{len(open_wars)} open price war{'' if len(open_wars) == 1 else 's'}:** "
              + ", ".join(e.sku.name for e in open_wars[:4]) + (" and more" if len(open_wars) > 4 else ""))
    if right.button("See price wars", width="stretch"):
        st.switch_page("views/price_wars.py")

df = queries.latest_prices(s, f.simulated, f.now)
df = df[df.platform.isin(f.platforms) & df.sku_id.isin(f.sku_ids) & (df.city.isin(f.cities) | (df.kind == "marketplace"))]
if df.empty:
    st.info("No checks in the last 24 hours for these filters. Start the worker with `make worker`, "
            "or load demo data with `make simulate SCENARIO=all` and pick Simulated in the sidebar.")
    st.stop()


def change(now, before) -> str:
    if pd.isna(now) or pd.isna(before):
        return ""
    pct = (now - before) / before * 100
    if abs(pct) < 0.05:
        return "no change in 24 h"
    return f"{'▼' if pct < 0 else '▲'} {abs(pct):.1f}% in 24 h"


def city_line(rows: pd.DataFrame) -> str:
    items = []
    for r in rows.itertuples():
        price = fmt_inr(r.selling_price) if pd.notna(r.selling_price) else r.status.replace("_", " ")
        items.append(f"<div>{html.escape(r.city)} {r.pincode}: {price}</div>")
    return f"<details><summary>{len(rows)} pincode{'' if len(rows) == 1 else 's'}</summary>{''.join(items)}</details>"


def cell(rows: pd.DataFrame, cheapest) -> str:
    if rows.empty:
        return "<td class='none'>Not checked</td>"
    price = rows.selling_price.min()
    # Compare like with like: only pincodes that have a price at both times.
    both = rows.dropna(subset=["selling_price", "day_ago_price"])
    delta = change(both.selling_price.min(), both.day_ago_price.min()) if len(both) else ""
    in_stock = (rows.status == "ok").any()
    out = (rows.status == "out_of_stock").all()
    state = "Out of stock" if out else "In stock" if in_stock else rows.status.iloc[0].replace("_", " ").capitalize()
    best = pd.notna(price) and price == cheapest and in_stock
    parts = [f"<div class='price'>{fmt_inr(price) if pd.notna(price) else '–'}{' <span class=best>Lowest</span>' if best else ''}</div>"]
    if delta:
        parts.append(f"<div>{delta}</div>")
    parts.append(f"<div class='meta'>{state}. Checked {ist_text(rows.checked_at.max())[11:]}</div>")
    if rows.kind.iloc[0] == "quick_commerce":
        parts.append(city_line(rows))
    offer = next((o for o in rows.offer_text if o), None)
    if offer:
        parts.append(f"<div class='meta'>{html.escape(offer)}</div>")
    return f"<td{' class=low' if best else ''}>{''.join(parts)}</td>"


body = []
for (sku_id, code, name), rows in df.groupby(["sku_id", "sku_code", "sku"], sort=False):
    live = rows[rows.status == "ok"]
    # With one platform there is nothing to be cheaper than.
    cheapest = live.selling_price.min() if live.platform.nunique() > 1 else None
    cells = "".join(cell(rows[rows.platform == p], cheapest) for p in f.platforms)
    body.append(f"<tr><th scope='row'>{html.escape(name)}<div class='meta'>{html.escape(code)}</div></th>{cells}</tr>")
st.html(f"""<style>
.pw {{ width:100%; border-collapse:collapse; font-size:14px; line-height:1.45; }}
.pw th, .pw td {{ text-align:left; vertical-align:top; padding:10px 14px 10px 10px; border-bottom:1px solid #e3e3e3; font-weight:400; }}
.pw thead th {{ color:#666; border-bottom:1px solid #999; }}
.pw tbody th {{ font-weight:600; min-width:200px; }}
.pw .price {{ font-size:18px; font-weight:600; font-variant-numeric:tabular-nums; white-space:nowrap; }}
.pw .meta, .pw .none {{ color:#666; font-size:12px; font-weight:400; }}
.pw .low {{ background:#eef5fd; }}
.pw .best {{ font-size:11px; font-weight:600; color:#0f4a96; margin-left:4px; }}
.pw summary {{ cursor:pointer; color:#1b64be; font-size:12px; }}
.pw details div {{ font-size:12px; }}
.pwwrap {{ overflow-x:auto; }}
</style><div class="pwwrap"><table class="pw"><thead><tr><th>SKU</th>{''.join(f'<th>{NAMES[p]}</th>' for p in f.platforms)}</tr></thead>
<tbody>{''.join(body)}</tbody></table></div>""")
st.caption("Quick commerce shows the lowest price across pincodes. Times are IST. Prices are before bank offers and coupons.")

with st.expander("Every listing and pincode"):
    table(df[["sku_code", "sku", "platform_name", "city", "pincode", "status", "selling_price", "day_ago_price", "mrp",
              "seller", "offer_text", "checked_at"]].rename(columns={"platform_name": "platform", "checked_at": "checked (IST)"}),
          "current_prices")
