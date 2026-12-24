from __future__ import annotations

import logging
from typing import Protocol

log = logging.getLogger(__name__)


class AlertChannel(Protocol):
    name: str

    def send(self, message: str, link: str | None = None) -> None:
        """Raise on failure; the alert service records it and retries."""


class ConsoleChannel:
    """Used when no Slack webhook is set, and by the simulator."""
    name = "console"

    def send(self, message: str, link: str | None = None) -> None:
        log.info("ALERT %s%s", message, f" ({link})" if link else "")
