from __future__ import annotations

import base64
import io
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from PIL import Image

from app.timeutil import fmt_duration, fmt_inr, fmt_ist, fmt_window

env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True,
                  undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
env.filters.update(ist=fmt_ist, inr=fmt_inr, duration=fmt_duration)
env.globals["window"] = fmt_window


def render_html(template: str, **context) -> str:
    return env.get_template(template).render(**context)


def to_pdf(html: str) -> bytes:
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    # Everything a report needs is inlined, so scraped text can never make it fetch a URL or a file.
    return HTML(string=html, url_fetcher=URLFetcher(allowed_protocols=["data"])).write_pdf()


def inline_screenshot(png: bytes, width: int = 1000, max_ratio: float = 0.75) -> str:
    """The top of a full-page screenshot, where the banner and price are, small enough to email."""
    img = Image.open(io.BytesIO(png)).convert("RGB")
    img = img.crop((0, 0, img.width, min(img.height, int(img.width * max_ratio))))
    if img.width > width:
        img = img.resize((width, round(img.height * width / img.width)))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
