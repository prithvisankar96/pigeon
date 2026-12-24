"""Amazon.in product page. Every selector is in this file."""
from __future__ import annotations

import re

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from selectolax.lexbor import LexborHTMLParser

from app.adapters.base import CheckResult, WebAdapter, money, squash
from app.providers.base import FetchResult
from app.providers.playwright_provider import LocationFailed

HOME = "https://www.amazon.in/"
TITLE = "#productTitle"
# The buy box price only. Prices elsewhere on the page belong to other sellers or other products.
PRICE = ("#corePriceDisplay_desktop_feature_div .priceToPay", "#corePrice_feature_div .a-price .a-offscreen",
         "#apex_desktop .priceToPay", "#twister-plus-price-data-price")
MRP = ("#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen", "#corePrice_desktop .basisPrice .a-offscreen")
AVAILABILITY = "#availability"
ADD_TO_CART = "#add-to-cart-button"
SELLER = ("#sellerProfileTriggerId", "#merchantInfoFeature_feature_div .offer-display-feature-text-message")
COUPON = ("[id^=couponText]", ".couponLabelText", "#couponBadgeRegularVpc")
DELIVERY = ("#contextualIngressPtLabel_deliveryShortLine", "#glow-ingress-line2", "#glow-ingress-line1")
ROBOT = ("/errors/validateCaptcha", "Type the characters you see in this image", "api-services-support@amazon.com",
         "Click the button below to continue shopping")
OUT_OF_STOCK = re.compile(r"currently unavailable|temporarily out of stock|out of stock", re.I)
_NOISE = re.compile(r"\{.*", re.S)  # Amazon puts inline JSON inside #availability


def _first(tree, selectors) -> str | None:
    for selector in (selectors,) if isinstance(selectors, str) else selectors:
        node = tree.css_first(selector)
        if node and (text := squash(node.text() or node.attributes.get("value"))):
            return text
    return None


def parse(page: FetchResult) -> CheckResult:
    html = page.html or ""
    if page.http_status == 404:
        return CheckResult(status="not_found")
    if page.http_status in (403, 429, 503) or any(marker in html for marker in ROBOT):
        return CheckResult(status="blocked", note="robot check")
    tree = LexborHTMLParser(html)
    title = _first(tree, TITLE)
    if not title:
        return CheckResult(status="parse_error", note="no product title")

    price = next((p for sel in PRICE if (p := money(_first(tree, sel)))), None)
    availability = _NOISE.sub("", _first(tree, AVAILABILITY) or "").strip()
    has_cart = tree.css_first(ADD_TO_CART) is not None
    result = CheckResult(status="ok", title=title, mrp=money(_first(tree, MRP)),
                         seller=_first(tree, SELLER), offer_text=_first(tree, COUPON))
    if OUT_OF_STOCK.search(availability) and not has_cart:
        result.status, result.in_stock = "out_of_stock", False
    elif price is None:
        result.status, result.note = "parse_error", "no buy box price"
    else:
        result.selling_price, result.in_stock = price, True
    return result


def delivery_pincode(html: str) -> str | None:
    """The pincode Amazon says it is delivering to, when the page shows one."""
    tree = LexborHTMLParser(html)
    for selector in DELIVERY:
        if match := re.search(r"\b[1-9]\d{5}\b", _first(tree, selector) or ""):
            return match[0]
    return None


class AmazonAdapter(WebAdapter):
    platform = "amazon"

    def parse(self, page: FetchResult, listing) -> CheckResult:
        return parse(page)

    def wrong_place(self, page: FetchResult, location) -> str | None:
        shown = delivery_pincode(page.html or "")
        return f"page is for pincode {shown}, not {location.pincode}" if shown and shown != location.pincode else None

    async def set_location(self, page, location) -> None:
        await page.goto(HOME, wait_until="domcontentloaded")
        link = page.locator("#nav-global-location-popover-link")
        robot = page.get_by_text("Click the button below to continue shopping")
        try:  # the first answer can be a short redirect page, so wait for whichever page it leads to
            await link.or_(robot).first.wait_for(state="attached", timeout=15000)
        except PlaywrightTimeout as exc:
            raise LocationFailed("Amazon's home page did not load") from exc
        if await robot.count():
            raise LocationFailed("Amazon shows a robot check")
        box = page.locator("#GLUXZipUpdateInput")
        try:
            # The header link does nothing until Amazon's scripts have loaded, so click until it opens.
            for _ in range(4):
                await link.click(timeout=8000)
                try:
                    await box.wait_for(state="visible", timeout=4000)
                    break
                except PlaywrightTimeout:
                    continue
            await box.fill(location.pincode, timeout=3000)
            async with page.expect_response(lambda r: "address-change" in r.url, timeout=10000):
                await page.locator("#GLUXZipUpdate input").first.click(timeout=5000)
            await page.reload(wait_until="domcontentloaded")
            shown = await link.inner_text(timeout=8000)
        except PlaywrightError as exc:
            raise LocationFailed(f"could not set Amazon pincode {location.pincode}: {type(exc).__name__}") from exc
        if location.pincode not in shown:
            raise LocationFailed(f"Amazon shows '{' '.join(shown.split())}', not {location.pincode}")
