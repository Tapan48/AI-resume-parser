"""The SMTP mailer, with smtplib replaced by a recorder."""

import io
import smtplib
from typing import Any, ClassVar

import pytest

from app import cli
from app.core.config import Settings
from app.services import mailer as mailer_module
from app.services.mailer import MailerLoginRejectedError, MailerNotConfiguredError, SmtpMailer


class RecordingSMTP:
    instances: ClassVar[list["RecordingSMTP"]] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.address = (host, port, timeout)
        self.calls: list[str] = []
        self.login_args: tuple[str, str] | None = None
        self.user = ""
        self.password = ""
        self.message: Any = None
        RecordingSMTP.instances.append(self)

    def __enter__(self) -> "RecordingSMTP":
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("quit")

    def ehlo(self) -> None:
        self.calls.append("ehlo")

    def starttls(self, context: object) -> None:
        self.calls.append("starttls")

    reject_login = False

    def auth(self, mechanism: str, authobject: object) -> tuple[int, bytes]:
        self.calls.append(f"auth {mechanism}")
        self.login_args = (self.user, self.password)
        if RecordingSMTP.reject_login:
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
        return 235, b"Accepted"

    def auth_plain(self) -> str:
        return ""

    def send_message(self, message: object) -> None:
        self.calls.append("send")
        self.message = message


async def test_sends_over_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    RecordingSMTP.instances.clear()
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", RecordingSMTP)
    settings = Settings(_env_file=None, smtp_username="me@example.com", smtp_password="app-pw")

    await SmtpMailer(settings).send(to="you@example.com", subject="Hi", body="Hello")

    [smtp] = RecordingSMTP.instances
    assert smtp.address == ("smtp.gmail.com", 587, SmtpMailer.TIMEOUT_SECONDS)
    assert smtp.calls == ["ehlo", "starttls", "ehlo", "auth PLAIN", "send", "quit"]
    assert smtp.login_args == ("me@example.com", "app-pw")
    assert smtp.message["From"] == "me@example.com"
    assert smtp.message["To"] == "you@example.com"
    assert smtp.message["Subject"] == "Hi"
    assert smtp.message.get_content().strip() == "Hello"


async def test_rejected_login_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", RecordingSMTP)
    monkeypatch.setattr(RecordingSMTP, "reject_login", True)
    settings = Settings(_env_file=None, smtp_username="me@example.com", smtp_password="bad")
    with pytest.raises(MailerLoginRejectedError):
        await SmtpMailer(settings).send(to="you@example.com", subject="Hi", body="Hello")
    assert "send" not in RecordingSMTP.instances[-1].calls


async def test_refuses_without_credentials() -> None:
    with pytest.raises(MailerNotConfiguredError):
        await SmtpMailer(Settings(_env_file=None)).send(to="a@b.co", subject="s", body="b")


@pytest.mark.parametrize(
    ("argv", "stdin", "message"),
    [
        (["create-admin", "--email", "not-an-email"], "long-enough-pw\n", "email"),
        (["create-admin", "--email", "a@example.com"], "short\n", "password"),
    ],
)
def test_cli_rejects_bad_input(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], stdin: str, message: str
) -> None:
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit, match=message):
        cli.main(argv)
