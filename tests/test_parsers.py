"""Adapters against real pages saved from the platforms on 24 Dec 2026.

Blinkit's payload is hand-written, because Blinkit blocked every address available at build time.
"""
import gzip
import json
from decimal import Decimal

import pytest

from app.adapters import amazon, blinkit, flipkart, zepto
from app.adapters.base import money
from app.config import ROOT, external_id_from_url
from app.providers.base import FetchResult
from app.providers.playwright_provider import proxy_settings

FSN, CHOPPER, PVID = "PRCFABZ8HDVTP9TD", "CPREMRHJGJUZJPUK", "115132c8-917b-4081-8690-aa39e9fd9bcb"


def page(name, status=200, **kw):
    html = gzip.open(ROOT / f"tests/fixtures/{name}.html.gz", "rt", encoding="utf-8").read()
    return FetchResult(html=html, http_status=status, **kw)


def edited(name, old, new):
    p = page(name)
    assert old in p.html, "the fixture no longer contains the text this test edits"
    p.html = p.html.replace(old, new)
    return p


def test_amazon_product():
    r = amazon.parse(page("amazon_pdp"))
    assert (r.status, r.selling_price, r.mrp, r.in_stock) == ("ok", 1799, 3195, True)
    assert r.seller == "RetailEZ Pvt Ltd" and r.title.startswith("Pigeon by Stovekraft Cruise 1800 watt")


def test_amazon_failures():
    assert amazon.parse(page("amazon_robot_check")).status == "blocked"
    assert amazon.parse(page("amazon_404", 404)).status == "not_found"
    assert amazon.parse(FetchResult(html="", http_status=503)).status == "blocked"
    assert amazon.parse(FetchResult(html="<html><body>new layout</body></html>", http_status=200)).status == "parse_error"


def test_amazon_out_of_stock():
    html = ('<span id="productTitle">Pigeon kettle</span><div id="availability">Currently unavailable.</div>'
            '<div class="a-price"><span class="a-offscreen">₹999</span></div>')
    r = amazon.parse(FetchResult(html=html, http_status=200))
    assert (r.status, r.in_stock, r.selling_price) == ("out_of_stock", False, None)


def test_amazon_never_borrows_a_price_from_elsewhere_on_the_page():
    html = '<span id="productTitle">Pigeon kettle</span><div class="a-price"><span class="a-offscreen">₹99</span></div>'
    assert amazon.parse(FetchResult(html=html, http_status=200)).status == "parse_error"


@pytest.mark.parametrize("name, fsn, price, mrp, seller, offer", [
    ("flipkart_pdp", FSN, 1869, 2595, "pigeonbystovekraft", "₹1,775 with bank offer"),
    ("flipkart_pdp_chopper", CHOPPER, 253, 545, "Gagandeepsingh01", "₹240 with bank offer"),
])
def test_flipkart_product(name, fsn, price, mrp, seller, offer):
    r = flipkart.parse(page(name), fsn)
    assert (r.status, r.selling_price, r.mrp, r.in_stock) == ("ok", price, mrp, True)
    assert (r.seller, r.offer_text) == (seller, offer) and "Pigeon" in r.title


def test_flipkart_failures():
    assert flipkart.parse(page("flipkart_missing"), "XXXXXXXXXXXXXXXX").status == "not_found"
    assert flipkart.parse(page("flipkart_pdp"), CHOPPER).status == "listing_mismatch"
    login = FetchResult(html="x", http_status=200, final_url="https://www.flipkart.com/account/login?ret=/p")
    assert flipkart.parse(login, FSN).status == "blocked"
    assert flipkart.parse(FetchResult(html="<html>Access Denied</html>", http_status=200), FSN).status == "blocked"


def test_flipkart_out_of_stock():
    r = flipkart.parse(edited("flipkart_pdp", '"availabilityStatus":"IN_STOCK"', '"availabilityStatus":"OUT_OF_STOCK"'), FSN)
    assert (r.status, r.in_stock) == ("out_of_stock", False)


def test_zepto_product_is_in_rupees():
    r = zepto.parse(page("zepto_pdp"), PVID)
    assert (r.status, r.selling_price, r.mrp, r.in_stock) == ("ok", 1289, 2595, True)
    assert r.title == "Pigeon Inox 3L Stainless Steel Induction Base Outer Lid Pressure Cooker"


def test_zepto_failures():
    assert zepto.parse(page("zepto_pdp"), "00000000-0000-0000-0000-000000000000").status == "not_found"
    assert zepto.parse(FetchResult(html="<html>checking your browser</html>", http_status=202), PVID).status == "blocked"
    assert zepto.parse(edited("zepto_pdp", r'\"availableQuantity\":6', r'\"availableQuantity\":0'), PVID).status == "out_of_stock"


def test_blinkit_block_page():
    assert blinkit.parse(page("blinkit_blocked", 403), "1").status == "blocked"
    assert blinkit.parse(page("blinkit_blocked", 200), "1").status == "blocked"


def test_blinkit_assumed_payload():
    def parse(**item):
        body = {"response": {"snippets": [
            {"data": {"atc_action": {"cart_item": {"product_id": 9, "product_name": "Other", "price": 5, "mrp": 9}}}},
            {"data": {"atc_action": {"cart_item": {"product_id": 42, "product_name": "Pigeon Chopper", "price": 249,
                                                   "mrp": 545, "inventory": 3, **item}}}}]}}
        return blinkit.parse(FetchResult(html="<html>", json_text=json.dumps(body), http_status=200), "42")
    assert (parse().status, parse().selling_price, parse().title) == ("ok", 249, "Pigeon Chopper")
    assert parse(inventory=0).status == "out_of_stock"
    assert parse(product_id=43).status == "not_serviceable"


@pytest.mark.parametrize("text, value", [("₹1,299.00", "1299.00"), ("1799", "1799.00"), ("₹0", None), ("", None),
                                         (None, None), ("Rs. 1,03,499", "103499.00")])
def test_money(text, value):
    assert money(text) == (Decimal(value) if value else None)


def test_listing_ids_from_urls():
    assert external_id_from_url("zepto", f"https://www.zepto.com/pn/x/pvid/{PVID}") == PVID
    assert external_id_from_url("blinkit", "https://blinkit.com/prn/pigeon-chopper/prid/12345") == "12345"
    with pytest.raises(ValueError):
        external_id_from_url("blinkit", "https://blinkit.com/s/?q=pigeon")


def test_proxy_session_rotates():
    assert proxy_settings("", "a") is None
    assert proxy_settings("http://user-{session}:p%40ss@gw.example:7000", "ab12") == {
        "server": "http://gw.example:7000", "username": "user-ab12", "password": "p@ss"}
