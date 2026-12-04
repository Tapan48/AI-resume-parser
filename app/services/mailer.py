"""Sending email. `SmtpMailer` is the real one; tests swap in a fake via `get_mailer`."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

from app.core.config import Settings


class MailerSetupError(Exception):
    """The email settings are wrong, so retrying won't help. The message is safe to show."""


class MailerNotConfiguredError(MailerSetupError):
    def __init__(self) -> None:
        super().__init__(
            "Email is not configured. Set SMTP_USERNAME and SMTP_PASSWORD, then retry."
        )


class MailerLoginRejectedError(MailerSetupError):
    def __init__(self) -> None:
        super().__init__(
            "The mail server rejected SMTP_USERNAME / SMTP_PASSWORD. For Gmail, use an app "
            "password made for that same account (2-step verification must be on)."
        )


class Mailer(Protocol):
    async def send(self, *, to: str, subject: str, body: str) -> None: ...


class SmtpMailer:
    """SMTP with STARTTLS (Gmail: smtp.gmail.com:587 and an app password).

    smtplib blocks, so each send runs in a worker thread instead of stalling the event loop.
    """

    TIMEOUT_SECONDS = 15

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, *, to: str, subject: str, body: str) -> None:
        if not self.settings.email_configured:
            raise MailerNotConfiguredError()
        message = EmailMessage()
        message["From"] = self.settings.smtp_username
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        await asyncio.to_thread(self._send_blocking, message)

    def _send_blocking(self, message: EmailMessage) -> None:
        s = self.settings
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=self.TIMEOUT_SECONDS) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            # PLAIN only: `smtp.login()` would fall back to LOGIN after a rejection, and Gmail
            # hangs up on that, hiding the real "wrong password" answer behind a disconnect.
            smtp.user = s.smtp_username
            smtp.password = s.smtp_password.get_secret_value()
            try:
                smtp.auth("PLAIN", smtp.auth_plain)
            except smtplib.SMTPAuthenticationError:
                raise MailerLoginRejectedError() from None
            smtp.send_message(message)
