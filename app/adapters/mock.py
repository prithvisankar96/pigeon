"""Reads prices from a simulated world instead of a website."""
from __future__ import annotations

import io
import json
from collections.abc import Callable
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from app.adapters.base import CheckResult, money
from app.db.models import Listing, Location
from app.timeutil import fmt_inr, fmt_ist

FONT = "DejaVuSans.ttf"
FONT_BOLD = "DejaVuSans-Bold.ttf"


def _font(name: str, size: int):
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size)


class MockAdapter:
    def __init__(self, platform: str, world, clock: Callable[[], datetime]):
        self.platform = platform
        self.world = world      # needs .state(platform, city, at) -> dict
        self.clock = clock

    def check(self, listing: Listing, location: Location) -> CheckResult:
        state = self.world.state(self.platform, location.city, self.clock())
        status = state.get("status", "ok")
        if status != "ok":
            return CheckResult(status=status, provider="mock", note="simulated failure")
        in_stock = state.get("in_stock", True)
        return CheckResult(
            status="ok" if in_stock else "out_of_stock", selling_price=money(state["price"]),
            mrp=money(state.get("mrp") or listing.sku.mrp), in_stock=in_stock,
            seller=state.get("seller"), offer_text=state.get("offer"),
            title=state.get("title", listing.sku.name),
            raw=json.dumps({"simulated": True, "platform": self.platform, "city": location.city,
                            **{k: str(v) for k, v in state.items()}}),
            raw_ext="json", provider="mock",
        )

    async def fetch(self, listing: Listing, location: Location) -> CheckResult:
        return self.check(listing, location)

    def picture(self, listing: Listing, location: Location) -> bytes:
        """A stand-in product page, marked as simulated so it can't pass for real evidence."""
        now, r = self.clock(), self.check(listing, location)
        img = Image.new("RGB", (900, 480), "white")
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, 900, 44), fill="#1f2937")
        d.text((16, 12), f"Captured {fmt_ist(now)}  |  {self.platform}  |  {location.city} {location.pincode}",
               fill="white", font=_font(FONT_BOLD, 16))
        d.rectangle((40, 90, 320, 370), outline="#9ca3af", width=2)
        d.text((112, 220), "product image", fill="#9ca3af", font=_font(FONT, 18))
        d.text((360, 100), (r.title or "")[:44], fill="#111827", font=_font(FONT_BOLD, 20))
        d.text((360, 150), fmt_inr(r.selling_price), fill="#111827", font=_font(FONT_BOLD, 44))
        d.text((360, 214), f"MRP {fmt_inr(r.mrp)}", fill="#6b7280", font=_font(FONT, 18))
        d.text((360, 250), "In stock" if r.in_stock else "Out of stock", fill="#374151", font=_font(FONT, 18))
        if r.seller:
            d.text((360, 284), f"Sold by {r.seller}", fill="#374151", font=_font(FONT, 18))
        d.rectangle((0, 420, 900, 480), fill="#fde68a")
        d.text((16, 438), "SIMULATED DATA. Not a real platform page.", fill="#78350f", font=_font(FONT_BOLD, 20))
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        return out.getvalue()

    async def screenshot(self, listing: Listing, location: Location) -> bytes:
        return self.picture(listing, location)
