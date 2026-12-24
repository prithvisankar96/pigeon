"""The two vendors on trial, played by local servers: no account and no traffic needed."""
import asyncio
import base64
import gzip
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from app.adapters.amazon import AmazonAdapter, delivery_pincode
from app.adapters.factory import build_adapters
from app.config import ROOT
from app.providers.playwright_provider import PlaywrightProvider
from app.providers.scraper_api import ScraperApiProvider
from app.trial import Keeper, hint, monthly_checks, pick_listings

AMAZON_PAGE = gzip.open(ROOT / "tests/fixtures/amazon_pdp.html.gz").read()   # delivers to Mumbai 400001
LISTING = SimpleNamespace(id=1, external_id="B01GFTEV5Y", url="https://www.amazon.in/dp/B01GFTEV5Y")


def place(pincode):
    return SimpleNamespace(city="X", pincode=pincode, lat=12.9, lng=77.6)


async def serve(answer):
    """A tiny HTTP server. `answer(head) -> (status line, extra headers, body)`."""
    async def handle(reader, writer):
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                status, headers, body = answer(head.decode())
                writer.write(f"HTTP/1.1 {status}\r\n{headers}Content-Type: text/html; charset=utf-8\r\n"
                             f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def scrape_do(monkeypatch, pincode, answer):
    async def go():
        seen = []

        def record(head):
            seen.append(parse_qs(urlsplit(head.split()[1]).query))
            return answer(seen[-1])
        server, port = await serve(record)
        monkeypatch.setenv("SCRAPER_API_KEY", "tok&en")
        monkeypatch.setenv("SCRAPER_API_URL_TEMPLATE", f"http://127.0.0.1:{port}/plugin/amazon/"
                           "?token={key}&geocode=in&zipcode={pincode}&url={url}")
        provider = ScraperApiProvider(5)
        result = await AmazonAdapter(provider).fetch(LISTING, place(pincode))
        await provider.close()
        server.close()
        return result, seen
    return asyncio.run(go())


def test_scrape_do_request_and_page(monkeypatch):
    result, (query,) = scrape_do(monkeypatch, "400001", lambda q: ("200 OK", "", AMAZON_PAGE))
    assert query == {"token": ["tok&en"], "geocode": ["in"], "zipcode": ["400001"], "url": [LISTING.url]}
    assert (result.status, result.selling_price, result.provider) == ("ok", 1799, "scraper_api")


def test_amazon_page_for_another_pincode_is_never_logged_as_a_price(monkeypatch):
    assert delivery_pincode(AMAZON_PAGE.decode()) == "400001"
    result, _ = scrape_do(monkeypatch, "560034", lambda q: ("200 OK", "", AMAZON_PAGE))
    assert (result.status, result.selling_price) == ("parse_error", None)
    assert result.note == "page is for pincode 400001, not 560034"


def test_bad_key_is_named_as_the_cause(monkeypatch):
    result, _ = scrape_do(monkeypatch, "560034", lambda q: ("401 Unauthorized", "", b"{}"))
    assert result.status == "blocked" and "tok" not in result.note
    assert "SCRAPER_API_KEY" in hint([result.note], "amazon")


def test_only_marked_platforms_use_the_proxy(monkeypatch):
    """Chromium must send DataImpulse's login intact, and other platforms must never touch the proxy."""
    async def go():
        logins = []

        def proxy(head):
            line = next((x for x in head.split("\r\n") if x.lower().startswith("proxy-authorization:")), None)
            if line is None:
                return "407 Proxy Authentication Required", 'Proxy-Authenticate: Basic realm="p"\r\n', b""
            logins.append(base64.b64decode(line.split()[-1]).decode())
            return "200 OK", "", b"<html><body>through the proxy</body></html>"
        server, port = await serve(proxy)
        monkeypatch.setenv("PROXY_URL", f"http://user__cr.in;sessid.{{session}}:p%40ss@127.0.0.1:{port}")
        provider = PlaywrightProvider(8, headless=True, proxied={"blinkit"})
        first = await provider.get("http://shop.test/", platform="blinkit", location=place("560034"))
        await provider.reset("blinkit", place("560034"))
        await provider.get("http://shop.test/", platform="blinkit", location=place("560034"))
        used = len(logins)
        await provider.get("http://shop.test/", platform="zepto", location=place("560034"))
        size = provider.bytes_used
        await provider.close()
        server.close()
        return first, logins, used, size
    first, logins, used, size = asyncio.run(go())
    assert "through the proxy" in first.html and size > 0
    assert len(logins) == used                                       # zepto went direct
    assert all(x.startswith("user__cr.in;sessid.") and x.endswith(":p@ss") for x in logins)
    assert len(set(logins)) == 2                                     # a reset gets a new session


def test_shipped_settings_send_only_blinkit_through_the_proxy(settings):
    assert [c for c, cfg in settings.platforms.items() if cfg.proxy] == ["blinkit"]
    _, (provider,) = build_adapters(settings)
    assert provider.proxied == {"blinkit"}


def test_monthly_volume_matches_the_prd(settings):
    assert monthly_checks(settings, "amazon", 10) == 43_200
    assert monthly_checks(settings, "blinkit", 10) == 144_000


def test_trial_links():
    assert [x.external_id for x in pick_listings("blinkit", ["https://blinkit.com/prn/x/prid/77"])] == ["77"]
    assert pick_listings("amazon", ["https://www.amazon.in/dp/B01GFTEV5Y?th=1"])[0].external_id == "B01GFTEV5Y"
    with pytest.raises(SystemExit):
        pick_listings("amazon", ["https://www.amazon.in/s?k=pigeon"])


def test_saved_pages_hide_ip_addresses(tmp_path):
    keep = Keeper(tmp_path / "t")
    keep("a.html", b"Your IP - 203.0.113.9")
    assert (tmp_path / "t/001_a.html").read_bytes() == b"Your IP - 0.0.0.0"
