"""Saved lead scoring models: versions of the rules per company or CRM, and learned models.

crm_key 0 is the company's model; a CRM workspace id is that CRM's own (migration 0350). A CRM
without its own model, or whose latest version says `inherits`, scores with the company's; a
company that never saved one scores with `default_rules()` as version 0.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base
from janus_api.crm.scoring_learn import Model
from janus_api.crm.scoring_rules import Rules, default_rules

COMPANY = 0


class ScoringVersion(Base):
    __tablename__ = "crm_scoring_versions"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    crm_key: Mapped[int] = mapped_column(BigInteger, default=0)
    version: Mapped[int] = mapped_column(Integer)
    inherits: Mapped[bool] = mapped_column(Boolean, default=False)
    mode: Mapped[str] = mapped_column(String(10), default="rules")
    blend_learned: Mapped[int] = mapped_column(SmallInteger, default=50)
    hot_at: Mapped[int] = mapped_column(SmallInteger, default=70)
    warm_at: Mapped[int] = mapped_column(SmallInteger, default=40)
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScoringLearned(Base):
    __tablename__ = "crm_scoring_learned"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    crm_key: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(20), default="waiting")
    won: Mapped[int] = mapped_column(Integer, default=0)
    lost: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    trained_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@dataclass
class ActiveModel:
    """What scores a lead: the version's rules and settings, and the learned model if it has one
    ready. `crm_key` is whose model it is (0: the company's)."""

    crm_key: int
    version: int
    mode: str
    blend_learned: int
    hot_at: int
    warm_at: int
    rules: Rules
    learned: Model | None

    @property
    def method(self) -> str:
        """How scores are really made: learned or blend fall back to rules without a model."""
        return self.mode if self.learned is not None else "rules"


def _from_version(row: ScoringVersion | None, crm_key: int) -> ActiveModel:
    if row is None:
        return ActiveModel(crm_key, 0, "rules", 50, 70, 40, default_rules(), None)
    return ActiveModel(
        crm_key,
        row.version,
        row.mode,
        row.blend_learned,
        row.hot_at,
        row.warm_at,
        Rules.model_validate(row.rules or {}),
        None,
    )


async def latest_versions(db: AsyncSession, tenant_id: int) -> dict[int, ScoringVersion]:
    """The newest version of each model in the company, by crm_key."""
    rows = (
        await db.scalars(
            select(ScoringVersion)
            .where(ScoringVersion.tenant_id == tenant_id)
            .distinct(ScoringVersion.crm_key)
            .order_by(ScoringVersion.crm_key, ScoringVersion.version.desc())
        )
    ).all()
    return {row.crm_key: row for row in rows}


async def learned_rows(db: AsyncSession, tenant_id: int) -> dict[int, ScoringLearned]:
    rows = (
        await db.scalars(select(ScoringLearned).where(ScoringLearned.tenant_id == tenant_id))
    ).all()
    return {row.crm_key: row for row in rows}


class Resolver:
    """Finds the model for each lead's CRM, reading the company's models once."""

    def __init__(
        self, versions: dict[int, ScoringVersion], learned: dict[int, ScoringLearned]
    ) -> None:
        self.versions = versions
        self.learned = learned
        self._cache: dict[int, ActiveModel] = {}

    @classmethod
    async def load(cls, db: AsyncSession, tenant_id: int) -> "Resolver":
        return cls(await latest_versions(db, tenant_id), await learned_rows(db, tenant_id))

    def owner_key(self, crm_id: int | None) -> int:
        """Whose model scores this CRM's leads: its own, or the company's."""
        row = self.versions.get(crm_id or COMPANY) if crm_id else None
        if row is not None and not row.inherits:
            return int(crm_id or COMPANY)
        return COMPANY

    def for_key(self, key: int) -> ActiveModel:
        if key not in self._cache:
            active = _from_version(self.versions.get(key), key)
            learned = self.learned.get(key)
            if learned is not None and learned.status == "ready" and learned.model:
                active.learned = Model.from_json(learned.model)
            self._cache[key] = active
        return self._cache[key]

    def for_crm(self, crm_id: int | None) -> ActiveModel:
        return self.for_key(self.owner_key(crm_id))
