"""Raw payloads and screenshots, keyed by observation ID.

Supabase Storage when SUPABASE_URL is set, otherwise a local folder.
"""
from __future__ import annotations

import gzip
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import httpx

from app.config import ROOT, env


class EvidenceStore(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> str: ...
    def get(self, key: str) -> bytes | None: ...
    def delete(self, keys: list[str]) -> None: ...


class LocalStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or ROOT / "evidence_store").resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"evidence key escapes the store: {key}")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.is_file() else None

    def delete(self, keys: list[str]) -> None:
        for key in keys:
            self._path(key).unlink(missing_ok=True)

    def clear(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class SupabaseStore:
    def __init__(self, url: str, key: str, bucket: str):
        self.base = f"{url.rstrip('/')}/storage/v1/object"
        self.bucket = bucket
        self.client = httpx.Client(headers={"Authorization": f"Bearer {key}", "apikey": key}, timeout=30)

    def put(self, key: str, data: bytes, content_type: str) -> str:
        self.client.post(
            f"{self.base}/{self.bucket}/{key}", content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"},
        ).raise_for_status()
        return key

    def get(self, key: str) -> bytes | None:
        response = self.client.get(f"{self.base}/{self.bucket}/{key}")
        if response.status_code in (400, 404):  # Supabase answers 400 for a missing object
            return None
        response.raise_for_status()
        return response.content

    def delete(self, keys: list[str]) -> None:
        for i in range(0, len(keys), 100):
            self.client.request("DELETE", f"{self.base}/{self.bucket}",
                                json={"prefixes": keys[i:i + 100]}).raise_for_status()


@lru_cache
def get_store() -> EvidenceStore:
    if env("SUPABASE_URL"):
        return SupabaseStore(env("SUPABASE_URL"), env("SUPABASE_SERVICE_KEY"), env("EVIDENCE_BUCKET", "evidence"))
    return LocalStore()


def save_raw(store: EvidenceStore, obs_id: int, raw: str, ext: str) -> str:
    return store.put(f"obs/{obs_id}/raw.{ext}.gz", gzip.compress(raw.encode()), "application/gzip")


def read_raw(store: EvidenceStore, ref: str) -> str | None:
    data = store.get(ref)
    return gzip.decompress(data).decode() if data else None


def save_screenshot(store: EvidenceStore, obs_id: int, png: bytes) -> str:
    return store.put(f"obs/{obs_id}/screenshot.png", png, "image/png")
