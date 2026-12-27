import json
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError

# All the files on one email together. Most mail providers refuse a message over 20 to 25 MB, and
# base64 adds a third, so 10 MB of files stays well inside every common limit.
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_type: str  # "text/csv", "application/pdf"
    data: bytes


def attachments_fit(attachments: Sequence[Attachment]) -> bool:
    return sum(len(a.data) for a in attachments) <= MAX_ATTACHMENT_BYTES


def _check(attachments: Sequence[Attachment]) -> None:
    if not attachments_fit(attachments):
        raise ApiError(
            "attachment_too_large",
            f"Files on one email can add up to {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.",
            413,
        )


class EmailSender(Protocol):
    async def send(
        self, recipient: str, subject: str, body: str, attachments: Sequence[Attachment] = ()
    ) -> None: ...


class ConsoleEmailSender:
    async def send(
        self, recipient: str, subject: str, body: str, attachments: Sequence[Attachment] = ()
    ) -> None:
        _check(attachments)
        event: dict[str, object] = {
            "event": "dev_email",
            "to": recipient,
            "subject": subject,
            "body": body,
        }
        if attachments:
            # Listed, not printed: the name, type and size of each file.
            event["attachments"] = [
                {"name": a.filename, "type": a.content_type, "bytes": len(a.data)}
                for a in attachments
            ]
        print(json.dumps(event), flush=True)


class SMTPEmailSender:
    async def send(
        self, recipient: str, subject: str, body: str, attachments: Sequence[Attachment] = ()
    ) -> None:
        _check(attachments)
        settings = get_settings()
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = settings.email_from, recipient, subject
        message.set_content(body)
        for a in attachments:
            maintype, _, subtype = a.content_type.partition("/")
            message.add_attachment(
                a.data, maintype=maintype, subtype=subtype or "octet-stream", filename=a.filename
            )

        def deliver() -> None:
            ctx = ssl.create_default_context()
            conn: smtplib.SMTP
            if settings.smtp_ssl:
                conn = smtplib.SMTP_SSL(
                    settings.smtp_host, settings.smtp_port, timeout=10, context=ctx
                )
            else:
                conn = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10)
            with conn as smtp:
                if not settings.smtp_ssl and settings.smtp_starttls:
                    smtp.starttls(context=ctx)
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
                smtp.send_message(message)

        try:
            await run_in_threadpool(deliver)
        except (smtplib.SMTPException, OSError) as error:
            # Printed so whoever runs the server sees why mail did not go (a wrong app password
            # reads SMTPAuthenticationError). The recipient and the body are left out.
            print(
                json.dumps(
                    {
                        "event": "email_failed",
                        "subject": subject,
                        "error": type(error).__name__,
                        "detail": str(error)[:300],
                    }
                ),
                flush=True,
            )
            raise ApiError(
                "email_unavailable", "Email delivery is temporarily unavailable.", 503
            ) from error
        print(
            json.dumps(
                {"event": "email_sent", "subject": subject, "attachments": len(attachments)}
            ),
            flush=True,
        )


def get_sender() -> EmailSender:
    return SMTPEmailSender() if get_settings().email_backend == "smtp" else ConsoleEmailSender()


async def send_token(recipient: str, kind: str, token: str) -> None:
    subjects = {
        "verify-email": "Verify your Janus email",
        "reset-password": "Reset your Janus password",
        "change-email": "Confirm your new Janus email",
        "invite": "Join your team on Janus",
    }
    url = f"{get_settings().frontend_url.rstrip('/')}/{kind}?{urlencode({'token': token})}"
    template = Path(__file__).with_name("templates").joinpath(f"{kind}.txt").read_text()
    await get_sender().send(recipient, subjects[kind], template.format(url=url))


async def send_portfolio_invite(
    recipient: str, token: str, inviter: str, companies: list[tuple[str, str]]
) -> None:
    """One email for a Portfolio share: every company and role, who invited, and one link that
    joins them all."""
    url = f"{get_settings().frontend_url.rstrip('/')}/invite?{urlencode({'token': token})}"
    lines = "\n".join(f"- {company}: {role}" for company, role in companies)
    count = len(companies)
    body = (
        f"{inviter} has invited you to {count} {'company' if count == 1 else 'companies'}"
        f" on Janus:\n\n{lines}\n\nJoin them all with this link: {url}\n"
        "This invitation expires in 7 days and can be used once."
    )
    subject = (
        f"{inviter} invited you to {count} {'company' if count == 1 else 'companies'} on Janus"
    )
    await get_sender().send(recipient, subject, body)
