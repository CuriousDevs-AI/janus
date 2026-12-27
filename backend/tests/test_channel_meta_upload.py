"""Uploading a template's sample file to Meta, with Meta's network boundary intercepted."""

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from janus_api.channels.meta_cloud import MetaCloudProvider
from janus_api.whatsapp import meta


async def test_a_template_file_is_sent_to_meta_as_its_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(
            200, json={"h": "handle-1"} if len(asked) == 2 else {"id": "upload:1"}
        )

    real = httpx.AsyncClient

    def client(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(meta, "get_settings", lambda: SimpleNamespace(meta_graph_version="v99.0"))
    monkeypatch.setattr(meta.httpx, "AsyncClient", client)

    result = await MetaCloudProvider().upload_media(
        connection_token="token",
        app_id="42",
        file_bytes=b"\x89PNG\x00\xff",
        content_type="image/png",
        filename="a.png",
    )

    assert result.handle == "handle-1"
    start, upload = asked
    assert start.url.path == "/v99.0/42/uploads"
    assert upload.url.path == "/v99.0/upload:1"
    # Meta's resumable upload: the raw bytes, where they start, and its own token scheme.
    assert upload.content == b"\x89PNG\x00\xff"
    assert upload.headers["file_offset"] == "0"
    assert upload.headers["Authorization"] == "OAuth token"
