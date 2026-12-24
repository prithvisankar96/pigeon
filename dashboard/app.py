"""streamlit run dashboard/app.py"""
from __future__ import annotations

import hmac
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import env  # noqa: E402
from dashboard.common import close_session, sidebar_filters  # noqa: E402

st.set_page_config(page_title="Pigeon Price Watch", page_icon=":material/monitoring:", layout="wide")


def signed_in() -> bool:
    password = env("DASHBOARD_PASSWORD")
    if not password:
        st.error("Set DASHBOARD_PASSWORD in .env, then restart the dashboard.")
        return False
    if st.session_state.get("signed_in"):
        return True
    with st.form("sign_in"):
        st.subheader("Pigeon Price Watch")
        attempt = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in"):
            if hmac.compare_digest(attempt.encode(), password.encode()):
                st.session_state.signed_in = True
                st.rerun()
            st.error("Wrong password.")
    return False


# The folder is not called pages/ on purpose: Streamlit serves a pages/ folder by itself, without the
# sign-in check below. Pages are registered before the sign-in check, so a link from Slack still lands on its page after it.
pages = [
    st.Page("views/overview.py", title="Overview", icon=":material/grid_view:", url_path="overview", default=True),
    st.Page("views/sku_detail.py", title="SKU detail", icon=":material/show_chart:", url_path="sku_detail"),
    st.Page("views/price_wars.py", title="Price wars", icon=":material/trending_down:", url_path="price_wars"),
    st.Page("views/scraper_health.py", title="Scraper health", icon=":material/monitor_heart:", url_path="scraper_health"),
    st.Page("views/settings.py", title="Settings", icon=":material/tune:", url_path="settings"),
]
page = st.navigation(pages, position="sidebar" if st.session_state.get("signed_in") else "hidden")
if signed_in():
    try:
        st.session_state.filters = sidebar_filters()
        if st.session_state.filters.simulated:
            st.warning("Simulated data. These prices come from the simulator, not from any platform.", icon=":material/science:")
        page.run()
    finally:
        close_session()
