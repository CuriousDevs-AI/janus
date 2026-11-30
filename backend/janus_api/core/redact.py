"""Keeps webhook tokens out of logs: a provider that cannot send headers (Exotel, Knowlarity)
puts the token in the URL, and access logs print URLs."""

import logging
import re

_TOKEN = re.compile(
    r"(?i)([?&](?:token|google_key|hub\.verify_token|glusr_crm_key|key)=)[^&\s\"']+"
)
# Marketplace intake URLs carry their token as the last path segment (IndiaMART, JustDial).
_PATH_TOKEN = re.compile(r"(/v1/ingest/marketplaces/[A-Za-z0-9_-]+/)[A-Za-z0-9_-]+")


def redact(text: str) -> str:
    return _PATH_TOKEN.sub(r"\1[redacted]", _TOKEN.sub(r"\1[redacted]", text))


class RedactTokens(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = (
                tuple(redact(arg) if isinstance(arg, str) else arg for arg in record.args)
                if isinstance(record.args, tuple)
                else record.args
            )
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        return True


def install() -> None:
    for name in ("uvicorn.access", "uvicorn.error", "janus", "httpx"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactTokens) for f in logger.filters):
            logger.addFilter(RedactTokens())
