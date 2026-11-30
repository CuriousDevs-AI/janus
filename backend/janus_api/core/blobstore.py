"""Where uploaded and downloaded files live.

One interface so the storage can change without touching callers: a local folder today
(JANUS_UPLOAD_DIR, the same one CRM attachments use; shared between API and worker as a volume),
an S3-compatible bucket (S3, R2) when a deployment configures one.
"""

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

UPLOAD_DIR = os.environ.get("JANUS_UPLOAD_DIR", "/tmp/janus-uploads")
CHUNK = 1024 * 1024


def _path(key: str) -> Path:
    root = Path(UPLOAD_DIR).resolve()
    full = (root / key).resolve()
    if root not in full.parents:
        raise ValueError("Storage key escapes the upload folder")
    return full


def _write(key: str, data: bytes) -> None:
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)  # Readers never see half a file.


async def put(key: str, data: bytes) -> None:
    await asyncio.to_thread(_write, key, data)


def _write_from(key: str, source: BinaryIO) -> int:
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    source.seek(0)
    with tmp.open("wb") as out:
        shutil.copyfileobj(source, out, CHUNK)
    tmp.replace(path)
    return path.stat().st_size


async def put_file(key: str, source: BinaryIO) -> int:
    """Stores a big file from an open file, a piece at a time; returns its size in bytes."""
    return await asyncio.to_thread(_write_from, key, source)


async def chunks(key: str) -> AsyncIterator[bytes]:
    """The stored file a piece at a time, for streaming a big download."""
    handle = await asyncio.to_thread(_path(key).open, "rb")
    try:
        while piece := await asyncio.to_thread(handle.read, CHUNK):
            yield piece
    finally:
        await asyncio.to_thread(handle.close)


async def get(key: str) -> bytes:
    return await asyncio.to_thread(_path(key).read_bytes)


async def delete(key: str) -> None:
    await asyncio.to_thread(lambda: _path(key).unlink(missing_ok=True))
