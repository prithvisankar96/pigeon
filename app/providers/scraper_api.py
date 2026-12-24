"""Any scraping API that takes a URL and returns rendered HTML.

Set SCRAPER_API_URL_TEMPLATE to the vendor's URL format and SCRAPER_API_KEY to the key; nothing else
changes. .env.example has the format for Scrape.do, the vendor on trial for Amazon. The pincode goes
in the URL, and the Amazon adapter rejects a page that shows another one.
"""
from __future__ import annotations

from urllib.parse import quote

import httpx

from app.config import env
from app.providers.base import FetchResult, ProviderNotConfigured, ScreenshotUnsupported


class ScraperApiProvider:
    name = "scraper_api"

    def __init__(self, timeout_seconds: float = 30):
        self.template, self.key = env("SCRAPER_API_URL_TEMPLATE"), env("SCRAPER_API_KEY")
        if "{url}" not in self.template:
            raise ProviderNotConfigured(
                "provider 'scraper_api' needs SCRAPER_API_URL_TEMPLATE with a {url} placeholder in .env")
        self.client = httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True)

    async def get(self, url, *, platform, location, set_location=None, **_) -> FetchResult:
        target = self.template.replace("{key}", quote(self.key, safe="")) \
            .replace("{pincode}", location.pincode).replace("{url}", quote(url, safe=""))
        try:
            response = await self.client.get(target)
        except httpx.TimeoutException:
            return FetchResult(error="timeout", note="scraping API timed out")
        except httpx.HTTPError as exc:
            return FetchResult(error="blocked", note=type(exc).__name__)  # the URL carries the key
        if response.status_code in (401, 402):  # ours to fix, not the platform blocking us
            return FetchResult(error="blocked", note="the scraping API refused the key or is out of credits")
        if response.status_code in (400, 403, 429) or response.status_code >= 500:
            return FetchResult(error="blocked", note=f"scraping API answered {response.status_code}")
        return FetchResult(html=response.text, http_status=response.status_code, final_url=url)

    async def screenshot(self, url, *, platform, location, set_location=None, place="") -> bytes:
        raise ScreenshotUnsupported("the scraping API returns HTML only")

    async def reset(self, platform, location) -> None:
        pass  # the vendor rotates its own proxies

    async def close(self) -> None:
        await self.client.aclose()
