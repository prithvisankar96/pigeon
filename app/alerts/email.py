"""Email behind one interface: Resend, SMTP, or a file on disk when neither is set up."""
from __future__ import annotations

import base64
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

import httpx

from app.config import ROOT, env

Attachment = tuple[str, bytes]  # (filename, PDF bytes)


class EmailSender(Protocol):
    name: str

    def send(self, to: list[str], subject: str, html: str, attachments: list[Attachment]) -> str:
        """Returns where the mail went, for the log. Raises on failure."""


def _mime(sender: str, to: list[str], subject: str, html: str, attachments: list[Attachment]) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, ", ".join(to), subject
    msg.set_content("This report is best read as HTML. The same content is attached as a PDF.")
    msg.add_alternative(html, subtype="html")
    for name, data in attachments:
        msg.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    return msg


class SmtpSender:
    name = "smtp"

    def send(self, to, subject, html, attachments) -> str:
        user = env("SMTP_USER")
        msg = _mime(env("EMAIL_FROM") or user, to, subject, html, attachments)
        with smtplib.SMTP(env("SMTP_HOST"), int(env("SMTP_PORT", "587")), timeout=30) as smtp:
            smtp.ehlo()
            if smtp.has_extn("starttls"):
                smtp.starttls()
                smtp.ehlo()
            if user:
                smtp.login(user, env("SMTP_PASSWORD"))
            smtp.send_message(msg)
        return f"sent by SMTP to {len(to)} recipient(s)"


class ResendSender:
    name = "resend"

    def send(self, to, subject, html, attachments) -> str:
        httpx.post("https://api.resend.com/emails", timeout=30,
                   headers={"Authorization": f"Bearer {env('RESEND_API_KEY')}"},
                   json={"from": env("EMAIL_FROM"), "to": to, "subject": subject, "html": html,
                         "attachments": [{"filename": n, "content": base64.b64encode(d).decode()}
                                         for n, d in attachments]}).raise_for_status()
        return f"sent by Resend to {len(to)} recipient(s)"


class FileSender:
    """No email provider configured: write the message to ./out so nothing is lost."""
    name = "file"

    def __init__(self, folder: Path | None = None):
        self.folder = folder or ROOT / "out"

    def send(self, to, subject, html, attachments) -> str:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / "weekly_report.eml"
        path.write_bytes(bytes(_mime("price-watch@localhost", to or ["nobody@localhost"], subject, html, attachments)))
        return f"NOT EMAILED (no email provider or recipients set). Saved to {path}"


def get_sender() -> tuple[EmailSender, list[str]]:
    recipients = [r.strip() for r in env("REPORT_RECIPIENTS").split(",") if r.strip()]
    if recipients and env("RESEND_API_KEY") and env("EMAIL_FROM"):
        return ResendSender(), recipients
    if recipients and env("SMTP_HOST"):
        return SmtpSender(), recipients
    return FileSender(), recipients
