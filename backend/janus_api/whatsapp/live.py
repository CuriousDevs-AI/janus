"""Live chat updates to browsers, without polling the database for every open tab.

Database triggers write each change to `chat_events` and NOTIFY `janus_chats` with the company id.
Each API process keeps one LISTEN connection and wakes the streams of that company; every stream
then reads its new events (checked against what the person may see) and sends them. If the LISTEN
connection drops, streams still look every few seconds, so a change is never lost, only late, and
a browser that reconnects replays from Last-Event-ID.

At larger scale the LISTEN side can move to Redis pub/sub behind `wait()`; nothing else changes.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator

import asyncpg  # type: ignore[import-untyped]
from fastapi import Request

from janus_api.auth.service import Actor
from janus_api.core.config import get_settings
from janus_api.core.db import session_factory
from janus_api.core.tenancy import set_context

STREAM_SECONDS = 300.0  # The browser reconnects (and re-authenticates) after this.
FALLBACK_SECONDS = 5.0  # How often a stream looks anyway, in case a notification was missed.
HEARTBEAT_SECONDS = 20.0
CHANNEL = "janus_chats"
log = logging.getLogger("janus")


class Hub:
    def __init__(self) -> None:
        self._waiters: dict[int, set[asyncio.Event]] = {}
        self._task: asyncio.Task[None] | None = None

    def _ensure(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._listen())

    async def _listen(self) -> None:
        dsn = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        while True:
            conn: asyncpg.Connection | None = None
            try:
                conn = await asyncpg.connect(dsn)
                await conn.add_listener(CHANNEL, self._on_notify)
                while not conn.is_closed():
                    await asyncio.sleep(10)
                    await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning(json.dumps({"event": "chat_listen_lost", "type": type(error).__name__}))
            finally:
                if conn is not None and not conn.is_closed():
                    with contextlib.suppress(Exception):
                        await conn.close()
            await asyncio.sleep(2)

    def _on_notify(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        if payload.isdigit():
            for event in self._waiters.get(int(payload), ()):
                event.set()

    async def wait(self, tenant_id: int, timeout: float) -> None:
        """Returns when this company has a change, or after `timeout`."""
        with contextlib.suppress(Exception):
            self._ensure()
        event = asyncio.Event()
        self._waiters.setdefault(tenant_id, set()).add(event)
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), timeout)
        finally:
            waiters = self._waiters.get(tenant_id)
            if waiters is not None:
                waiters.discard(event)
                if not waiters:
                    self._waiters.pop(tenant_id, None)


hub = Hub()


async def events(request: Request, actor: Actor, after: int) -> AsyncIterator[str]:
    from janus_api.whatsapp.service import events_after

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    last = after
    started = time.monotonic()
    quiet = 0.0
    yield "retry: 2000\n\n"
    while time.monotonic() - started < STREAM_SECONDS:
        if await request.is_disconnected():
            return
        async with session_factory()() as db:
            await set_context(db, tenant_id=tenant_id, user_id=user_id)
            feed = await events_after(db, actor, last)
            await db.commit()
        for item in feed.events:
            yield f"id: {item.id}\nevent: chat\ndata: {item.model_dump_json()}\n\n"
        if int(feed.cursor) > last:
            last = int(feed.cursor)
            quiet = 0.0
            continue
        begun = time.monotonic()
        await hub.wait(tenant_id, FALLBACK_SECONDS)
        quiet += time.monotonic() - begun
        if quiet >= HEARTBEAT_SECONDS:
            yield ": keep-alive\n\n"
            quiet = 0.0
