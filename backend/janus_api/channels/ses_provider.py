"""Amazon SES email channel provider.

Chosen over SendGrid because:
- SES is cheaper at scale ($0.10/1000 vs $0.00065/email at SendGrid's paid tier)
- Native bounce/complaint handling via SNS notifications
- SPF/DKIM/DMARC built into SES domain verification
- AWS is already in the stack (S3 for file storage)
- No vendor lock-in on template rendering — Janus renders its own templates
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from janus_api.channels.provider import SendResult
from janus_api.core.errors import ApiError


class SESProvider:
    async def send(
        self,
        *,
        connection_token: str,
        phone_number_id: str,
        payload: dict[str, Any],
    ) -> SendResult:
        """Send via SES. connection_token is JSON with region, access_key_id, secret_access_key."""
        try:
            import aioboto3  # type: ignore[import-not-found]  # not one of our dependencies
        except ImportError as error:
            raise ApiError("ses_unavailable", "SES provider requires aioboto3.", 503) from error

        config = json.loads(connection_token)
        session = aioboto3.Session()
        async with session.client(
            "ses",
            region_name=config.get("region", "ap-south-1"),
            aws_access_key_id=config.get("access_key_id"),
            aws_secret_access_key=config.get("secret_access_key"),
        ) as client:
            raw_message = _build_raw_email(payload)
            try:
                result = await client.send_raw_email(
                    Source=payload["from"],
                    Destinations=[payload["to"]],
                    RawMessage={"Data": raw_message},
                )
            except Exception as error:
                raise ApiError(
                    "ses_send_failed",
                    f"SES rejected the email: {type(error).__name__}",
                    502,
                ) from error

        return SendResult(
            provider_message_id=result.get("MessageId", f"ses_{secrets.token_hex(12)}"),
            status="sent",
        )


def _build_raw_email(payload: dict[str, Any]) -> str:
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = payload["from"]
    msg["To"] = payload["to"]
    msg["Subject"] = payload["subject"]

    for hdr_name, hdr_val in payload.get("headers", {}).items():
        msg[hdr_name] = hdr_val

    text_body = payload.get("text", "")
    html_body = payload.get("html", "")

    if text_body:
        msg.set_content(text_body)
    if html_body:
        if text_body:
            msg.add_alternative(html_body, subtype="html")
        else:
            msg.set_content(html_body, subtype="html")

    return msg.as_string()
