"""Tunable numbers come from config/settings.yaml, secrets from .env."""
from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


@dataclass(frozen=True)
class PlatformCfg:
    code: str
    name: str
    kind: str
    interval_minutes: int
    provider: str
    concurrency: int = 3
    proxy: bool = False  # send this platform's browser traffic through PROXY_URL

    @property
    def is_quick_commerce(self) -> bool:
        return self.kind == "quick_commerce"


@dataclass(frozen=True)
class Settings:
    platforms: dict[str, PlatformCfg]
    fetch: dict = field(default_factory=dict)
    apify: dict = field(default_factory=dict)
    detection: dict = field(default_factory=dict)
    episodes: dict = field(default_factory=dict)
    alerts: dict = field(default_factory=dict)
    reports: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    timezone: str = "Asia/Kolkata"


@lru_cache
def get_settings(path: str | None = None) -> Settings:
    raw = yaml.safe_load(Path(path or ROOT / "config/settings.yaml").read_text())
    platforms = {c: PlatformCfg(code=c, **v) for c, v in raw.pop("platforms").items()}
    return Settings(platforms=platforms, **raw)


def database_url() -> str:
    url = env("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    # Supabase and Railway hand out postgres:// URLs; SQLAlchemy needs the driver named.
    return re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", url)


# --- config files ---------------------------------------------------------------------------

_ID_PATTERNS = {
    "blinkit": re.compile(r"/prid/(\d+)"),
    "zepto": re.compile(r"/pvid/([0-9a-f-]{36})"),
}


def external_id_from_url(platform: str, url: str) -> str:
    match = _ID_PATTERNS[platform].search(url)
    if not match:
        raise ValueError(f"no {platform} product ID in URL: {url}")
    return match[1]


def load_skus(path: Path | None = None) -> list[dict]:
    """Rows of skus.csv, each with a `listings` dict: platform -> (external_id, url)."""
    rows = []
    with open(path or ROOT / "config/skus.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            row = {k: (v or "").strip() for k, v in row.items()}
            if not row["sku_code"]:
                continue
            listings = {}
            if row["amazon_asin"]:
                listings["amazon"] = (
                    row["amazon_asin"],
                    row["amazon_url"] or f"https://www.amazon.in/dp/{row['amazon_asin']}",
                )
            if row["flipkart_fsn"]:
                if not row["flipkart_url"]:
                    raise ValueError(f"{row['sku_code']}: flipkart_fsn needs a flipkart_url")
                listings["flipkart"] = (row["flipkart_fsn"], row["flipkart_url"])
            for platform in ("blinkit", "zepto"):
                if url := row[f"{platform}_url"]:
                    listings[platform] = (external_id_from_url(platform, url), url)
            row["listings"] = listings
            rows.append(row)
    return rows


def load_locations(path: Path | None = None) -> tuple[list[dict], str]:
    raw = yaml.safe_load(Path(path or ROOT / "config/locations.yaml").read_text())
    locations = [{**loc, "pincode": str(loc["pincode"])} for loc in raw["locations"]]
    return locations, str(raw["marketplace_default"])
