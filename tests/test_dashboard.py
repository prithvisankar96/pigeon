"""Every page renders on simulated data, and nothing renders without the password."""
import pytest
from streamlit.testing.v1 import AppTest

from app.config import ROOT
from app.db import session as db_session
from sim.simulate import simulate

APP = str(ROOT / "dashboard/app.py")
VIEWS = ["overview", "sku_detail", "price_wars", "scraper_health", "settings"]


@pytest.fixture
def site(engine, s, settings, store, channel, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "let-me-in")
    monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
    db_session.get_engine.cache_clear()
    simulate(s, "flipkart_leads", 1, settings=settings, store=store, channels=[channel])
    app = AppTest.from_file(APP, default_timeout=30)
    app.query_params["data"] = "simulated"
    yield app
    db_session.get_engine().dispose()
    db_session.get_engine.cache_clear()


def text(app):
    parts = [*app.title, *app.header, *app.markdown, *app.warning, *app.info, *app.caption, *app.error]
    return " ".join(str(x.value) for x in parts)


def test_password_gate(site):
    site.run()
    assert not site.exception and len(site.title) == 0 and len(site.sidebar.radio) == 0
    site.text_input[0].set_value("wrong")
    site.button[0].click().run()
    assert "Wrong password" in text(site) and len(site.title) == 0


def test_no_password_configured_means_no_access(site, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    site.run()
    assert "Set DASHBOARD_PASSWORD" in text(site) and len(site.title) == 0


def test_views_folder_is_not_auto_served():
    # Streamlit runs files in a folder named `pages` directly, skipping the password check.
    assert not (ROOT / "dashboard/pages").exists()


def test_every_page_renders(site):
    site.run()
    site.text_input[0].set_value("let-me-in")
    site.button[0].click().run()
    seen = {}
    for view in VIEWS:
        site.switch_page(f"views/{view}.py").run()
        assert not site.exception, (view, site.exception)
        seen[view] = text(site)
        assert "Simulated data" in seen[view]
    assert "1 open price war" in seen["overview"]
    assert "Flipkart 10:00–10:10 → Amazon 11:40 (+1 h 30 min)" in seen["price_wars"]
