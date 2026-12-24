"""Flipkart product page. Reads the JSON state embedded in the page, not the DOM: class names on
Flipkart are generated and change often. Every path is in this file."""
from __future__ import annotations

import json
import re

from app.adapters.base import CheckResult, WebAdapter, money, squash
from app.providers.base import FetchResult
from app.timeutil import fmt_inr

STATE_MARKER = "window.__INITIAL_STATE__"
SELLER_LABEL = re.compile(r"(?:Sold By|Seller:)\s+(.+)", re.I)
BLOCK_MARKERS = ("Are you a human?", "captcha", "Access Denied")


def _dig(data, *path):
    for key in path:
        if isinstance(data, dict):
            data = data.get(key)
        elif isinstance(data, list) and isinstance(key, int) and len(data) > key:
            data = data[key]
        else:
            return None
    return data


def embedded_state(html: str) -> dict | None:
    start = html.find(STATE_MARKER)
    if start < 0:
        return None
    start = html.find("{", start)
    return json.JSONDecoder().raw_decode(html[start:])[0]


def _texts(node):
    """Every string in the widgets, with the path that leads to it."""
    stack = [(node, "")]
    while stack:
        current, here = stack.pop()
        if isinstance(current, dict):
            stack.extend((v, f"{here}.{k}") for k, v in current.items())
        elif isinstance(current, list):
            stack.extend((v, here) for v in current)
        elif isinstance(current, str):
            yield here, current.strip()


def _seller(state: dict) -> str | None:
    """'Sold By X' or 'Seller: X' in the delivery widget, whose version suffix varies by page."""
    for path, text in _texts(_dig(state, "multiWidgetState", "widgetsData")):
        if "delivery_widget_seller" in path and (match := SELLER_LABEL.match(text)):
            return squash(match[1])
    return None


def parse(page: FetchResult, fsn: str) -> CheckResult:
    html = page.html or ""
    if page.http_status in (403, 429, 503, 529) or "/account/login" in (page.final_url or ""):
        return CheckResult(status="blocked", note=f"HTTP {page.http_status}")
    if page.http_status == 404:
        return CheckResult(status="not_found")
    state = embedded_state(html)
    if state is None:
        blocked = any(m.lower() in html.lower() for m in BLOCK_MARKERS) or len(html) < 5000
        return CheckResult(status="blocked" if blocked else "parse_error", note="no embedded state")

    context = _dig(state, "multiWidgetState", "pageDataResponse", "pageContext") or {}
    psi = _dig(context, "fdpEventTracking", "events", "psi") or {}
    prices, listing = psi.get("ppd"), psi.get("pls") or {}
    schema = _dig(state, "multiWidgetState", "pageDataResponse", "seoData", "schema", 0) or {}
    title = squash(schema.get("name") or _dig(context, "titles", "title"))
    if not prices and not title:
        return CheckResult(status="not_found", note="Flipkart shows an empty product page")
    if context.get("productId") and context["productId"] != fsn:
        return CheckResult(status="listing_mismatch", title=title, note=f"page shows {context['productId']}")

    result = CheckResult(status="ok", title=title, mrp=money((prices or {}).get("mrp")), seller=_seller(state),
                         offer_text=_offer(prices or {}))
    available = listing.get("isAvailable")
    stock = str(listing.get("availabilityStatus") or "").upper()
    price = money((prices or {}).get("finalPrice"))  # before bank offers; nepPrice is after them
    if available is False or (stock and stock not in ("IN_STOCK", "LOW_STOCK")):
        result.status, result.in_stock = "out_of_stock", False
    elif price is None:
        result.status, result.note = "parse_error", "no price in embedded state"
    else:
        result.selling_price, result.in_stock = price, True
    return result


def _offer(prices: dict) -> str | None:
    """Flipkart's own price after bank offers. Text only: V0 doesn't fold it into the price."""
    after, price = money(prices.get("nepPrice")), money(prices.get("finalPrice"))
    return f"{fmt_inr(after)} with bank offer" if after and price and after < price else None


class FlipkartAdapter(WebAdapter):
    platform = "flipkart"
    sets_location = False  # the page shows price, stock and seller without a pincode

    def parse(self, page: FetchResult, listing) -> CheckResult:
        return parse(page, listing.external_id)
