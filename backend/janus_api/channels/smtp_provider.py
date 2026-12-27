"""SMTP email channel provider for transactional and bulk email."""

from __future__ import annotations

import json
import secrets
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

from starlette.concurrency import run_in_threadpool

from janus_api.channels.provider import SendResult
from janus_api.core.errors import ApiError


class SMTPProvider:
    async def send(
        self,
        *,
        connection_token: str,
        phone_number_id: str,
        payload: dict[str, Any],
    ) -> SendResult:
        """Send an email via SMTP. payload keys: from, to, subject, html, text, headers."""
        message = EmailMessage()
        message["From"] = payload["from"]
        message["To"] = payload["to"]
        message["Subject"] = payload["subject"]

        for hdr_name, hdr_val in payload.get("headers", {}).items():
            message[hdr_name] = hdr_val

        text_body = payload.get("text", "")
        html_body = payload.get("html", "")

        if text_body:
            message.set_content(text_body)
        if html_body:
            if text_body:
                message.add_alternative(html_body, subtype="html")
            else:
                message.set_content(html_body, subtype="html")

        config = json.loads(connection_token)
        host = config.get("host", "localhost")
        port = config.get("port", 587)
        username = config.get("username", "")
        password = config.get("password", "")
        use_ssl = config.get("ssl", False)
        use_starttls = config.get("starttls", True)

        def deliver() -> None:
            ctx = ssl.create_default_context()
            conn: smtplib.SMTP
            if use_ssl:
                conn = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
            else:
                conn = smtplib.SMTP(host, port, timeout=15)
            with conn as smtp:
                if not use_ssl and use_starttls:
                    smtp.starttls(context=ctx)
                if username:
                    smtp.login(username, password)
                smtp.send_message(message)

        try:
            await run_in_threadpool(deliver)
        except (smtplib.SMTPException, OSError) as error:
            raise ApiError(
                "email_send_failed",
                "Email delivery failed. Check SMTP configuration.",
                502,
            ) from error

        return SendResult(
            provider_message_id=f"smtp_{secrets.token_hex(12)}",
            status="sent",
        )
