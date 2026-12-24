"""A scenario: starting state per platform, then timed changes. Times are IST, as 'D1 10:05'."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from app.timeutil import ist_day_start

SCENARIOS = Path(__file__).parent / "scenarios"
_AT = re.compile(r"D(\d+) (\d{1,2}):(\d{2})$")


def scenario_names() -> list[str]:
    return sorted(p.stem for p in SCENARIOS.glob("*.yaml"))


@dataclass
class Change:
    at: datetime
    until: datetime | None
    platform: str
    cities: list[str] | None
    values: dict


class World:
    def __init__(self, spec: dict, day_one: datetime):
        self.spec = spec
        self.name = spec["name"]
        self.day_one = ist_day_start(day_one)
        self.platforms: dict[str, dict] = spec["platforms"]
        self.cities: list[str] | None = spec.get("cities")
        self.changes = []
        for raw in spec.get("changes", []):
            raw = dict(raw)
            platform = raw.pop("platform")
            if platform not in self.platforms:
                raise ValueError(f"{self.name}: change for unknown platform {platform}")
            until = raw.pop("until", None)
            self.changes.append(Change(self.time(raw.pop("at")), self.time(until) if until else None,
                                       platform, raw.pop("cities", None), raw))
        self.changes.sort(key=lambda c: c.at)

    @classmethod
    def load(cls, name: str, day_one: datetime) -> "World":
        path = SCENARIOS / f"{name}.yaml"
        if name not in scenario_names():
            raise ValueError(f"no scenario {name!r}. Available: {', '.join(scenario_names())}")
        return cls(yaml.safe_load(path.read_text()), day_one)

    def time(self, text: str) -> datetime:
        match = _AT.match(text)
        if not match:
            raise ValueError(f"{self.name}: bad time {text!r}, expected 'D1 10:05'")
        day, hour, minute = map(int, match.groups())
        return self.day_one + timedelta(days=day - 1, hours=hour, minutes=minute)

    def state(self, platform: str, city: str, at: datetime) -> dict:
        state = dict(self.platforms[platform])
        for c in self.changes:
            if c.platform == platform and c.at <= at and (c.until is None or at < c.until) \
                    and (c.cities is None or city in c.cities):
                state.update(c.values)
        return state
