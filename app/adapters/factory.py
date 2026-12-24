from __future__ import annotations

from app.adapters.amazon import AmazonAdapter
from app.adapters.base import WebAdapter
from app.adapters.blinkit import BlinkitAdapter
from app.adapters.flipkart import FlipkartAdapter
from app.adapters.zepto import ZeptoAdapter
from app.config import Settings
from app.providers.base import Provider

ADAPTERS = {cls.platform: cls for cls in (AmazonAdapter, FlipkartAdapter, BlinkitAdapter, ZeptoAdapter)}


def build_adapters(settings: Settings, platforms=None) -> tuple[dict[str, WebAdapter], list[Provider]]:
    """An adapter per platform. Platforms on the same provider share one instance of it."""
    providers: dict[str, Provider] = {}

    def provider(name: str) -> Provider:
        if name not in providers:
            fetch = settings.fetch
            if name == "playwright":
                from app.providers.playwright_provider import PlaywrightProvider
                providers[name] = PlaywrightProvider(
                    fetch["timeout_seconds"], fetch.get("headless", True),
                    proxied={c for c, cfg in settings.platforms.items() if cfg.proxy})
            elif name == "scraper_api":
                from app.providers.scraper_api import ScraperApiProvider
                providers[name] = ScraperApiProvider(fetch.get("scraper_api_timeout_seconds", 70))
            elif name == "apify":
                from app.providers.apify import ApifyProvider
                providers[name] = ApifyProvider(settings.apify.get("actors") or {})
            else:
                raise ValueError(f"unknown provider {name!r} for live checks")
        return providers[name]

    adapters = {code: ADAPTERS[code](provider(cfg.provider))
                for code, cfg in settings.platforms.items() if platforms is None or code in platforms}
    return adapters, list(providers.values())
