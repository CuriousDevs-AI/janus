"""Each company's backups are encrypted with the company's own key.

The key is 32 random bytes made the first time the company backs up, kept in the database only
encrypted with the server's key (core.security.cipher, so it rotates with it). An archive is the
ZIP cut into 1 MB pieces, each sealed with AES-256-GCM under a fresh nonce; each piece's number,
and whether it is the last, are bound into it, so a piece cannot be dropped, swapped or cut off
without the restore noticing.

    file   = MAGIC, then pieces
    piece  = length (4 bytes, big-endian) | nonce (12) | ciphertext with tag
"""

import os
import struct
from collections.abc import Iterator
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from janus_api.core.errors import ApiError
from janus_api.core.security import cipher

MAGIC = b"JANUSBK1"
PIECE = 1024 * 1024


def new_wrapped_key() -> str:
    return cipher().encrypt(os.urandom(32)).decode()


def unwrap(wrapped: str) -> bytes:
    key = cipher().decrypt(wrapped.encode())
    if len(key) != 32:
        raise ApiError("backup_key_invalid", "This company's backup key is damaged.", 500)
    return key


def _aad(index: int, last: bool) -> bytes:
    return MAGIC + struct.pack(">Q?", index, last)


def encrypt(key: bytes, source: BinaryIO, target: BinaryIO) -> int:
    """Seals `source` (read from its start) into `target`; returns the bytes written."""
    sealer = AESGCM(key)
    source.seek(0)
    target.write(MAGIC)
    written = len(MAGIC)
    index = 0
    piece = source.read(PIECE)
    while True:
        following = source.read(PIECE)
        last = not following
        nonce = os.urandom(12)
        sealed = sealer.encrypt(nonce, piece, _aad(index, last))
        target.write(struct.pack(">I", len(sealed)) + nonce + sealed)
        written += 4 + 12 + len(sealed)
        if last:
            return written
        piece, index = following, index + 1


def _broken() -> ApiError:
    return ApiError(
        "backup_damaged",
        "This backup could not be opened: it is damaged or was not made for this company.",
        422,
    )


def decrypt(key: bytes, source: BinaryIO, target: BinaryIO) -> None:
    """Opens an archive made by encrypt() into `target`, checking every piece and the end."""
    for piece in pieces(key, source):
        target.write(piece)


def pieces(key: bytes, source: BinaryIO) -> Iterator[bytes]:
    """The archive's plain bytes a piece at a time; raises if any piece or the end is wrong."""
    opener = AESGCM(key)
    source.seek(0)
    if source.read(len(MAGIC)) != MAGIC:
        raise _broken()
    index = 0
    while True:
        head = source.read(4)
        if len(head) != 4:
            raise _broken()  # cut off before the last piece
        (length,) = struct.unpack(">I", head)
        nonce = source.read(12)
        sealed = source.read(length)
        if len(nonce) != 12 or len(sealed) != length:
            raise _broken()
        last = not source.read(1)
        if not last:
            source.seek(-1, os.SEEK_CUR)
        try:
            yield opener.decrypt(nonce, sealed, _aad(index, last))
        except InvalidTag as error:
            raise _broken() from error
        if last:
            return
        index += 1
