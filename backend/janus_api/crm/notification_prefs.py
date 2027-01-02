"""Notification preferences: which kinds of notification reach each person, and where.

Three layers decide each kind and channel, the later winning:

1. Janus's defaults, below (DEFAULTS), so changing one needs no migration.
2. The company's defaults (company_notification_defaults, migration 0270), set by the Owner or an
   admin (settings:manage). Only what differs from Janus's defaults is kept. The company may also
   lock the bell or the browser notification on for a kind: then nobody switches it off.
3. The person's own choice (user_notification_prefs, migration 0250, their row alone). Only what
   they changed is kept, so a later company change reaches everyone who did not choose otherwise;
   "Reset to company default" takes the value out of their row.

Three places a notification can go:

- in_app: the bell and the Notifications page (the list, the unread count, the chats waiting).
- push: a browser notification, on every browser the person allowed.
- email: an email to their sign-in address, sent by the worker with the browser notification.
  Offered only for kinds the worker sends one at a time; a customer waiting for a reply is
  told from the chat itself, as each message arrives, so it has no email.

Everything one person needs is read in one query (`layers`), never one per kind.
"""

from dataclasses import dataclass, field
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
# A company may lock these on for a kind; an email to everyone's inbox stays each person's call.
LOCKABLE: tuple[Channel, ...] = ("in_app", "push")

# kind → the channels offered and their defaults. Order is the order people see them.
DEFAULTS: dict[str, dict[Channel, bool]] = {
    "lead_assigned": {"in_app": True, "push": True, "email": False},
    "quote_viewed": {"in_app": True, "push": False, "email": False},
    "quote_accepted": {"in_app": True, "push": False, "email": False},
    "quote_declined": {"in_app": True, "push": False, "email": False},
    "customer_waiting": {"in_app": True, "push": True},
    # A workflow's Notify a person step, and a workflow run waiting for your approval.
    "automation": {"in_app": True, "push": True, "email": False},
    "workflow_approval": {"in_app": True, "push": True, "email": False},
    # A customer opened or clicked an email you sent (crm/email_tracking.py): the bell only, by
    # default; a browser notification for every open would be noise.
    "email_engaged": {"in_app": True, "push": False, "email": False},
    # A customer booked, moved or cancelled a meeting through your booking link.
    "booking": {"in_app": True, "push": True, "email": False},
    # Janus closed follow-ups you wrote because their deal was decided or the lead was lost.
    "tasks_withdrawn": {"in_app": True, "push": False, "email": False},
    # A colleague gave you a task (planned for you, or handed over).
    "task_assigned": {"in_app": True, "push": True, "email": False},
    # A purchase requisition they raised was approved or rejected.
    "request_decided": {"in_app": True, "push": False, "email": False},
    # A support ticket was given to them, or went past the time it was due.
    "support_ticket": {"in_app": True, "push": True, "email": False},
}
KINDS = tuple(DEFAULTS)

Stored = dict[str, dict[str, bool]]
Prefs = dict[str, dict[Channel, bool]]
Locks = dict[str, set[Channel]]


class UserNotificationPrefs(Base):
    __tablename__ = "user_notification_prefs"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    prefs: Mapped[Stored] = mapped_column(JSONB, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CompanyNotificationDefaults(Base):
    __tablename__ = "company_notification_defaults"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), unique=True)
    prefs: Mapped[Stored] = mapped_column(JSONB, server_default="{}")
    # kind → the channels locked on, e.g. {"lead_assigned": ["in_app"]}.
    locked: Mapped[dict[str, list[str]]] = mapped_column(JSONB, server_default="{}")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def clean(stored: object) -> Stored:
    """Only known kinds and offered channels, with real true/false values."""
    out: Stored = {}
    if not isinstance(stored, dict):
        return out
    for kind, defaults in DEFAULTS.items():
        chosen = stored.get(kind)
        if not isinstance(chosen, dict):
            continue
        kept = {c: v for c, v in chosen.items() if c in defaults and isinstance(v, bool)}
        if kept:
            out[kind] = kept
    return out


