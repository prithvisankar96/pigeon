"""Shared by every page: session, filters, tables and time formatting."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import select

from app import queries
from app.config import get_settings
from app.db.models import Location, Sku
from app.db.session import new_session
from app.timeutil import IST, utcnow

settings = get_settings()
NAMES = {code: cfg.name for code, cfg in settings.platforms.items()}


@dataclass
class Filters:
    simulated: bool
    start: datetime
    end: datetime
    platforms: list[str]
    cities: list[str]
    sku_ids: list[int]
    now: datetime          # the last moment there is data for, so an old simulation still shows prices


def open_session():
    """A database session for this run of the page. Closed by app.py when the page has rendered."""
    if "db" not in st.session_state or st.session_state.db is None:
        st.session_state.db = new_session()
    return st.session_state.db


def close_session() -> None:
    if st.session_state.get("db") is not None:
        st.session_state.db.close()
        st.session_state.db = None


def sidebar_filters() -> Filters:
    s = open_session()
    have_live, have_sim = queries.has_data(s, False), queries.has_data(s, True)
    with st.sidebar:
        options = ["Live", "Simulated"]
        wanted = st.query_params.get("data")
        index = 1 if wanted == "simulated" or (wanted is None and have_sim and not have_live) else 0
        data = st.radio("Data", options, index=index, horizontal=True, key="f_data",
                        help="Simulated prices come from the price simulator. They never mix with live ones.")
        simulated = data == "Simulated"
        today = utcnow().astimezone(IST).date()
        picked = st.date_input("Dates (IST)", (today - timedelta(days=6), today), max_value=today, key="f_dates")
        first, last = (picked if len(picked) == 2 else (picked[0], picked[0])) if isinstance(picked, tuple) else (picked, picked)
        platforms = st.multiselect("Platforms", list(NAMES), format_func=NAMES.get, placeholder="All platforms", key="f_platforms")
        all_cities = list(dict.fromkeys(s.scalars(select(Location.city).where(Location.active).order_by(Location.id))))
        cities = st.multiselect("Cities", all_cities, placeholder="All cities", key="f_cities")
        skus = {k.id: k.name for k in s.scalars(select(Sku).where(Sku.active, Sku.is_simulated.is_(simulated)).order_by(Sku.name))}
        sku_ids = st.multiselect("SKUs", list(skus), format_func=skus.get, placeholder="All SKUs", key=f"f_skus_{simulated}")
    start = datetime.combine(first, time(), IST)
    end = datetime.combine(last + timedelta(days=1), time(), IST)
    return Filters(simulated, start, end, platforms or list(NAMES), cities or all_cities, sku_ids or list(skus), utcnow())


def sku_names(s, simulated: bool) -> dict[int, str]:
    return {k.id: k.name for k in s.scalars(
        select(Sku).where(Sku.active, Sku.is_simulated.is_(simulated)).order_by(Sku.name))}


def ist_text(value) -> str | None:
    """Sortable IST text for table cells."""
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).tz_convert(IST).strftime("%Y-%m-%d %H:%M")


def table(df: pd.DataFrame, name: str, *, empty: str = "Nothing to show for these filters.", **kwargs):
    """A table with IST times and a CSV download."""
    if df.empty:
        st.caption(empty)
        return None
    df = df.copy()
    for col in df.columns:
        if isinstance(df[col].dtype, pd.DatetimeTZDtype):
            df[col] = df[col].map(ist_text)
    result = st.dataframe(df, hide_index=True, width="stretch", **kwargs)
    st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8-sig"), f"{name}.csv", "text/csv", key=f"csv_{name}")
    return result
