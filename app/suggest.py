"""Search each platform for a SKU name and print candidate listings for a person to confirm.

It never edits config: a wrong listing makes false price drops, so a person maps each one.
"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import quote_plus

from app.adapters.amazon import AmazonAdapter
from app.adapters.zepto import ZeptoAdapter
from app.providers.playwright_provider import PlaywrightProvider

SEARCH = {
    "amazon": ("https://www.amazon.in/s?k=", 'div[data-asin][data-component-type="s-search-result"]', """
        els => els.map(d => [d.querySelector('[data-cy="title-recipe"]')?.innerText,
          d.querySelector('.a-price .a-offscreen')?.innerText, 'https://www.amazon.in/dp/' + d.dataset.asin])"""),
    "flipkart": ("https://www.flipkart.com/search?q=", 'a[href*="/p/itm"]', """
        els => els.map(a => { const u = new URL(a.href); return [(a.closest('[data-id]') || a).innerText, '',
          u.origin + u.pathname + '?pid=' + u.searchParams.get('pid')]; })"""),
    "zepto": ("https://www.zepto.com/search?query=", 'a[href*="/pn/"]',
              "els => els.map(a => [a.innerText, '', a.href])"),
}


async def suggest(name: str, location, headless: bool, limit: int = 5) -> dict[str, list[tuple[str, str]] | str]:
    provider = PlaywrightProvider(headless=headless)
    setters = {"amazon": AmazonAdapter(provider).set_location, "zepto": ZeptoAdapter(provider).set_location}

    async def one(platform):
        url, selector, script = SEARCH[platform]
        try:
            context = await provider._context(platform, location, setters.get(platform))
            page = await context.new_page()
            await page.goto(url + quote_plus(name), wait_until="domcontentloaded")
            await page.wait_for_selector(selector, timeout=12000)
            found, seen = [], set()
            for text, price, link in await page.locator(selector).evaluate_all(script):
                label = re.sub(r"\s+", " ", f"{text or ''} {price or ''}").replace("Sponsored", "").strip()
                if "pigeon" in (label + link).lower() and link not in seen:
                    seen.add(link)
                    found.append((label[:110], link))
            return platform, found[:limit]
        except Exception as exc:
            return platform, f"search failed: {str(exc).splitlines()[0][:100]}"
    try:
        return dict(await asyncio.gather(*(one(p) for p in SEARCH)))
    finally:
        await provider.close()


def print_suggestions(results: dict) -> None:
    for platform, found in results.items():
        print(f"\n{platform}")
        if isinstance(found, str) or not found:
            print(f"  {found or 'nothing found'}")
            continue
        for label, link in found:
            print(f"  {label}\n    {link}")
    print("\nBlinkit is not searched. Find the product on blinkit.com and copy its /prn/.../prid/<number> link.")
