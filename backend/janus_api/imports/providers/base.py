"""What every API pull shares: the account's secrets, the import's parts, appending fetched rows
as staged chunks, and the step's own state in the import's cursor."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from janus_api.core.security import cipher, now
from janus_api.imports import reader
from janus_api.imports.models import DataImport
from janus_api.plugins.models import PluginConnection


@dataclass
class Pull:
    imp: DataImport
    conn: PluginConnection

    # ── secrets ──
    def secrets(self) -> dict[str, Any]:
        if not self.conn.credentials_encrypted:
            return {}
        return dict(json.loads(cipher().decrypt(self.conn.credentials_encrypted.encode())))

    def refresh_token(self) -> str:
        token = self.conn.refresh_token_encrypted
        return cipher().decrypt(token.encode()).decode() if token else ""

    def save_secrets(self, values: dict[str, Any], refresh_token: str | None = None) -> None:
        self.conn.credentials_encrypted = cipher().encrypt(json.dumps(values).encode()).decode()
        if refresh_token:
            self.conn.refresh_token_encrypted = cipher().encrypt(refresh_token.encode()).decode()
        self.conn.updated_at = now()

    @property
    def config(self) -> dict[str, Any]:
        return dict(self.conn.config or {})

    def set_config(self, **values: Any) -> None:
        self.conn.config = {**self.config, **values}
        flag_modified(self.conn, "config")

    # ── state of this pull ──
    @property
    def state(self) -> dict[str, Any]:
        return dict((self.imp.cursor or {}).get("fetch") or {})

    def save_state(self, state: dict[str, Any]) -> None:
        self.imp.cursor = {**(self.imp.cursor or {}), "fetch": state}
        flag_modified(self.imp, "cursor")

    # ── parts ──
    def part(self, obj: str) -> int | None:
        for index, part in enumerate(self.imp.parts or []):
            if part.get("object") == obj:
                return index
        return None

    def wants(self, obj: str) -> bool:
        return self.part(obj) is not None

    def set_headers(self, index: int, headers: list[str]) -> None:
        parts = list(self.imp.parts)
        part = dict(parts[index])
        if not part.get("headers"):
            part["headers"] = reader.unique_headers(headers)
        parts[index] = part
        self.imp.parts = parts
        flag_modified(self.imp, "parts")

    async def append(self, index: int, rows: list[list[str]]) -> None:
        """Stages fetched rows for a part (numbered 1, 2, … in the order they came)."""
        if not rows:
            return
        parts = list(self.imp.parts)
        part = dict(parts[index])
        width = len(part.get("headers") or [])
        room = reader.MAX_ROWS - int(part.get("rows") or 0)
        if room <= 0:
            part["note"] = f"Only the first {reader.MAX_ROWS:,} records were fetched."
            parts[index] = part
            self.imp.parts = parts
            flag_modified(self.imp, "parts")
            return
        writer = reader.ChunkWriter(
            self.imp.tenant_id, self.imp.id, index, int(part.get("chunks") or 0)
        )
        start = int(part.get("rows") or 0)
        for offset, cells in enumerate(rows[:room], start=1):
            cells = [reader.cell_text(c) for c in cells]
            cells = (cells + [""] * width)[:width] if width else cells
            if len(part.get("sample") or []) < 5:
                part["sample"] = [*(part.get("sample") or []), cells]
            await writer.add(start + offset, cells)
        await writer.flush()
        part["rows"] = start + min(len(rows), room)
        part["chunks"] = writer.chunks
        parts[index] = part
        self.imp.parts = parts
        flag_modified(self.imp, "parts")


def iso_utc(value: str | None) -> str:
    """A provider's UTC time without a zone ("2024-03-05 10:20:00") as ISO with +00:00."""
    if not value:
        return ""
    text = value.strip().replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        return parsed.isoformat() + "+00:00"
    return parsed.isoformat()
