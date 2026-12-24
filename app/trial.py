"""Try a vendor on one platform before paying for it. Needs no database.

Amazon goes through the scraping API, the others through a browser, with the proxy where settings.yaml
says so. Each check gets one try, so the success rate is the vendor's own. Everything the platform sent
is kept in out/trial_<platform>/ and zipped, so a wrong parser can be fixed from it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import re
import shutil
import statistics
from collections import Counter
from types import SimpleNamespace

from app.adapters.base import CONCLUSIVE
from app.adapters.factory import build_adapters
from app.config import ROOT, env, external_id_from_url, get_settings, load_locations, load_skus
from app.timeutil import fmt_inr

STOP_AFTER = 5        # stop when this many checks in a row fail: no point paying for more
TARGET = {"amazon": 85, "flipkart": 85, "blinkit": 70, "zepto": 70}   # the PRD's success targets
SKUS_IN_V0 = 10
PROXY_USD_PER_GB = 1.0          # DataImpulse, country targeting only
SCRAPE_DO_CREDITS = 250_000     # a month on the $29 plan, one credit per Amazon page
IPV4 = re.compile(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b")


class GivingUp(Exception):
    pass


def monthly_checks(settings, platform: str, pincodes: int) -> int:
    cfg = settings.platforms[platform]
    places = pincodes if cfg.is_quick_commerce else 1
    return SKUS_IN_V0 * places * (24 * 60 // cfg.interval_minutes) * 30


def pick_listings(platform: str, urls: list[str] | None) -> list:
    if not urls:
        return [SimpleNamespace(id=0, external_id=r["listings"][platform][0], url=r["listings"][platform][1],
                                name=r["name"]) for r in load_skus() if platform in r["listings"]]
    patterns = {"amazon": r"/dp/([A-Z0-9]{10})", "flipkart": r"[?&]pid=(\w+)"}
    picked = []
    for url in urls:
        if platform in patterns:
            match = re.search(patterns[platform], url)
            if not match:
                raise SystemExit(f"No product ID in that {platform} link: {url}")
            external_id = match[1]
        else:
            external_id = external_id_from_url(platform, url)
        picked.append(SimpleNamespace(id=0, external_id=external_id, url=url, name=external_id))
    return picked


class Keeper:
    """Saves what the platform sent, with IP addresses blanked: block pages print yours."""

    def __init__(self, folder, limit: int = 80):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        self.folder, self.limit, self.count = folder, limit, 0

    def __call__(self, name: str, data: bytes) -> None:
        if self.count >= self.limit:
            return
        self.count += 1
        if not name.endswith(".png"):
            data = IPV4.sub(b"0.0.0.0", data)
        (self.folder / f"{self.count:03d}_{name}").write_bytes(data)

    def zip(self) -> str:
        return shutil.make_archive(str(self.folder), "zip", self.folder)


def hint(notes: list[str], platform: str) -> str | None:
    text = " ".join(n for n in notes if n)
    if re.search(r"ERR_PROXY|ERR_TUNNEL|ERR_INVALID_AUTH|ERR_NO_SUPPORTED_PROXIES", text):
        return "The proxy refused the connection. Check the login, password and format of PROXY_URL."
    if "refused the key" in text:
        return "Scrape.do refused the token. Check SCRAPER_API_KEY, and that credits are left."
    if "page is for pincode" in text:
        return "Amazon answered for another pincode. Check that the URL template has zipcode={pincode}."
    if re.search(r"HTTP 403|Cloudflare|robot check", text):
        return f"{platform.capitalize()} blocked this connection."
    if platform == "blinkit" and re.search(r"could not set|no product JSON|not sold", text):
        return "Blinkit opened but the adapter's guesses are wrong. Send the zip file and it can be corrected."
    return None


async def run_trial(platform: str, urls: list[str] | None = None, rounds: int = 2, pincodes: int | None = None,
                    direct: bool = False) -> bool:
    settings = get_settings()
    cfg = settings.platforms[platform]
    api = platform == "amazon" and not direct
    cfg = dataclasses.replace(cfg, provider="scraper_api" if api else "playwright", proxy=cfg.proxy and not direct)
    settings = dataclasses.replace(settings, platforms={**settings.platforms, platform: cfg})
    if cfg.proxy and not env("PROXY_URL"):
        print("PROXY_URL is empty. Add it to .env, or pass --direct (make: DIRECT=1) to use your own connection.")
        return False
    if api and not (env("SCRAPER_API_KEY") and env("SCRAPER_API_URL_TEMPLATE")):
        print("Set SCRAPER_API_KEY and SCRAPER_API_URL_TEMPLATE in .env. The Scrape.do format is in .env.example.")
        return False
    listings = pick_listings(platform, urls)
    if not listings:
        print(f"No {platform} links in config/skus.csv. Pass one with --url (make: URL=...).")
        return False
    raw_places, _ = load_locations()
    n_places = pincodes or (5 if cfg.is_quick_commerce else 1)
    # Alternate cities first: 0, 2, 4, ... then 1, 3, 5, ...
    places = [SimpleNamespace(**p) for p in (raw_places[::2] + raw_places[1::2])[:n_places]]

    adapters, (provider,) = build_adapters(settings, [platform])
    adapter, keep = adapters[platform], Keeper(ROOT / "out" / f"trial_{platform}")
    if hasattr(provider, "record"):
        provider.record = keep
    route = "scraping API" if api else "proxy" if cfg.proxy else "this machine's own connection"
    print(f"{platform} through {route}: {len(listings)} product(s) × {len(places)} pincode(s) × {rounds} rounds\n")

    rows, round_mb, bad_streak = [], [], 0
    loop = asyncio.get_running_loop()
    try:
        for round_no in range(1, rounds + 1):
            before, checks = getattr(provider, "bytes_used", 0), 0
            for place in places:
                for listing in listings:
                    started = loop.time()
                    try:
                        r = await asyncio.wait_for(adapter.fetch(listing, place), 120)
                        status, note = r.status, r.note
                    except asyncio.TimeoutError:
                        r, status, note = None, "timeout", "took over 2 minutes"
                    took = loop.time() - started
                    checks += 1
                    rows.append((status, note, took))
                    if r and r.raw and api:
                        keep(f"{listing.external_id}_{place.pincode}.html", r.raw.encode())
                    price = f"{fmt_inr(r.selling_price)} (MRP {fmt_inr(r.mrp)})" if r and r.selling_price else ""
                    title = (r.title or "")[:48] if r else ""
                    print(f"  {place.pincode}  {status:<15} {took:5.1f}s  {price:<26} {title or listing.name[:48]}"
                          + (f"  [{note}]" if note else ""), flush=True)
                    good = status in CONCLUSIVE and note != "product not sold at this location"
                    bad_streak = 0 if good else bad_streak + 1
                    if not good and hasattr(provider, "reset"):
                        await provider.reset(platform, place)
                    if bad_streak >= STOP_AFTER:
                        raise GivingUp
                    await asyncio.sleep(0 if api else 1.5)
            await asyncio.sleep(1)
            if checks:
                round_mb.append((getattr(provider, "bytes_used", 0) - before) / checks / 1e6)
    except GivingUp:
        print(f"\nStopped early: {STOP_AFTER} checks in a row failed.")
    finally:
        await provider.close()
    return summarise(platform, settings, rows, round_mb, api, keep, len(raw_places))


def summarise(platform, settings, rows, round_mb, api, keep, all_places) -> bool:
    statuses = Counter(status for status, _, _ in rows)
    # "Not sold here" from an unverified parser could just mean it looked in the wrong place.
    unsure = sum(note == "product not sold at this location" for _, note, _ in rows)
    good = sum(statuses[x] for x in CONCLUSIVE) - unsure
    rate = good / len(rows) * 100
    passed = rate >= TARGET[platform]
    print(f"\nResult: {'PASS' if passed else 'FAIL'}. {good} of {len(rows)} checks worked on the first try "
          f"({rate:.0f}%, target {TARGET[platform]}%).")
    print("  statuses      " + ", ".join(f"{k} {n}" for k, n in statuses.most_common()))
    print(f"  median time   {statistics.median(t for _, _, t in rows):.1f} s per check")
    monthly = monthly_checks(settings, platform, all_places)
    if api:
        print(f"  monthly       about {monthly:,} checks, one credit each. The $29 plan has {SCRAPE_DO_CREDITS:,}.")
    elif round_mb:
        gb = round_mb[-1] * monthly / 1000
        print(f"  traffic       {round_mb[-1]:.2f} MB per check once the pincode is set")
        print(f"  monthly       about {monthly:,} checks, {gb:,.0f} GB, ${gb * PROXY_USD_PER_GB:,.0f} at $1/GB."
              " Screenshots, rechecks and retries come on top.")
    if tip := hint([n for _, n, _ in rows], platform):
        print(f"  likely cause  {tip}")
    print(f"  saved pages   {keep.zip()}")
    if passed:
        print("\nBefore trusting it, compare a few prices above with the same product and pincode in the platform's own app.")
    return passed
