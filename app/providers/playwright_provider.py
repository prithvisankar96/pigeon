"""Chromium through Playwright, with one long-lived browser context per platform and pincode.

The location is set once per context, not on every check. After a block the context is dropped, so
the next try starts clean with a new proxy session.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from urllib.parse import unquote, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

from app.config import env
from app.providers.base import FetchResult
from app.timeutil import fmt_ist, utcnow

log = logging.getLogger(__name__)
HEAVY = {"image", "media", "font"}  # skipped on price checks: proxies bill by the megabyte

BANNER_JS = """(text) => {
  const bar = document.createElement('div');
  bar.textContent = text;
  bar.style.cssText = 'all:initial;display:block;position:relative;z-index:2147483647;width:100%;'
    + 'box-sizing:border-box;background:#111827;color:#fff;font:600 16px/1.5 sans-serif;padding:10px 16px;';
  document.body.prepend(bar);
  window.scrollTo(0, 0);
}"""


class LocationNotServiceable(Exception):
    """The platform doesn't deliver to this pincode."""


class LocationFailed(Exception):
    """The pincode could not be set, so any price read would belong to some other place."""


def proxy_settings(url: str, session: str) -> dict | None:
    if not url:
        return None
    parts = urlsplit(url.replace("{session}", session))
    proxy = {"server": f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")}
    if parts.username:
        proxy |= {"username": unquote(parts.username), "password": unquote(parts.password or "")}
    return proxy


class PlaywrightProvider:
    name = "playwright"

    def __init__(self, timeout_seconds: float = 30, headless: bool = True, proxied: set[str] | None = None):
        self.proxied = proxied or set()
        self.bytes_used = 0          # what a proxy would bill for, near enough
        self.record = None           # trial runs only: called with (name, bytes) for anything worth keeping
        self.timeout = timeout_seconds * 1000
        self.headless = headless
        self._pw = self._browser = None
        self._contexts: dict[tuple[str, str], object] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._start_lock = asyncio.Lock()

    async def _ensure_browser(self):
        async with self._start_lock:
            if self._browser is None or not self._browser.is_connected():
                self._contexts.clear()
                self._pw = self._pw or await async_playwright().start()
                # channel="chromium" is full Chromium in headless mode, not the stripped-down shell.
                self._browser = await self._pw.chromium.launch(headless=self.headless, channel="chromium")
        return self._browser

    async def _context(self, platform: str, location, set_location):
        key = (platform, location.pincode)
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key in self._contexts:
                return self._contexts[key]
            browser = await self._ensure_browser()
            proxy = None
            if platform in self.proxied:
                proxy = proxy_settings(env("PROXY_URL"), secrets.token_hex(4))
                if proxy is None:
                    log.warning("%s is set to use a proxy, but PROXY_URL is empty: connecting directly", platform)
            context = await browser.new_context(
                viewport={"width": 1366, "height": 900}, locale="en-IN", timezone_id="Asia/Kolkata",
                proxy=proxy,
                geolocation={"latitude": float(location.lat), "longitude": float(location.lng)}
                if location.lat is not None else None,
            )
            context.set_default_timeout(self.timeout)
            context.on("requestfinished", self._count)
            if set_location:
                page = await context.new_page()
                try:
                    await set_location(page, location)
                except BaseException:
                    await self._record_page(page, f"location_failed_{location.pincode}")
                    await context.close()
                    raise
                await page.close()
            self._contexts[key] = context
            return context

    async def _count(self, request) -> None:
        try:
            size = await request.sizes()
        except Exception:  # the page closed first
            return
        self.bytes_used += sum(size.values())

    async def _record_page(self, page, name: str) -> None:
        if not self.record:
            return
        try:
            self.record(f"{name}.html", (await page.content()).encode())
            self.record(f"{name}.png", await page.screenshot())
        except Exception:
            log.debug("could not record %s", name)

    async def get(self, url, *, platform, location, set_location=None, ready=None, capture=None,
                  **_) -> FetchResult:
        """`ready`: predicate on the HTML, for pages that first answer with a browser check.
        `capture`: predicate on a URL, to return a JSON response the page itself loads."""
        page = None
        try:
            context = await self._context(platform, location, set_location)
            page = await context.new_page()
            await page.route("**/*", lambda route: route.abort()
                             if route.request.resource_type in HEAVY else route.continue_())
            captured: asyncio.Future = asyncio.get_running_loop().create_future()

            async def on_response(response):
                if self.record and "json" in (response.headers.get("content-type") or ""):
                    try:
                        body = await response.body()
                        self.record("response.json", f"{response.url}\n".encode() + body)
                    except PlaywrightError:
                        pass
                if capture and capture(response.url) and response.status == 200 and not captured.done():
                    try:
                        body = await response.text()
                    except PlaywrightError:
                        return
                    if not captured.done():
                        captured.set_result(body)

            page.on("response", on_response)
            response = await page.goto(url, wait_until="domcontentloaded")
            html = await response.text() if response else await page.content()
            status = response.status if response else None
            if ready and not ready(html):
                html = await self._wait_until_ready(page, ready) or html
            json_text = None
            if capture:
                try:
                    json_text = await asyncio.wait_for(captured, 10)
                except asyncio.TimeoutError:
                    pass
            await self._record_page(page, f"product_{location.pincode}")
            return FetchResult(html=html, json_text=json_text, http_status=status, final_url=page.url)
        except LocationNotServiceable as exc:
            return FetchResult(error="not_serviceable", note=str(exc))
        except LocationFailed as exc:
            return FetchResult(error="blocked", note=str(exc))
        except (PlaywrightTimeout, asyncio.TimeoutError):
            return FetchResult(error="timeout", note="page did not load in time")
        except PlaywrightError as exc:
            return FetchResult(error="blocked", note=str(exc).splitlines()[0][:200])
        finally:
            if page:
                try:
                    await page.close()
                except PlaywrightError:
                    pass

    @staticmethod
    async def _wait_until_ready(page, ready) -> str | None:
        """Give the site's own check page a few seconds to finish and load the real one."""
        for _ in range(10):
            await asyncio.sleep(1)
            try:
                html = await page.content()
            except PlaywrightError:  # mid-navigation
                continue
            if ready(html):
                return html
        return None

    async def screenshot(self, url, *, platform, location, set_location=None, place="") -> bytes:
        context = await self._context(platform, location, set_location)
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)
            banner = f"Captured {fmt_ist(utcnow())} | {platform} | {place} | {page.url}"
            await page.evaluate(BANNER_JS, banner[:220])
            return await page.screenshot(full_page=True, type="png")
        finally:
            await page.close()

    async def reset(self, platform, location) -> None:
        context = self._contexts.pop((platform, location.pincode), None)
        if context:
            try:
                await context.close()
            except PlaywrightError:
                pass

    async def close(self) -> None:
        for context in list(self._contexts.values()):
            try:
                await context.close()
            except PlaywrightError:
                pass
        self._contexts.clear()
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
        self._browser = self._pw = None
