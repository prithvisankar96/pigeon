"""Load config files into the database. Safe to re-run: rows are upserted.

A SKU, listing or pincode removed from config is deactivated, never deleted, so its history stays.
"""
from __future__ import annotations

import logging
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings, load_locations, load_skus
from app.db.models import Listing, Location, Platform, Sku

log = logging.getLogger(__name__)


def geocode(pincode: str) -> tuple[float, float]:
    """Pincode centroid from OpenStreetMap. One request a second is the service's limit."""
    response = httpx.get(
        "https://nominatim.openstreetmap.org/search",
        params={"postalcode": pincode, "country": "India", "format": "json", "limit": 1},
        headers={"User-Agent": "price-watch-seed/0.1"},
        timeout=20,
    )
    response.raise_for_status()
    hits = response.json()
    if not hits:
        raise ValueError(f"could not geocode pincode {pincode}; add lat and lng in locations.yaml")
    time.sleep(1.1)
    return float(hits[0]["lat"]), float(hits[0]["lon"])


def seed_platforms(s: Session) -> None:
    for cfg in get_settings().platforms.values():
        s.merge(Platform(code=cfg.code, name=cfg.name, kind=cfg.kind,
                         interval_minutes=cfg.interval_minutes))
    s.flush()


def seed_locations(s: Session) -> int:
    locations, default_pin = load_locations()
    pins = {loc["pincode"] for loc in locations}
    if default_pin not in pins:
        raise ValueError(f"marketplace_default {default_pin} is not in the locations list")
    existing = {row.pincode: row for row in s.scalars(select(Location))}
    for loc in locations:
        row = existing.get(loc["pincode"]) or Location(pincode=loc["pincode"])
        row.city = loc["city"]
        if loc.get("lat") is not None and loc.get("lng") is not None:
            row.lat, row.lng = loc["lat"], loc["lng"]
        elif row.lat is None:
            row.lat, row.lng = geocode(loc["pincode"])
        row.is_marketplace_default = loc["pincode"] == default_pin
        row.active = True
        s.add(row)
    for pincode, row in existing.items():
        if pincode not in pins:
            row.active = row.is_marketplace_default = False
    s.flush()
    return len(locations)


def upsert_sku(s: Session, *, listings: dict[str, tuple[str, str]], sku_code: str, **fields) -> Sku:
    sku = s.scalar(select(Sku).where(Sku.sku_code == sku_code)) or Sku(sku_code=sku_code)
    for key, value in fields.items():
        setattr(sku, key, value)
    sku.active = True
    s.add(sku)
    s.flush()
    keep = set()
    for platform, (external_id, url) in listings.items():
        row = s.scalar(select(Listing).where(Listing.platform_code == platform,
                                             Listing.external_id == external_id))
        if row and row.sku_id != sku.id:
            raise ValueError(f"{platform} listing {external_id} is mapped to two SKUs "
                             f"({row.sku.sku_code} and {sku_code})")
        row = row or Listing(platform_code=platform, external_id=external_id, sku_id=sku.id)
        row.url, row.active = url, True
        s.add(row)
        s.flush()
        keep.add(row.id)
    for row in s.scalars(select(Listing).where(Listing.sku_id == sku.id)):
        if row.id not in keep:
            row.active = False
    return sku


def seed_skus(s: Session) -> tuple[int, int]:
    rows = load_skus()
    codes = {r["sku_code"] for r in rows}
    for sku in s.scalars(select(Sku).where(Sku.is_simulated.is_(False))):
        if sku.sku_code not in codes:
            sku.active = False
            for listing in sku.listings:
                listing.active = False
    for r in rows:
        upsert_sku(s, sku_code=r["sku_code"], name=r["name"], category=r["category"] or None,
                   mrp=r["mrp"] or None, reference_price=r["reference_price"] or None,
                   listings=r["listings"])
    s.flush()
    return len(rows), sum(len(r["listings"]) for r in rows)


def seed_all(s: Session) -> str:
    seed_platforms(s)
    n_locations = seed_locations(s)
    n_skus, n_listings = seed_skus(s)
    return f"Seeded {n_skus} SKUs, {n_listings} listings and {n_locations} pincodes."
