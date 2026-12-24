"""Runs an Apify actor per platform and hands its first dataset item to the adapter as JSON.

Actors differ in input and output, so an actor needs a small mapping in the platform's adapter
before use. None is configured in V0.
"""
from __future__ import annotations

import json

import httpx

from app.config import env
from app.providers.base import FetchResult, ProviderNotConfigured, ScreenshotUnsupported


class ApifyProvider:
    name = "apify"

    def __init__(self, actors: dict[str, str], timeout_seconds: float = 120):
        self.actors, self.token = actors, env("APIFY_TOKEN")
        if not self.token or not actors:
            raise ProviderNotConfigured("provider 'apify' needs APIFY_TOKEN in .env and apify.actors in settings.yaml")
        self.client = httpx.AsyncClient(timeout=timeout_seconds,
                                        headers={"Authorization": f"Bearer {self.token}"})

    async def get(self, url, *, platform, location, set_location=None, **_) -> FetchResult:
        actor = self.actors[platform].replace("/", "~")
        try:
            response = await self.client.post(
                f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items",
                json={"startUrls": [{"url": url}], "pincode": location.pincode, "maxItems": 1})
            response.raise_for_status()
            items = response.json()
        except httpx.TimeoutException:
            return FetchResult(error="timeout", note="Apify actor timed out")
        except httpx.HTTPError as exc:
            return FetchResult(error="blocked", note=f"Apify: {type(exc).__name__}")
        if not items:
            return FetchResult(error="blocked", note="Apify actor returned nothing")
        return FetchResult(json_text=json.dumps(items[0]), http_status=200, final_url=url)

    async def screenshot(self, url, *, platform, location, set_location=None, place="") -> bytes:
        raise ScreenshotUnsupported("Apify actors return data only")

    async def reset(self, platform, location) -> None:
        pass

    async def close(self) -> None:
        await self.client.aclose()
