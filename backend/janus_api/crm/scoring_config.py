"""CRM Management → Lead scoring: the admin's models, their versions, a live preview, and the
learned model (trained weekly by the worker, or when asked)."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.crm import scoring_learn, scoring_signals
from janus_api.crm.models import Contact, CrmWorkspace, CustomFieldDef, Deal, Lead, LeadScore
from janus_api.crm.schemas import ScoreReason
from janus_api.crm.scoring import custom_labels, score_facts
from janus_api.crm.scoring_facts import gather
from janus_api.crm.scoring_models import (
    COMPANY,
    ActiveModel,
    Resolver,
    ScoringLearned,
    ScoringVersion,
)
from janus_api.crm.scoring_rules import GRADE_LABELS, Rules, default_rules

log = logging.getLogger("janus")

Mode = Literal["rules", "learned", "blend"]


class ModelIn(BaseModel):
    mode: Mode = "rules"
    blendLearned: int = Field(50, ge=0, le=100)
    hotAt: int = Field(70, ge=2, le=100)
    warmAt: int = Field(40, ge=1, le=99)
    rules: Rules = Field(default_factory=Rules)
    # A CRM going back to the company's model (its own rules are kept in the history).
    inherits: bool = False
    note: str = Field("", max_length=300)

    @model_validator(mode="after")
    def _bands(self) -> "ModelIn":
        if self.warmAt >= self.hotAt:
            raise ValueError("Warm must start below Hot.")
        return self


class PreviewIn(ModelIn):
    pass


Grade = Literal["hot", "warm", "cold"]


class PreviewLead(BaseModel):
    leadId: str
    name: str
    company: str
    source: str
    stage: str
    currentScore: int | None
    currentGrade: Grade | None
    score: int
    grade: Grade
    rulesScore: int
    learnedScore: int | None
    reasons: list[ScoreReason]


class PreviewOut(BaseModel):
    """Typed so the asker's field access scrubs the leads' names and companies."""

    method: Mode
    learnedReady: bool
    leads: list[PreviewLead]


def _key(raw: str) -> int:
    if raw == "company":
        return COMPANY
    if raw.isdigit() and len(raw) <= 18 and int(raw) > 0:
        return int(raw)
    raise ApiError("not_found", "Scoring model not found.", 404)


async def _crm(db: AsyncSession, tenant_id: int, key: int) -> CrmWorkspace | None:
    if key == COMPANY:
        return None
    crm = await db.scalar(
        select(CrmWorkspace).where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == key)
    )
    if crm is None:
        raise ApiError("not_found", "CRM workspace not found.", 404)
    return crm


def _version_out(row: ScoringVersion | None, names: dict[int, str]) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "version": row.version,
        "inherits": row.inherits,
        "mode": row.mode,
        "blendLearned": row.blend_learned,
        "hotAt": row.hot_at,
        "warmAt": row.warm_at,
        "note": row.note,
        "savedBy": names.get(row.created_by or 0, ""),
        "savedAt": row.created_at.isoformat() if row.created_at else None,
    }


def _model_out(active: ActiveModel) -> dict[str, Any]:
    return {
        "version": active.version,
        "mode": active.mode,
        "method": active.method,
        "blendLearned": active.blend_learned,
        "hotAt": active.hot_at,
        "warmAt": active.warm_at,
        "rules": active.rules.model_dump(),
    }


def _learned_out(row: ScoringLearned | None) -> dict[str, Any]:
    if row is None:
        return {
            "status": "waiting",
            "won": 0,
            "lost": 0,
            "trainedAt": None,
            "requested": False,
            "minWon": scoring_learn.MIN_WON,
            "minLost": scoring_learn.MIN_LOST,
            "metrics": {},
        }
    return {
        "status": row.status,
        "won": row.won,
        "lost": row.lost,
        "trainedAt": row.trained_at.isoformat() if row.trained_at else None,
        "requested": row.requested_at is not None,
        "minWon": scoring_learn.MIN_WON,
        "minLost": scoring_learn.MIN_LOST,
        "metrics": row.metrics or {},
    }


async def _user_names(db: AsyncSession, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(User.id, User.name).where(User.id.in_(ids)))).all()
    return {int(i): str(n or "") for i, n in rows}


async def overview(db: AsyncSession, tenant_id: int) -> dict[str, Any]:
    """Every model in the company (the company's and each CRM's), what can be scored, and the
    learned model's state for each."""
    resolver = await Resolver.load(db, tenant_id)
    names = await _user_names(
        db, {v.created_by for v in resolver.versions.values() if v.created_by}
    )
    crms = (
        await db.execute(
            select(CrmWorkspace.id, CrmWorkspace.name, CrmWorkspace.is_default)
            .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.active.is_(True))
            .order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.name)
        )
    ).all()
    models = [
        {
            "key": "company",
            "name": "Company model",
            "ownModel": True,
            "current": _model_out(resolver.for_key(COMPANY)),
            "saved": _version_out(resolver.versions.get(COMPANY), names),
            "learned": _learned_out(resolver.learned.get(COMPANY)),
        }
    ]
    for crm_id, crm_name, _default in crms:
        own = resolver.owner_key(crm_id) == crm_id
        models.append(
            {
                "key": str(crm_id),
                "name": crm_name,
                "ownModel": own,
                "current": _model_out(resolver.for_key(crm_id if own else COMPANY)),
                "saved": _version_out(resolver.versions.get(crm_id), names),
                "learned": _learned_out(resolver.learned.get(crm_id)) if own else None,
            }
        )
    fields = (
        await db.execute(
            select(
                CustomFieldDef.id,
                CustomFieldDef.field_name,
                CustomFieldDef.entity_type,
                CustomFieldDef.field_type,
                CustomFieldDef.field_options,
            )
            .where(
                CustomFieldDef.tenant_id == tenant_id,
                CustomFieldDef.active.is_(True),
                CustomFieldDef.entity_type.in_(("lead", "contact")),
            )
            .order_by(CustomFieldDef.entity_type, CustomFieldDef.sort_order, CustomFieldDef.id)
        )
    ).all()
    return {
        "models": models,
        "defaultRules": default_rules().model_dump(),
        "signals": [
            {
                "key": s.key,
                "label": s.label,
                "learned": s.key not in scoring_signals.NOT_FOR_LEARNING,
            }
            for s in scoring_signals.registered()
        ],
        "customFields": [
            {
                "id": str(i),
                "name": name,
                "on": "customer" if entity == "contact" else "lead",
                "type": ftype,
                "options": (opts or {}).get("options", []) if isinstance(opts, dict) else [],
            }
            for i, name, entity, ftype, opts in fields
        ],
        "grades": [{"value": k, "label": v} for k, v in GRADE_LABELS.items()],
    }