def clean_locks(locked: object) -> Locks:
    out: Locks = {}
    if not isinstance(locked, dict):
        return out
    for kind, defaults in DEFAULTS.items():
        channels = locked.get(kind)
        if isinstance(channels, list):
            kept: set[Channel] = {c for c in LOCKABLE if c in channels and c in defaults}
            if kept:
                out[kind] = kept
    return out


@dataclass
class Layers:
    """One person's three layers, read together."""

    own: Stored = field(default_factory=dict)
    company: Stored = field(default_factory=dict)
    locked: Locks = field(default_factory=dict)

    def is_locked(self, kind: str, channel: Channel) -> bool:
        return channel in self.locked.get(kind, set())

    def company_value(self, kind: str, channel: Channel) -> bool:
        if self.is_locked(kind, channel):
            return True
        chosen = self.company.get(kind, {}).get(channel)
        return chosen if isinstance(chosen, bool) else DEFAULTS[kind][channel]

    def overridden(self, kind: str, channel: Channel) -> bool:
        """The person chose this one themselves, and the company has not locked it."""
        return not self.is_locked(kind, channel) and isinstance(
            self.own.get(kind, {}).get(channel), bool
        )

    def value(self, kind: str, channel: Channel) -> bool:
        if self.overridden(kind, channel):
            return self.own[kind][channel]
        return self.company_value(kind, channel)

    def resolve(self) -> Prefs:
        return {
            kind: {channel: self.value(kind, channel) for channel in defaults}
            for kind, defaults in DEFAULTS.items()
        }


def resolve(stored: Stored | None) -> Prefs:
    """A person's choices on Janus's defaults alone, with no company layer."""
    return Layers(own=clean(stored)).resolve()


async def layers(db: AsyncSession, tenant_id: int, user_id: int) -> Layers:
    """The person's row and their company's, in one query, under the context already set (the
    person's own: their row is theirs alone)."""
    own = select(UserNotificationPrefs.prefs).where(
        UserNotificationPrefs.tenant_id == tenant_id, UserNotificationPrefs.user_id == user_id
    )
    mine = CompanyNotificationDefaults.tenant_id == tenant_id
    company = select(CompanyNotificationDefaults.prefs).where(mine)
    locked = select(CompanyNotificationDefaults.locked).where(mine)
    row = (
        await db.execute(
            select(own.scalar_subquery(), company.scalar_subquery(), locked.scalar_subquery())
        )
    ).one()
    return Layers(own=clean(row[0]), company=clean(row[1]), locked=clean_locks(row[2]))


async def company_layers(db: AsyncSession, tenant_id: int) -> Layers:
    """The company's layer alone (Janus's defaults under it), for the Owner's settings page."""
    row = (
        await db.execute(
            select(CompanyNotificationDefaults.prefs, CompanyNotificationDefaults.locked).where(
                CompanyNotificationDefaults.tenant_id == tenant_id
            )
        )
    ).first()
    if row is None:
        return Layers()
    return Layers(company=clean(row[0]), locked=clean_locks(row[1]))


async def stored(db: AsyncSession, tenant_id: int, user_id: int) -> Stored | None:
    """The person's saved row (only what they changed), under their own context."""
    row: Stored | None = await db.scalar(
        select(UserNotificationPrefs.prefs).where(
            UserNotificationPrefs.tenant_id == tenant_id,
            UserNotificationPrefs.user_id == user_id,
        )
    )
    return row


async def mine(db: AsyncSession, tenant_id: int, user_id: int) -> Prefs:
    """The signed-in person's preferences in this company (their context is already set)."""
    return (await layers(db, tenant_id, user_id)).resolve()


def wants(prefs: Prefs, kind: str, channel: Channel) -> bool:
    """Unknown kinds are let through: a new kind is never silently dropped."""
    return prefs.get(kind, {}).get(channel, kind not in DEFAULTS)


def shown(prefs: Prefs) -> list[str]:
    """The stored kinds this person wants in the bell."""
    return [kind for kind in KINDS if kind != "customer_waiting" and prefs[kind]["in_app"]]


async def for_person(db: AsyncSession, tenant_id: int, user_id: int) -> Prefs:
    """Someone else's preferences, from the worker or after a request: switches the session's
    context to that person to read their row and their company's; the caller resets it if it
    needs to."""
    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    return (await layers(db, tenant_id, user_id)).resolve()
