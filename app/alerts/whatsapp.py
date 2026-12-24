"""WhatsApp through the Meta Cloud API. Off in V0: switch it on by setting the WHATSAPP_* values.

Business-initiated messages need an approved template. Register one named `price_alert` with a
single body variable before using this.
"""
from __future__ import annotations

import httpx


class WhatsAppChannel:
    name = "whatsapp"

    def __init__(self, token: str, phone_id: str, to: str, template: str = "price_alert"):
        self.url = f"https://graph.facebook.com/v21.0/{phone_id}/messages"
        self.token, self.template = token, template
        self.recipients = [n.strip() for n in to.split(",") if n.strip()]

    def send(self, message: str, link: str | None = None) -> None:
        body = f"{message} {link}" if link else message
        for number in self.recipients:
            httpx.post(self.url, timeout=15, headers={"Authorization": f"Bearer {self.token}"}, json={
                "messaging_product": "whatsapp", "to": number, "type": "template",
                "template": {"name": self.template, "language": {"code": "en"}, "components": [
                    {"type": "body", "parameters": [{"type": "text", "text": body}]}]},
            }).raise_for_status()