async def history(db: AsyncSession, tenant_id: int, raw_key: str) -> list[dict[str, Any]]:
    key = _key(raw_key)
    await _crm(db, tenant_id, key)
    rows = (
        await db.scalars(
            select(ScoringVersion)
            .where(ScoringVersion.tenant_id == tenant_id, ScoringVersion.crm_key == key)
            .order_by(ScoringVersion.version.desc())
            .limit(50)
        )
    ).all()
    names = await _user_names(db, {r.created_by for r in rows if r.created_by})
    return [{**(_version_out(r, names) or {}), "rules": r.rules} for r in rows]


def _candidate(key: int, data: ModelIn, resolver: Resolver, version: int) -> ActiveModel:
    learned = resolver.for_key(key).learned
    return ActiveModel(
        key, version, data.mode, data.blendLearned, data.hotAt, data.warmAt, data.rules, learned
    )


def _open_leads_of(key: int, resolver: Resolver) -> list[Any]:
    """The filter for open leads scored by this model."""
    where: list[Any] = [Lead.stage.not_in(("converted", "lost"))]
    if key == COMPANY:
        own = [k for k in resolver.versions if k != COMPANY and resolver.owner_key(k) == k]
        if own:
            where.append(or_(Lead.crm_id.is_(None), Lead.crm_id.not_in(own)))
    else:
        where.append(Lead.crm_id == key)
    return where


