"""Zepto product page. The page carries its product JSON in the Next.js data stream it loads with;
prices there are in paise. Every path is in this file."""
from __future__ import annotations

import json
import re

from app.adapters.base import CheckResult, WebAdapter, money, squash
from app.providers.base import FetchResult
from app.providers.playwright_provider import LocationFailed, LocationNotServiceable

HOME = "https://www.zepto.com/"
_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
_STORE = '"storeProduct":'


def data_stream(html: str) -> str:
    return "".join(json.loads(chunk) for chunk in _CHUNK.findall(html))


def _enclosing_object(text: str, position: int) -> dict | None:
    """The JSON object that directly contains `position`."""
    depth = 0
    for i in range(position - 1, -1, -1):
        if text[i] == "}":
            depth += 1
        elif text[i] == "{":
            if depth == 0:
                try:
                    return json.JSONDecoder().raw_decode(text[i:])[0]
                except ValueError:
                    return None
            depth -= 1
    return None


def find_product(html: str, variant_id: str) -> dict | None:
    """The page also embeds similar products, so match on this listing's variant ID."""
    stream = data_stream(html)
    for match in re.finditer(re.escape(_STORE), stream):
        block = _enclosing_object(stream, match.start())
        if block and (block.get("productVariant") or {}).get("id") == variant_id:
            return block
    return None


def is_ready(html: str) -> bool:
    return "__next_f" in html


def _paise(value):
    return money(value / 100) if isinstance(value, (int, float)) else None


def parse(page: FetchResult, variant_id: str) -> CheckResult:
    html = page.html or ""
    if page.http_status == 404:
        return CheckResult(status="not_found")
    if page.http_status in (403, 429, 503) or not is_ready(html):
        return CheckResult(status="blocked", note="browser check page")
    block = find_product(html, variant_id)
    if block is None:
        if variant_id in html:
            return CheckResult(status="not_serviceable", note="product not sold at this location")
        return CheckResult(status="not_found")
    store, product = block.get("storeProduct"), block.get("product") or {}
    title = squash(product.get("name"))
    brand = squash(product.get("brand"))
    if brand and title and brand.split()[0].lower() not in title.lower():
        title = f"{brand} {title}"
    if not store:
        return CheckResult(status="not_serviceable", title=title, note="no store carries it here")
    result = CheckResult(status="ok", title=title, mrp=_paise(store.get("mrp")))
    price = _paise(store.get("discountedSellingPrice") or store.get("sellingPrice"))
    quantity = store.get("availableQuantity")
    if store.get("outOfStock") or quantity == 0:
        result.status, result.in_stock = "out_of_stock", False
    elif price is None:
        result.status, result.note = "parse_error", "no price in page data"
    else:
        result.selling_price, result.in_stock = price, True
    return result


class ZeptoAdapter(WebAdapter):
    platform = "zepto"

    def request_options(self, listing) -> dict:
        return {"ready": is_ready}

    def parse(self, page: FetchResult, listing) -> CheckResult:
        return parse(page, listing.external_id)

    async def set_location(self, page, location) -> None:
        await page.goto(HOME, wait_until="domcontentloaded")
        try:
            await page.get_by_text("Select Location").first.click(timeout=20000)
            await page.get_by_placeholder("Search a new address").first.fill(location.pincode)
            match = page.locator('[data-testid="address-search-item"]').filter(has_text=location.pincode)
            async with page.expect_response(lambda r: "customer/address/location" in r.url, timeout=15000):
                await match.first.click(timeout=10000)
            for _ in range(15):
                cookies = {c["name"]: c["value"] for c in await page.context.cookies(HOME)}
                if "serviceability" in cookies:
                    break
                await page.wait_for_timeout(500)
        except Exception as exc:
            raise LocationFailed(f"could not set Zepto pincode {location.pincode}: {type(exc).__name__}") from exc
        store = cookies.get("serviceability", "")
        if not store:
            raise LocationFailed(f"Zepto did not confirm pincode {location.pincode}")
        if "%22serviceable%22%3Atrue" not in store:
            raise LocationNotServiceable(f"Zepto does not deliver to {location.pincode}")
