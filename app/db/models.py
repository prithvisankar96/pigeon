"""The PRD's ten tables, plus `drop_candidates`.

`drop_candidates` holds drops waiting for their recheck. Keeping them in the database means a
worker restart loses no recheck, and a price that reverted stays on record as a glitch.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY, BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric,
    Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Money = Numeric(10, 2)
Timestamp = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class Sku(Base):
    __tablename__ = "skus"
    id: Mapped[int] = mapped_column(primary_key=True)
    sku_code: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    mrp: Mapped[Decimal | None] = mapped_column(Money)
    reference_price: Mapped[Decimal | None] = mapped_column(Money)
    title_keyword: Mapped[str | None] = mapped_column(Text, server_default="Pigeon")
    active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("true"))
    # Simulator SKUs share the tables but never mix with live data in a view, alert or report.
    is_simulated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    listings: Mapped[list["Listing"]] = relationship(back_populates="sku")


class Platform(Base):
    __tablename__ = "platforms"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    interval_minutes: Mapped[int] = mapped_column(Integer)
    __table_args__ = (
        CheckConstraint("kind in ('marketplace','quick_commerce')", name="platforms_kind_check"),
    )


class Location(Base):
    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    city: Mapped[str] = mapped_column(Text)
    pincode: Mapped[str] = mapped_column(Text, unique=True)
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    is_marketplace_default: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("true"))


class Listing(Base):
    __tablename__ = "listings"
    id: Mapped[int] = mapped_column(primary_key=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    platform_code: Mapped[str] = mapped_column(ForeignKey("platforms.code"))
    external_id: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    active: Mapped[bool | None] = mapped_column(Boolean, server_default=text("true"))
    sku: Mapped[Sku] = relationship(back_populates="listings", lazy="joined")
    platform: Mapped[Platform] = relationship(lazy="joined")
    __table_args__ = (UniqueConstraint("platform_code", "external_id"),)


class ScrapeRun(Base):
    __tablename__ = "scrape_runs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    platform_code: Mapped[str | None] = mapped_column(ForeignKey("platforms.code"))
    started_at: Mapped[datetime] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)
    attempted: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    succeeded: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    failed: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    blocked: Mapped[int | None] = mapped_column(Integer, server_default=text("0"))
    is_simulated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class Observation(Base):
    __tablename__ = "observations"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    observed_at: Mapped[datetime] = mapped_column(Timestamp)
    status: Mapped[str] = mapped_column(Text)
    selling_price: Mapped[Decimal | None] = mapped_column(Money)
    mrp: Mapped[Decimal | None] = mapped_column(Money)
    in_stock: Mapped[bool | None] = mapped_column(Boolean)
    seller: Mapped[str | None] = mapped_column(Text)
    offer_text: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    raw_ref: Mapped[str | None] = mapped_column(Text)
    screenshot_ref: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    is_recheck: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    scrape_run_id: Mapped[int | None] = mapped_column(ForeignKey("scrape_runs.id"))
    __table_args__ = (
        Index("ix_observations_series", "listing_id", "location_id", text("observed_at DESC")),
        Index("ix_observations_observed_at", "observed_at"),
    )


class Episode(Base):
    __tablename__ = "episodes"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    started_at: Mapped[datetime] = mapped_column(Timestamp)
    closed_at: Mapped[datetime | None] = mapped_column(Timestamp)
    status: Mapped[str] = mapped_column(Text, server_default="open")
    leader_platform: Mapped[str | None] = mapped_column(ForeignKey("platforms.code"))
    confidence: Mapped[str | None] = mapped_column(Text)
    confidence_reason: Mapped[str | None] = mapped_column(Text)
    price_before: Mapped[Decimal | None] = mapped_column(Money)
    lowest_price: Mapped[Decimal | None] = mapped_column(Money)
    sku: Mapped[Sku] = relationship(lazy="joined")
    participants: Mapped[list["EpisodeParticipant"]] = relationship(
        order_by="EpisodeParticipant.window_end", cascade="all, delete-orphan"
    )
    __table_args__ = (
        # One open price war per SKU, enforced by the database.
        Index("uq_episodes_open_sku", "sku_id", unique=True, postgresql_where=text("status = 'open'")),
    )


class PriceEvent(Base):
    __tablename__ = "price_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    kind: Mapped[str] = mapped_column(Text)
    old_price: Mapped[Decimal | None] = mapped_column(Money)
    new_price: Mapped[Decimal | None] = mapped_column(Money)
    change_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    old_seller: Mapped[str | None] = mapped_column(Text)
    new_seller: Mapped[str | None] = mapped_column(Text)
    last_seen_old_at: Mapped[datetime | None] = mapped_column(Timestamp)
    first_seen_new_at: Mapped[datetime | None] = mapped_column(Timestamp)
    confirmed_at: Mapped[datetime | None] = mapped_column(Timestamp)
    gap_flag: Mapped[bool | None] = mapped_column(Boolean, server_default=text("false"))
    screenshot_ref: Mapped[str | None] = mapped_column(Text)
    raw_ref: Mapped[str | None] = mapped_column(Text)
    episode_id: Mapped[int | None] = mapped_column(ForeignKey("episodes.id"))
    listing: Mapped[Listing] = relationship(lazy="joined")
    location: Mapped[Location] = relationship(lazy="joined")
    __table_args__ = (
        Index("ix_price_events_episode", "episode_id"),
        Index("ix_price_events_listing", "listing_id", "first_seen_new_at"),
    )

    @property
    def seller_driven(self) -> bool:
        """The seller changed with the price, so the platform may not have funded the drop."""
        return bool(
            self.kind == "drop" and self.old_seller and self.new_seller
            and self.old_seller != self.new_seller
        )


class EpisodeParticipant(Base):
    __tablename__ = "episode_participants"
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id"), primary_key=True)
    platform_code: Mapped[str] = mapped_column(ForeignKey("platforms.code"), primary_key=True)
    role: Mapped[str] = mapped_column(Text)
    first_event_id: Mapped[int | None] = mapped_column(ForeignKey("price_events.id"))
    window_start: Mapped[datetime | None] = mapped_column(Timestamp)
    window_end: Mapped[datetime | None] = mapped_column(Timestamp)
    old_price: Mapped[Decimal | None] = mapped_column(Money)
    new_price: Mapped[Decimal | None] = mapped_column(Money)
    lag_minutes: Mapped[int | None] = mapped_column(Integer)
    cities: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    first_event: Mapped[PriceEvent | None] = relationship(lazy="joined")


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    ref_id: Mapped[int | None] = mapped_column(BigInteger)
    channel: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(Timestamp)
    status: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSONB)


class DropCandidate(Base):
    """A price move seen once and not yet confirmed. state: pending, confirmed, glitch."""
    __tablename__ = "drop_candidates"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    kind: Mapped[str] = mapped_column(Text)  # drop, rise
    baseline_obs_id: Mapped[int] = mapped_column(ForeignKey("observations.id"))
    candidate_obs_id: Mapped[int] = mapped_column(ForeignKey("observations.id"), unique=True)
    recheck_due_at: Mapped[datetime] = mapped_column(Timestamp)
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    gap_flag: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    state: Mapped[str] = mapped_column(Text, server_default="pending")
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(Timestamp)
    baseline: Mapped[Observation] = relationship(foreign_keys=[baseline_obs_id])
    candidate: Mapped[Observation] = relationship(foreign_keys=[candidate_obs_id])
    __table_args__ = (
        Index("uq_drop_candidates_pending", "listing_id", "location_id", unique=True,
              postgresql_where=text("state = 'pending'")),
    )
