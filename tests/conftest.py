import os
from datetime import datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import ROOT, get_settings
from app.db.models import Base
from app.evidence import LocalStore
from app.timeutil import IST

TEST_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://pigeon:pigeon@localhost:5432/pigeon_test")
DAY = datetime(2026, 1, 5, tzinfo=IST)  # a Monday


def ist(text_: str, day: int = 0) -> datetime:
    hour, minute = map(int, text_.split(":"))
    return DAY.replace(day=DAY.day + day, hour=hour, minute=minute)


@pytest.fixture(scope="session")
def engine(request):
    base, name = TEST_URL.rsplit("/", 1)
    if "test" not in name:
        pytest.exit("TEST_DATABASE_URL must name a test database: the tests wipe it")
    worker = getattr(request.config, "workerinput", {}).get("workerid")
    if worker:  # one database per parallel worker
        admin = create_engine(TEST_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            if not conn.scalar(text("select 1 from pg_database where datname = :n"), {"n": f"{name}_{worker}"}):
                conn.execute(text(f'create database "{name}_{worker}" template template0'))
        admin.dispose()
        name = f"{name}_{worker}"
    engine = create_engine(f"{base}/{name}")
    with engine.begin() as conn:
        conn.execute(text("drop schema public cascade"))
        conn.execute(text("create schema public"))
    cfg = Config(str(ROOT / "alembic.ini"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def s(engine):
    with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(text(f"truncate {tables} restart identity cascade"))
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def store(tmp_path):
    return LocalStore(tmp_path / "evidence")


class Recorder:
    """An alert channel that remembers what it was asked to send."""
    name = "recorder"

    def __init__(self, fail_times: int = 0):
        self.sent: list[str] = []
        self.fail_times = fail_times

    def send(self, message, link=None):
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("https://hooks.example/secret")
        self.sent.append(message)


@pytest.fixture
def channel():
    return Recorder()


class Bench:
    """Feeds hand-written readings through the pipeline for one SKU."""

    def __init__(self, s, settings, store, channel):
        from app.adapters.base import CheckResult, money
        from app.alerts.service import AlertService
        from app.db.models import Listing, Location
        from app.pipeline import Pipeline
        from app.seed import seed_locations, seed_platforms, upsert_sku
        from sqlalchemy import select
        self._result, self._money = CheckResult, money
        seed_platforms(s)
        seed_locations(s)
        self.sku = upsert_sku(s, sku_code="T1", name="Pigeon 3L pressure cooker", mrp=2495, listings={
            p: (f"T1-{p}", f"https://example.invalid/{p}") for p in settings.platforms})
        s.commit()
        self.s, self.settings, self.store = s, settings, store
        self.listings = {x.platform_code: x for x in s.scalars(select(Listing))}
        self.pins = {x.pincode: x for x in s.scalars(select(Location))}
        self.alerts = AlertService(s, settings, [channel])
        self.pipeline = Pipeline(s, settings, store, self.alerts)

    def see(self, at, platform, price=None, *, status="ok", pin="560034", recheck=False, **extra):
        extra.setdefault("title", "Pigeon 3L pressure cooker")
        result = self._result(status=status, selling_price=self._money(price),
                              in_stock={"ok": True, "out_of_stock": False}.get(status), **extra)
        return self.pipeline.ingest(self.listings[platform], self.pins[pin], result, at, is_recheck=recheck)

    def drop(self, at, platform, old, new, recheck_at, *, before, **kw):
        """An old price, a new one, and the recheck that confirms it."""
        self.see(before, platform, old, **kw)
        self.see(at, platform, new, **kw)
        return self.see(recheck_at, platform, new, recheck=True, **kw)


@pytest.fixture
def bench(s, settings, store, channel):
    return Bench(s, settings, store, channel)
