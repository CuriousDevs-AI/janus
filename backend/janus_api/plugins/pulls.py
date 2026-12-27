"""Polling plugins: one cursor per connected account, run by the worker's "pulls" lane.

Each run takes one due cursor (claim_plugin_pull, across companies, locked), reads a bounded
batch from the provider, stores it through the same pipeline a webhook uses, and says when it is
next due: soon when there is more to read, the plugin's interval when caught up, later after a
failure (doubling, at most six hours), or when the provider asks (Retry-After). A sign-in the
provider refused turns the account to "needs attention" with the reason in words.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, String, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.plugins.models import PluginConnection
from janus_api.plugins.providers.mail_oauth import RetryLater, SignInExpired

MAX_BACKOFF = 6 * 3600


class PullState(Base):
    __tablename__ = "plugin_pull_state"
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    connection_id: Mapped[int] = mapped_column(BigInteger)
    # imap | microsoft | gmail | exotel | smartflo
    kind: Mapped[str] = mapped_column(String(20))
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# A puller reads one batch and answers whether more is waiting.
Puller = Callable[[AsyncSession, PullState, PluginConnection], Awaitable[bool]]
INTERVALS = {"imap": 120, "microsoft": 120, "gmail": 120, "exotel": 600, "smartflo": 600}


def pullers() -> dict[str, Puller]:
    from janus_api.plugins import call_pulls, mail

    return {
        "imap": mail.pull_imap,
        "microsoft": mail.pull_microsoft,
        "gmail": mail.pull_gmail,
        "exotel": call_pulls.pull_exotel,
        "smartflo": call_pulls.pull_smartflo,
    }


async def schedule(
    db: AsyncSession, tenant_id: int, connection_id: int, kind: str, cursor: dict[str, object]
) -> PullState:
    """Starts (or restarts) polling for an account, due now."""
    state = await db.scalar(
        select(PullState).where(
            PullState.tenant_id == tenant_id,
            PullState.connection_id == connection_id,
            PullState.kind == kind,
        )
    )
    if state is None:
        state = PullState(tenant_id=tenant_id, connection_id=connection_id, kind=kind)
        db.add(state)
    state.cursor = cursor
    state.next_at = now()
    state.failures = 0
    state.last_error_code = None
    await db.flush()
    return state


async def unschedule(
    db: AsyncSession, tenant_id: int, connection_id: int, kinds: tuple[str, ...] | None = None
) -> None:
    rows = (
        await db.scalars(
            select(PullState).where(
                PullState.tenant_id == tenant_id, PullState.connection_id == connection_id
            )
        )
    ).all()
    for row in rows:
        if kinds is None or row.kind in kinds:
            await db.delete(row)


async def state_for(db: AsyncSession, tenant_id: int, connection_id: int) -> PullState | None:
    state: PullState | None = await db.scalar(
        select(PullState)
        .where(PullState.tenant_id == tenant_id, PullState.connection_id == connection_id)
        .order_by(PullState.id)
        .limit(1)
    )
    return state


def _backoff(failures: int) -> timedelta:
    return timedelta(seconds=min(MAX_BACKOFF, 60 * 2 ** min(failures, 12)))


async def pull_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Runs one due pull; False when none is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_plugin_pull()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        state = await db.get(PullState, claim.id)
        plugin = await db.get(PluginConnection, state.connection_id) if state else None
        if state is None or plugin is None:
            raise RuntimeError("Claimed pull is missing")
        puller = pullers().get(state.kind)
        moment = now()
        try:
            if puller is None:
                raise ApiError("unknown_pull", "Janus cannot read this account.", 500)
            async with db.begin_nested():
                more = await puller(db, state, plugin)
                await db.flush()
        except RetryLater as error:
            state.next_at = moment + timedelta(seconds=error.seconds)
            state.last_error_code = error.code
        except SignInExpired as error:
            _failed(state, plugin, error.code, error.message, moment)
            plugin.status = "needs_attention"
        except ApiError as error:
            _failed(state, plugin, error.code, error.message, moment)
            if error.code == "provider_auth_failed":
                plugin.status = "needs_attention"
        except Exception as error:  # a provider answering nonsense must not stop the lane
            _failed(state, plugin, "pull_failed", "Janus could not read it; trying again.", moment)
            logging.getLogger("janus").warning(
                json.dumps(
                    {
                        "event": "plugin_pull_failed",
                        "kind": state.kind,
                        "connection_id": plugin.id,
                        "exception_type": type(error).__name__,
                    }
                )
            )
        else:
            interval = INTERVALS.get(state.kind, 600)
            state.next_at = moment + timedelta(seconds=5 if more else interval)
            state.failures = 0
            state.last_ok_at = moment
            state.last_error_code = None
            plugin.health_checked_at = moment
            if plugin.status == "needs_attention":
                plugin.status = "connected"
                plugin.last_error = None
        return True


def _failed(
    state: PullState, plugin: PluginConnection, code: str, words: str, moment: datetime
) -> None:
    state.failures += 1
    state.last_error_code = code[:60]
    state.next_at = moment + _backoff(state.failures)
    plugin.last_error = words[:300]
    plugin.last_error_at = moment
