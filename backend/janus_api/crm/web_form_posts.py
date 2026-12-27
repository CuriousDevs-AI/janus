"""Reading a public web form submission in either shape, and the small page a browser sees after
posting a form without JavaScript."""

import html
import json
from typing import Literal
from urllib.parse import parse_qsl

from fastapi import Request
from pydantic import ValidationError

from janus_api.core.errors import ApiError
from janus_api.crm.schemas import WebFormSubmitIn

MAX_FORM = 64 * 1024
Browser = Literal["json", "script", "page"]


async def _body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FORM:
            raise ApiError("payload_too_large", "The form is too long.", 413)
    return bytes(body)


async def read_submission(request: Request) -> tuple[dict[str, str], Browser, str | None]:
    """(answers, who is asking, the browser's idempotency key)."""
    kind = request.headers.get("Content-Type", "").split(";")[0].strip().lower()
    body = await _body(request)
    if kind == "application/json":
        try:
            data = WebFormSubmitIn.model_validate(json.loads(body or b"null"))
        except (ValueError, ValidationError) as error:
            raise ApiError(
                "invalid_submission", 'Send the answers as {"data": {…}}.', 422
            ) from error
        return dict(data.data), "json", request.headers.get("Idempotency-Key")
    if kind == "application/x-www-form-urlencoded":
        try:
            pairs = parse_qsl(
                body.decode("utf-8"),
                keep_blank_values=True,
                strict_parsing=False,
                errors="strict",
                max_num_fields=60,
            )
        except ValueError as error:
            raise ApiError("invalid_submission", "Unable to read this form.", 422) from error
        answers: dict[str, str] = {}
        for key, value in pairs:
            if key in answers or "\x00" in value or len(key) > 100:
                raise ApiError("invalid_submission", "Unable to read this form.", 422)
            answers[key] = value[:4000]
        idempotency = answers.pop("_janus_key", "") or request.headers.get("Idempotency-Key")
        browser: Browser = (
            "script" if "application/json" in request.headers.get("Accept", "") else "page"
        )
        return answers, browser, idempotency or None
    raise ApiError("unsupported_media_type", "Send the form as JSON or a normal form post.", 415)


def thank_you_html(message: str, *, ok: bool = True) -> str:
    title = "Thank you" if ok else "Not sent"
    hint = "" if ok else "<p>Please go back, check the form and send it again.</p>"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="robots" content="noindex"><title>{title}</title>'
        "<style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;"
        "padding:0 16px;line-height:1.5;color:#1a1a1a}h1{font-size:1.25rem}</style></head>"
        f"<body><h1>{title}</h1><p>{html.escape(message)}</p>{hint}"
        '<p><a href="javascript:history.back()">Go back</a></p></body></html>'
    )
