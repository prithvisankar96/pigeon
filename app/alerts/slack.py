from __future__ import annotations

import httpx


class SlackChannel:
    name = "slack"

    def __init__(self, webhook_url: str):
        self.webhook_url = webhook_url

    def send(self, message: str, link: str | None = None) -> None:
        # Product titles are scraped text: escape them so they can't form Slack mentions or links.
        text = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if link:
            text += f"\n<{link}|Open in Price Watch>"
        httpx.post(self.webhook_url, json={"text": text}, timeout=15).raise_for_status()
