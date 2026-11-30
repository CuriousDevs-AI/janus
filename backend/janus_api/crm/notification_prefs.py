"""Each person's own notification preferences: which kinds of notification reach them, and where.

Stored per person and company in user_notification_prefs (migration 0250); no row means the
defaults below. Three places a notification can go:

- in_app: the bell and the Notifications page (the list, the unread count, the chats waiting).
- push: a browser notification, on every browser the person allowed.
- email: an email to their sign-in address, sent by the worker with the browser notification.
  Offered only for kinds the worker sends one at a time; a customer waiting for a reply is
  told from the chat itself, as each message arrives, so it has no email.
"""

from datetime import datetime
from typing import Literal

from sqlalchemy import BigInteger, DateTime, ForeignKey, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base
from janus_api.core.tenancy import set_context

Channel = Literal["in_app", "push", "email"]
CHANNELS: tuple[Channel, ...] = ("in_app", "push", "email")

# kind → the channels offered and their defaults. Order is the order people see them.
DEFAULTS: dict[str, dict[Channel, bool]] = {
    "lead_assigned": {"in_app": True, "push": True, "email": False},
    "quote_viewed": {"in_app": True, "push": False, "email": False},
    "quote_accepted": {"in_app": True, "push": False, "email": False},
    "quote_declined": {"in_app": True, "push": False, "email": False},
    "customer_waiting": {"in_app": True, "push": True},
}
KINDS = tuple(DEFAULTS)


class UserNotificationPrefs(Base):
    __tablename__ = "user_notification_prefs"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    prefs: Mapped[dict[str, dict[str, bool]]] = mapped_column(JSONB, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Prefs = dict[str, dict[Channel, bool]]


def resolve(stored: dict[str, dict[str, bool]] | None) -> Prefs:
    """What this person gets: what they chose, and the default for anything they did not."""
    stored = stored or {}
    out: Prefs = {}
    for kind, defaults in DEFAULTS.items():
        chosen = stored.get(kind) or {}
        out[kind] = {
            channel: bool(chosen[channel]) if isinstance(chosen.get(channel), bool) else default
            for channel, default in defaults.items()
        }
    return out


async def stored(
    db: AsyncSession, tenant_id: int, user_id: int
) -> dict[str, dict[str, bool]] | None:
    """The person's saved row, read under their own context (the caller's must already be it)."""
    row: dict[str, dict[str, bool]] | None = await db.scalar(
        select(UserNotificationPrefs.prefs).where(
            UserNotificationPrefs.tenant_id == tenant_id,
            UserNotificationPrefs.user_id == user_id,
        )
    )
    return row


async def mine(db: AsyncSession, tenant_id: int, user_id: int) -> Prefs:
    """The signed-in person's preferences in this company (their context is already set)."""
    return resolve(await stored(db, tenant_id, user_id))


def wants(prefs: Prefs, kind: str, channel: Channel) -> bool:
    """Unknown kinds are let through: a new kind is never silently dropped."""
    return prefs.get(kind, {}).get(channel, kind not in DEFAULTS)


def shown(prefs: Prefs) -> list[str]:
    """The stored kinds this person wants in the bell."""
    return [kind for kind in KINDS if kind != "customer_waiting" and prefs[kind]["in_app"]]


async def for_person(db: AsyncSession, tenant_id: int, user_id: int) -> Prefs:
    """Someone else's preferences, from the worker or after a request: switches the session's
    context to that person to read their row; the caller resets it if it needs to."""
    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    return resolve(await stored(db, tenant_id, user_id))