async def rescore_model_later(
    db: AsyncSession, tenant_id: int, key: int, resolver: Resolver | None = None
) -> int:
    """Asks the worker to rescore, in its batches, every open lead this model scores."""
    resolver = resolver or await Resolver.load(db, tenant_id)
    ids = (
        await db.scalars(
            select(Lead.id).where(Lead.tenant_id == tenant_id, *_open_leads_of(key, resolver))
        )
    ).all()
    if not ids:
        return 0
    await db.execute(
        text(
            "INSERT INTO crm_jobs (tenant_id, kind, ref_id)"
            " SELECT :t, 'lead_score', unnest(CAST(:ids AS bigint[]))"
            " ON CONFLICT (tenant_id, kind, ref_id) DO UPDATE"
            " SET requested_at = now(), available_at = LEAST(crm_jobs.available_at, now()),"
            " attempts = 0"
        ),
        {"t": tenant_id, "ids": list(ids)},
    )
    return len(ids)


async def save(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    raw_key: str,
    data: ModelIn,
    ip: str | None,
) -> dict[str, Any]:
    key = _key(raw_key)
    crm = await _crm(db, tenant_id, key)
    if key == COMPANY and data.inherits:
        raise ApiError("invalid_model", "The company model cannot follow itself.", 422)
    # One saver at a time per model: the version numbers stay in order.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('crm_scoring'), :k)"),
        {"k": int((tenant_id * 1_000_003 + key) % 2_147_483_647)},
    )
    last = await db.scalar(
        select(func.max(ScoringVersion.version)).where(
            ScoringVersion.tenant_id == tenant_id, ScoringVersion.crm_key == key
        )
    )
    version = int(last or 0) + 1
    row = ScoringVersion(
        tenant_id=tenant_id,
        crm_key=key,
        version=version,
        inherits=data.inherits,
        mode=data.mode,
        blend_learned=data.blendLearned,
        hot_at=data.hotAt,
        warm_at=data.warmAt,
        rules=data.rules.model_dump(),
        note=data.note.strip(),
        created_by=user_id,
    )
    db.add(row)
    await db.flush()
    record(
        db,
        "crm.lead_scoring.saved",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={
            "model": crm.name if crm else "Company model",
            "crm_key": key,
            "version": version,
            "mode": data.mode,
            "inherits": data.inherits,
        },
    )
    resolver = await Resolver.load(db, tenant_id)
    # A CRM that gets or drops its own model moves leads between models: rescore both sides.
    queued = await rescore_model_later(db, tenant_id, key, resolver)
    if key != COMPANY and data.inherits:
        queued = await rescore_model_later(db, tenant_id, COMPANY, resolver)
    if data.mode != "rules":
        # A first learned model for a CRM's own model is trained soon, not next week.
        await _ask_training(db, tenant_id, COMPANY if data.inherits else key)
    return {"version": version, "queued": queued}


async def _ask_training(db: AsyncSession, tenant_id: int, key: int) -> None:
    await db.execute(
        text(
            "INSERT INTO crm_scoring_learned (tenant_id, crm_key, status, requested_at)"
            " VALUES (:t, :k, 'waiting', now())"
            " ON CONFLICT (tenant_id, crm_key) DO UPDATE SET requested_at = now()"
            " WHERE crm_scoring_learned.trained_at IS NULL"
        ),
        {"t": tenant_id, "k": key},
    )


async def request_retrain(
    db: AsyncSession, tenant_id: int, user_id: int, raw_key: str
) -> dict[str, Any]:
    key = _key(raw_key)
    await _crm(db, tenant_id, key)
    await db.execute(
        text(
            "INSERT INTO crm_scoring_learned (tenant_id, crm_key, status, requested_at)"
            " VALUES (:t, :k, 'waiting', now())"
            " ON CONFLICT (tenant_id, crm_key) DO UPDATE SET requested_at = now()"
        ),
        {"t": tenant_id, "k": key},
    )
    record(
        db,
        "crm.lead_scoring.retrain_requested",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_key": key},
    )
    return {"requested": True}


