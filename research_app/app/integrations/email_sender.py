"""
Sending email (9 Dec 2026): login codes, sign-up codes and password-reset links, over plain SMTP.

SMTP works with Gmail (an App Password), Brevo, Resend, Mailgun and any mail server, so the app is not tied to one
company's API. Python's smtplib is blocking: each send runs in a thread, so the event loop never waits on it.

    port 587   connect, then STARTTLS (upgrade to TLS) before logging in    (Gmail's usual port)
    port 465   TLS from the first byte                                     (SMTP_SSL)

The certificate of the mail server is checked (ssl.create_default_context), so the password and the codes never
travel in clear text and can't be handed to an impostor server.
"""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

from app.common.logging import get_logger
from app.domain.errors import EmailError

log = get_logger(__name__)
TIMEOUT_S = 20


class EmailSender(Protocol):
    async def send(self, to: str, subject: str, text: str) -> None: ...


class SmtpEmailSender:
    def __init__(self, host: str, port: int, username: str | None, password: str | None, sender: str):
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.sender = sender

    async def send(self, to: str, subject: str, text: str) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender, to, subject
        message.set_content(text)
        try:
            await asyncio.to_thread(self._send, message)
        except (smtplib.SMTPException, OSError) as e:          # refused login, unknown host, timeout ...
            log.warning("email to %s failed: %s: %s", _masked(to), type(e).__name__, e)
            raise EmailError("the email could not be sent: please try again in a minute") from e
        log.info("email sent to %s: %s", _masked(to), subject)

    def _send(self, message: EmailMessage) -> None:
        context = ssl.create_default_context()
        if self.port == 465:
            server = smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT_S, context=context)
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=TIMEOUT_S)
        with server:
            if self.port != 465:
                server.starttls(context=context)
            if self.username and self.password:
                server.login(self.username, self.password)
            server.send_message(message)


def _masked(email: str) -> str:
    """Logs never hold a full address."""
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"
