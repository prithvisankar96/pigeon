"""One check, with the retry policy: fresh proxy session after a block, exponential backoff."""
from __future__ import annotations

import asyncio
import logging
import random

from app.adapters.base import CheckResult, WebAdapter

log = logging.getLogger(__name__)
RETRYABLE = {"blocked", "timeout", "parse_error"}


async def check(adapter: WebAdapter, listing, location, fetch_cfg: dict) -> CheckResult:
    """Always returns a result. Only the last attempt is kept, so one check is one observation."""
    retries = fetch_cfg["max_retries"]
    deadline = fetch_cfg["timeout_seconds"] * 3  # location set-up can take several page loads
    result = CheckResult(status="timeout")
    for attempt in range(retries + 1):
        if attempt:
            await asyncio.sleep(fetch_cfg["backoff_seconds"] * 2 ** (attempt - 1) * random.uniform(0.8, 1.2))
        try:
            result = await asyncio.wait_for(adapter.fetch(listing, location), deadline)
        except asyncio.TimeoutError:
            result = CheckResult(status="timeout", provider=adapter.provider.name, note="check took too long")
        except Exception as exc:
            log.exception("%s check crashed for listing %s", adapter.platform, listing.id)
            result = CheckResult(status="parse_error", provider=adapter.provider.name, note=type(exc).__name__)
        if result.status not in RETRYABLE:
            break
        if result.status in ("blocked", "timeout"):
            await adapter.provider.reset(adapter.platform, location)
    if result.status in RETRYABLE:
        log.warning("%s %s at %s: %s (%s)", adapter.platform, listing.external_id, location.pincode,
                    result.status, result.note)
    return result
