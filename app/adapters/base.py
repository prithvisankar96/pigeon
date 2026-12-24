"""One adapter per platform, all returning the same CheckResult.

`fetch` never raises for a failed check: the failure is the result, with a status, so every check
leaves a row in the observation log.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol

from app.db.models import Listing, Location
from app.providers.base import FetchResult, Provider

STATUSES = ("ok", "out_of_stock", "not_serviceable", "not_found", "blocked", "parse_error",
            "timeout", "suspect", "listing_mismatch")
# The scraper did its job, whatever the shelf looked like. Used for success rates.
CONCLUSIVE = ("ok", "out_of_stock", "not_serviceable")


@dataclass
class CheckResult:
    status: str
    selling_price: Decimal | None = None
    mrp: Decimal | None = None
    in_stock: bool | None = None
    seller: str | None = None
    offer_text: str | None = None
    title: str | None = None
    raw: str | None = None
    raw_ext: str = "html"
    provider: str | None = None
    note: str | None = None


class PlatformAdapter(Protocol):
    platform: str

    async def fetch(self, listing: Listing, location: Location) -> CheckResult: ...

    async def screenshot(self, listing: Listing, location: Location) -> bytes: ...


def money(value) -> Decimal | None:
    """'₹1,299.00' -> 1299.00. Anything that isn't a positive price is None, never 0."""
    if value is None:
        return None
    cleaned = re.sub(r"[^\d.]", "", str(value)).strip(".")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        return None
    return amount.quantize(Decimal("0.01")) if amount > 0 else None


def squash(text: str | None, limit: int = 500) -> str | None:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:limit] or None


class WebAdapter:
    """Shared flow for real platforms: fetch the page through the provider, then parse it."""
    platform: str = ""
    # False when the page is read without choosing a delivery pincode. Screenshots then say so.
    sets_location = True

    def __init__(self, provider: Provider):
        self.provider = provider

    def parse(self, page: FetchResult, listing: Listing) -> CheckResult:
        raise NotImplementedError

    async def set_location(self, page, location: Location) -> None:
        """Runs once per browser context. Playwright only."""

    def wrong_place(self, page: FetchResult, location: Location) -> str | None:
        """A note when the page is visibly for another pincode. Its price must not be logged as ours."""
        return None

    def request_options(self, listing: Listing) -> dict:
        return {}

    async def fetch(self, listing: Listing, location: Location) -> CheckResult:
        page = await self.provider.get(
            listing.url, platform=self.platform, location=location,
            set_location=self.set_location, **self.request_options(listing),
        )
        if page.error:
            result = CheckResult(status=page.error, note=page.note)
        else:
            try:
                result = self.parse(page, listing)
                if result.status in ("ok", "out_of_stock") and (note := self.wrong_place(page, location)):
                    result = CheckResult(status="parse_error", title=result.title, note=note)
            except Exception as exc:  # a layout change must still log a row
                result = CheckResult(status="parse_error", note=f"{type(exc).__name__}: {exc}")
        result.raw = page.json_text or page.html
        result.raw_ext = "json" if page.json_text else "html"
        result.provider = self.provider.name
        return result

    async def screenshot(self, listing: Listing, location: Location) -> bytes:
        place = f"{location.city} {location.pincode}" if self.sets_location else "no delivery pincode set"
        return await self.provider.screenshot(
            listing.url, platform=self.platform, location=location, set_location=self.set_location, place=place,
        )
