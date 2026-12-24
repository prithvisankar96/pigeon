from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ProviderNotConfigured(RuntimeError):
    """Raised at startup, so a missing key is never mistaken for a platform blocking us."""


class ScreenshotUnsupported(RuntimeError):
    pass


@dataclass
class FetchResult:
    html: str | None = None
    json_text: str | None = None  # a JSON response the page itself loaded
    http_status: int | None = None
    final_url: str | None = None
    error: str | None = None      # 'timeout', 'blocked' or 'not_serviceable' when there is no page
    note: str | None = None


class Provider(Protocol):
    name: str

    async def get(self, url: str, *, platform: str, location, set_location=None, **options) -> FetchResult: ...

    async def screenshot(self, url: str, *, platform: str, location, set_location=None, place="") -> bytes: ...

    async def reset(self, platform: str, location) -> None:
        """Drop session state after a block, so the retry gets a fresh proxy session."""

    async def close(self) -> None: ...
