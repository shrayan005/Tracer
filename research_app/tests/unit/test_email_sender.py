"""The SMTP sender (9 Dec 2026): TLS before the password, the message as given, failures as EmailError. No network:
smtplib's classes are replaced by a fake that records what the app asked of it."""

import smtplib

import pytest

from app.domain.errors import EmailError
from app.integrations import email_sender
from app.integrations.email_sender import SmtpEmailSender


class FakeSmtp:
    calls: list = []
    fail_login = False

    def __init__(self, host, port, timeout=None, context=None):
        FakeSmtp.calls.append(("connect", host, port, "tls" if context else "plain"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        FakeSmtp.calls.append(("quit",))

    def starttls(self, context=None):
        FakeSmtp.calls.append(("starttls", context is not None))

    def login(self, user, password):
        if FakeSmtp.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        FakeSmtp.calls.append(("login", user))

    def send_message(self, message):
        FakeSmtp.calls.append(("send", message["From"], message["To"], message["Subject"], message.get_content()))


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSmtp.calls, FakeSmtp.fail_login = [], False
    monkeypatch.setattr(email_sender.smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(email_sender.smtplib, "SMTP_SSL", FakeSmtp)


async def test_port_587_upgrades_to_tls_before_the_password():
    sender = SmtpEmailSender("smtp.gmail.com", 587, "me@gmail.com", "app-password", "Tracer <me@gmail.com>")
    await sender.send("ana@example.com", "123456 is your code", "Your code is 123456")
    names = [c[0] for c in FakeSmtp.calls]
    assert names == ["connect", "starttls", "login", "send", "quit"]           # TLS first, then the password
    assert FakeSmtp.calls[3][1:4] == ("Tracer <me@gmail.com>", "ana@example.com", "123456 is your code")
    assert "Your code is 123456" in FakeSmtp.calls[3][4]


async def test_port_465_is_tls_from_the_start():
    await SmtpEmailSender("smtp.example.org", 465, "u", "p", "u@example.org").send("a@b.co", "s", "t")
    assert FakeSmtp.calls[0] == ("connect", "smtp.example.org", 465, "tls")
    assert "starttls" not in [c[0] for c in FakeSmtp.calls]


async def test_a_refused_login_becomes_a_clear_email_error():
    FakeSmtp.fail_login = True
    with pytest.raises(EmailError, match="could not be sent"):
        await SmtpEmailSender("smtp.gmail.com", 587, "me@gmail.com", "wrong", "me@gmail.com").send("a@b.co", "s", "t")