async def preview(
    db: AsyncSession, tenant_id: int, raw_key: str, data: ModelIn, limit: int = 10
) -> PreviewOut:
    """With these settings, how the 10 most recent leads of this model would score, beside
    what they score now. Nothing is saved."""
    key = _key(raw_key)
    await _crm(db, tenant_id, key)
    resolver = await Resolver.load(db, tenant_id)
    where: list[Any] = []
    if key == COMPANY:
        own = [k for k in resolver.versions if k != COMPANY and resolver.owner_key(k) == k]
        if own:
            where.append(or_(Lead.crm_id.is_(None), Lead.crm_id.not_in(own)))
    else:
        where.append(Lead.crm_id == key)
    rows = (
        await db.execute(
            select(Lead.id, Contact.name, Contact.company, Lead.source, Lead.stage)
            .join(Contact, and_(Contact.tenant_id == Lead.tenant_id, Contact.id == Lead.contact_id))
            .where(Lead.tenant_id == tenant_id, *where)
            .order_by(Lead.created_at.desc(), Lead.id.desc())
            .limit(limit)
        )
    ).all()
    ids = [int(r[0]) for r in rows]
    now = datetime.now(UTC)
    facts = await gather(db, tenant_id, ids, now=now)
    names = await custom_labels(db, tenant_id)
    candidate = _candidate(key, data, resolver, 0)
    current = {
        int(lead_id): (int(score), grade)
        for lead_id, score, grade in (
            await db.execute(
                select(LeadScore.lead_id, LeadScore.score, LeadScore.grade).where(
                    LeadScore.tenant_id == tenant_id, LeadScore.lead_id.in_(ids)
                )
            )
        ).all()
    }
    leads = []
    for lead_id, name, company, source, stage in rows:
        if lead_id not in facts:
            continue
        s = score_facts(candidate, facts[lead_id], now, names)
        now_score, now_grade = current.get(int(lead_id), (None, None))
        leads.append(
            PreviewLead.model_validate(
                {
                    "leadId": str(lead_id),
                    "name": name or "New lead",
                    "company": company or "",
                    "source": source,
                    "stage": stage,
                    "currentScore": now_score,
                    "currentGrade": now_grade,
                    "score": s.score,
                    "grade": s.grade,
                    "rulesScore": s.rules_score,
                    "learnedScore": s.learned_score,
                    "reasons": s.reasons,
                }
            )
        )
    return PreviewOut.model_validate(
        {"method": candidate.method, "learnedReady": candidate.learned is not None, "leads": leads}
    )


# --- Learning -----------------------------------------------------------------------------------

YEAR = timedelta(days=365)


async def outcomes(
    db: AsyncSession, tenant_id: int, key: int, now: datetime
) -> list[tuple[int, bool, datetime]]:
    """(lead id, won, when) for leads won or lost in the last 12 months, in this model's scope
    (the company model learns from every CRM)."""
    where: list[Any] = [Lead.tenant_id == tenant_id]
    if key != COMPANY:
        where.append(Lead.crm_id == key)
    rows = (
        await db.execute(
            select(
                Lead.id,
                Lead.stage,
                Lead.lost_at,
                Lead.last_activity_at,
                Deal.stage,
                Deal.won_at,
                Deal.lost_at,
            )
            .outerjoin(Deal, and_(Deal.tenant_id == Lead.tenant_id, Deal.lead_id == Lead.id))
            .where(
                *where,
                or_(Deal.won_at.is_not(None), Lead.stage == "lost", Deal.stage == "lost"),
            )
        )
    ).all()
    since = now - YEAR
    out = []
    for lead_id, _lead_stage, lead_lost, last_act, deal_stage, won_at, deal_lost in rows:
        if won_at is not None and deal_stage != "lost":
            won, when = True, won_at
        else:
            won, when = False, deal_lost or lead_lost or last_act
        if when is not None and when >= since:
            out.append((int(lead_id), won, when))
    return out


