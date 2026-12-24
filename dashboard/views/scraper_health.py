from datetime import timedelta

import pandas as pd
import streamlit as st

from app import queries
from app.timeutil import fmt_duration, fmt_ist
from dashboard.charts import success_chart
from dashboard.common import NAMES, open_session, settings, table

f, s = st.session_state.filters, open_session()
st.title("Scraper health")
day_ago = f.now - timedelta(hours=24)
runs = queries.runs(s, f.simulated, day_ago)
runs = runs[runs.platform.isin(f.platforms)]
last_ok = queries.last_ok_per_platform(s, f.simulated).set_index("platform").last_ok_at

for column, platform in zip(st.columns(len(f.platforms)), f.platforms):
    ok_at = last_ok.get(platform)
    rows = runs[runs.platform == platform]
    with column:
        if ok_at is None or pd.isna(ok_at):
            st.metric(NAMES[platform], "Never checked")
            continue
        rate = rows.succeeded.sum() / rows.attempted.sum() * 100 if rows.attempted.sum() else None
        st.metric(NAMES[platform], f"{rate:.0f}%" if rate is not None else "No runs", help="Successful checks in the last 24 hours")
        minutes = (f.now - ok_at.to_pydatetime()).total_seconds() / 60
        late = minutes > settings.alerts["health_no_ok_minutes"]
        st.caption(f"{':material/warning: ' if late else ''}Last good check {fmt_ist(ok_at.to_pydatetime())}, {fmt_duration(minutes)} ago")

st.subheader("Success rate per run, last 24 hours")
if runs.empty:
    st.info("No finished runs in the last 24 hours.")
else:
    st.plotly_chart(success_chart(runs, NAMES, settings.alerts["health_min_success_pct"]), width="stretch", config={"displaylogo": False})
    st.caption("A sold-out product, or one not delivered to a pincode, counts as a successful check: the page was read.")
    with st.expander("Run log"):
        table(runs.sort_values("started_at", ascending=False).rename(columns={"started_at": "started (IST)", "finished_at": "finished (IST)"}), "runs")

st.subheader("Failing listings")
failing = queries.failing_listings(s, f.simulated, f.now)
failing = failing[failing.platform_name.isin([NAMES[p] for p in f.platforms])]
table(failing.rename(columns={"platform_name": "platform", "status": "last status", "checked_at": "checked (IST)", "priced_at": "last good price (IST)"}),
      "failing", empty="Every listing passed its last check.")

st.subheader("Waiting for review")
st.caption("Suspect: the price moved more than 60% or is above MRP. Listing mismatch: the page title no longer names the brand. "
           "If a suspect price is real, run `make accept OBS=<observation>` and detection picks it up.")
review = queries.needs_review(s, f.simulated, f.start)
table(review.rename(columns={"observed_at": "checked (IST)"}), "review", empty="Nothing to review.")
