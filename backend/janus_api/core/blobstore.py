"""Where uploaded and downloaded files live.

One interface so the storage can change without touching callers: a local folder today
(JANUS_UPLOAD_DIR, the same one CRM attachments use; shared between API and worker as a volume),
an S3-compatible bucket (S3, R2) when a deployment configures one.
"""

import asyncio
import os
from pathlib import Path

UPLOAD_DIR = os.environ.get("JANUS_UPLOAD_DIR", "/tmp/janus-uploads")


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


async def get(key: str) -> bytes:
    return await asyncio.to_thread(_path(key).read_bytes)


async def delete(key: str) -> None:
    await asyncio.to_thread(lambda: _path(key).unlink(missing_ok=True))