async def train(db: AsyncSession, tenant_id: int, key: int, now: datetime | None = None) -> str:
    """Fits (or says why not) this model's learned part, stores it, and when the model uses it,
    asks for its open leads to be rescored. Returns the status."""
    now = now or datetime.now(UTC)
    resolver = await Resolver.load(db, tenant_id)
    active = resolver.for_key(key)
    closed = await outcomes(db, tenant_id, key, now)
    until = {lead_id: when for lead_id, _won, when in closed}
    won_by = {lead_id: won for lead_id, won, _when in closed}
    examples: list[scoring_learn.Example] = []
    ids = list(until)
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        facts = await gather(db, tenant_id, chunk, until=until, now=now)
        examples.extend(scoring_learn.Example(f, won_by[i]) for i, f in facts.items())
    labels = scoring_signals.labels()
    signals = [k for k in labels if k not in scoring_signals.NOT_FOR_LEARNING]
    result = scoring_learn.learn(examples, signals, labels, active.hot_at, active.warm_at)
    values = {
        "status": result.status,
        "won": result.won,
        "lost": result.lost,
        "model": result.model.to_json() if result.model else {},
        "metrics": result.metrics,
        "trained_at": now,
        "requested_at": None,
    }
    await db.execute(
        text(
            "INSERT INTO crm_scoring_learned"
            " (tenant_id, crm_key, status, won, lost, model, metrics, trained_at, requested_at)"
            " VALUES (:t, :k, :status, :won, :lost, CAST(:model AS jsonb), CAST(:metrics AS jsonb),"
            " :trained_at, NULL)"
            " ON CONFLICT (tenant_id, crm_key) DO UPDATE SET status = EXCLUDED.status,"
            " won = EXCLUDED.won, lost = EXCLUDED.lost, model = EXCLUDED.model,"
            " metrics = EXCLUDED.metrics, trained_at = EXCLUDED.trained_at, requested_at = NULL"
        ),
        {
            "t": tenant_id,
            "k": key,
            **values,
            "model": json.dumps(values["model"]),
            "metrics": json.dumps(values["metrics"]),
        },
    )
    if active.mode != "rules":
        await rescore_model_later(db, tenant_id, key, await Resolver.load(db, tenant_id))
    return result.status


LEARN_EVERY = 600.0
_next_learn = 0.0


async def learn_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """The worker's weekly retrain: a few due models per pass, each in its own transaction."""
    global _next_learn
    if time.monotonic() < _next_learn:
        return False
    async with factory() as db, db.begin():
        due = (
            await db.execute(text("SELECT * FROM public.scoring_retrain_due(:n)"), {"n": 5})
        ).all()
    if not due:
        _next_learn = time.monotonic() + LEARN_EVERY
        return False
    for row in due:
        tenant_id, key = int(row.tenant_id), int(row.crm_key)
        try:
            async with factory() as db, db.begin():
                await set_context(db, tenant_id=tenant_id)
                await train(db, tenant_id, key)
        except Exception as error:
            log.warning(
                json.dumps(
                    {
                        "event": "lead_scoring_training_failed",
                        "tenant_id": tenant_id,
                        "crm_key": key,
                        "exception_type": type(error).__name__,
                    }
                )
            )
            async with factory() as db, db.begin():
                await set_context(db, tenant_id=tenant_id)
                await db.execute(
                    text(
                        "INSERT INTO crm_scoring_learned (tenant_id, crm_key, status, trained_at)"
                        " VALUES (:t, :k, 'failed', now()) ON CONFLICT (tenant_id, crm_key)"
                        " DO UPDATE SET status = 'failed', trained_at = now(),"
                        " requested_at = NULL"
                    ),
                    {"t": tenant_id, "k": key},
                )
    return True
