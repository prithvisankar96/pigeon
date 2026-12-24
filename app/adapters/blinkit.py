"""Blinkit product page.

UNVERIFIED: Blinkit's Cloudflare blocks datacenter addresses, so this adapter was written without
ever seeing a live response. Run `make check` through a residential proxy, save the real JSON into
tests/fixtures/, and correct the names below. Until then expect status `blocked` or `parse_error`,
never a wrong price: nothing is read unless the product ID matches.
"""
from __future__ import annotations

import json

from app.adapters.base import CheckResult, WebAdapter, money, squash
from app.providers.base import FetchResult
from app.providers.playwright_provider import LocationFailed, LocationNotServiceable

HOME = "https://blinkit.com/"
PRODUCT_API = "/v1/layout/product/"
BLOCK_MARKERS = ("you have been blocked", "Just a moment...", "cf-challenge")


def _find_item(node, product_id: str) -> dict | None:
    """The cart item for this product: it has the ID, the price and the MRP side by side."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if str(current.get("product_id")) == product_id and "price" in current:
                return current
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return None


def parse(page: FetchResult, product_id: str) -> CheckResult:
    if page.http_status in (403, 429, 503) or any(m in (page.html or "") for m in BLOCK_MARKERS):
        return CheckResult(status="blocked", note="Cloudflare block page")
    if page.http_status == 404:
        return CheckResult(status="not_found")
    if not page.json_text:
        return CheckResult(status="parse_error", note="the page loaded no product JSON")
    item = _find_item(json.loads(page.json_text), product_id)
    if item is None:
        return CheckResult(status="not_serviceable", note="product not sold at this location")
    result = CheckResult(status="ok", title=squash(item.get("product_name") or item.get("name")),
                         mrp=money(item.get("mrp")))
    if item.get("inventory") == 0 or item.get("is_sold_out"):
        result.status, result.in_stock = "out_of_stock", False
        return result
    result.selling_price, result.in_stock = money(item.get("price")), True
    if result.selling_price is None:
        result.status, result.note = "parse_error", "no price in product JSON"
    return result


class BlinkitAdapter(WebAdapter):
    platform = "blinkit"

    def request_options(self, listing) -> dict:
        return {"capture": lambda url: f"{PRODUCT_API}{listing.external_id}" in url}

    def parse(self, page: FetchResult, listing) -> CheckResult:
        return parse(page, listing.external_id)

    async def set_location(self, page, location) -> None:
        response = await page.goto(HOME, wait_until="domcontentloaded")
        if response and response.status in (403, 429, 503):
            raise LocationFailed(f"Blinkit blocked this address (HTTP {response.status})")
        try:
            box = page.get_by_placeholder("search delivery location").first
            await box.fill(location.pincode, timeout=15000)
            await page.locator('[class*="LocationSearchList"]').first.click(timeout=10000)
            await page.wait_for_timeout(2000)
            text = await page.evaluate("document.body.innerText.slice(0, 600)")
        except Exception as exc:
            raise LocationFailed(f"could not set Blinkit pincode {location.pincode}: {type(exc).__name__}") from exc
        if "not available" in text.lower():
            raise LocationNotServiceable(f"Blinkit does not deliver to {location.pincode}")
