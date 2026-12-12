"""Sending email.

Locally, compose runs Mailpit: a fake mail server that catches every email and shows
it at http://localhost:8025, so nothing reaches a real inbox. Tests swap in an
in-memory mailer. Production would point SMTP_HOST at a real provider (SES, Postmark).

Emails are sent after the HTTP response (FastAPI background task), so a slow mail
server never slows down sign-up. Phase 2 moves this to notification-svc behind a
queue, so a mail outage can't lose messages.
"""

import asyncio
import logging
import smtplib
from email.message import EmailMessage
from typing import Protocol

from auth_svc.settings import Settings

log = logging.getLogger("auth.mailer")


class Mailer(Protocol):
    async def send(self, to: str, subject: str, body: str) -> None: ...


class SmtpMailer:
    def __init__(self, host: str, port: int, sender: str) -> None:
        self.host, self.port, self.sender = host, port, sender

    def _send_blocking(self, msg: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=10) as smtp:
            smtp.send_message(msg)

    async def send(self, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg.set_content(body)
        try:
            # smtplib blocks; run it on a thread so the event loop keeps serving requests.
            await asyncio.to_thread(self._send_blocking, msg)
        except OSError:
            log.exception("mail_send_failed", extra={"extra_fields": {"subject": subject}})


class LogMailer:
    """No mail server configured: write the email to the log instead.

    Dev only: the body holds one-time links, which must never land in production logs."""

    async def send(self, to: str, subject: str, body: str) -> None:
        log.info("mail_not_sent", extra={"extra_fields": {"subject": subject, "body": body}})


def make_mailer(settings: Settings) -> Mailer:
    if settings.smtp_host:
        return SmtpMailer(settings.smtp_host, settings.smtp_port, settings.mail_from)
    return LogMailer()
