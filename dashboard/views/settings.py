import pandas as pd
import streamlit as st
from sqlalchemy import select

from app.db.models import Listing, Location, Sku
from dashboard.common import NAMES, open_session, settings, table

f, s = st.session_state.filters, open_session()
st.title("Settings")
st.caption("Read-only. Change the files in `config/`, run `make seed`, then restart the worker.")

st.subheader("Platforms and cadence")
table(pd.DataFrame([{"platform": p.name, "type": p.kind.replace("_", " "), "check every (min)": p.interval_minutes,
                     "provider": p.provider, "concurrency": p.concurrency} for p in settings.platforms.values()]), "platforms")
st.subheader("Thresholds")
table(pd.DataFrame([{"group": g, "setting": k, "value": str(v)} for g in ("detection", "episodes", "alerts", "reports", "evidence", "fetch")
                    for k, v in getattr(settings, g).items()]), "thresholds")
st.subheader("SKUs and listings")
rows = []
for sku in s.scalars(select(Sku).where(Sku.active, Sku.is_simulated.is_(f.simulated)).order_by(Sku.sku_code)):
    ids = {x.platform_code: x.external_id for x in s.scalars(select(Listing).where(Listing.sku_id == sku.id, Listing.active))}
    rows.append({"SKU code": sku.sku_code, "name": sku.name, "category": sku.category, "MRP": float(sku.mrp) if sku.mrp else None,
                 "reference price": float(sku.reference_price) if sku.reference_price else None,
                 **{NAMES[p]: ids.get(p) for p in NAMES}})
table(pd.DataFrame(rows), "skus", empty="No SKUs. Run `make seed`.")
st.subheader("Pincodes")
table(pd.DataFrame([{"city": x.city, "pincode": x.pincode, "lat": float(x.lat), "lng": float(x.lng),
                     "marketplace default": x.is_marketplace_default} for x in s.scalars(select(Location).where(Location.active).order_by(Location.id))]), "pincodes")
