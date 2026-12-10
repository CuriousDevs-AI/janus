"""Sequences: build a series of WhatsApp, email, call and task steps, add leads to it, and see
how it does. The worker carries the steps out (crm/sequences_runner.py).

Who may do what:
- everyone with CRM sees company sequences (and their own private ones) and the numbers for the
  people they can see;
- `sequences:manage` builds and changes company sequences; a rep with `leads:write` may build
  private ones for themselves;
- anyone with `leads:write` adds the leads they can see to a sequence they can see.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, delete, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.channels.models import SuppressionEntry, WhatsAppRateCard
from janus_api.channels.variables import VARIABLE_CATALOGUE
from janus_api.core.errors import ApiError
from janus_api.core.phones import phone_like
from janus_api.core.security import now
from janus_api.crm import field_security
from janus_api.crm import sequences_schemas as s
from janus_api.crm import sequences_send as send
from janus_api.crm import sequences_time as timing
from janus_api.crm.crm_access import CrmScope, crm_scope, visible_crm_ids
from janus_api.crm.models import Activity, Contact, CrmWorkspace, Deal, Lead
from janus_api.crm.sequences_models import (
    Sequence,
    SequenceEnrollment,
    SequenceStep,
    SequenceStepExecution,
)
from janus_api.crm.sequences_stops import LABELS
from janus_api.crm.template_models import MessageTemplate
from janus_api.org.models import Tenant
from janus_api.whatsapp.models import Conversation, Message, WhatsAppConnection

LIVE = ("active", "paused")
# An email template is ready to send once published (no Meta review for email).
EMAIL_READY = ("active", "approved")
TEMPLATE_STATE = {
    "draft": "has not been sent to Meta for approval yet",
    "ready": "has not been sent to Meta for approval yet",
    "active": "has not been sent to Meta for approval yet",
    "submitted": "is waiting for Meta approval",
    "pending_review": "is waiting for Meta approval",
    "pending": "is waiting for Meta approval",
    "rejected": "was rejected by Meta",
    "paused": "is paused by Meta",
    "disabled": "is disabled by Meta",
    "archived": "is archived",
}
SKIP_WORDS = {
    "not_found": "You cannot see this lead",
    "dnd": "Marked do not contact",
    "closed": "The lead is already won or lost",
    "already_enrolled": "Already in this sequence",
    "no_phone": "No phone number for the WhatsApp steps",
    "opted_out": "Sent STOP on WhatsApp",
    "no_whatsapp_opt_in": "No WhatsApp opt-in (the sequence sends a WhatsApp template)",
    "no_email": "No email address for the email steps",
    "email_suppressed": "Unsubscribed or bounced from email",
    "consent_withdrawn": "Withdrew consent for this sequence's channel",
    "workspace": "The lead is in a different CRM workspace from this sequence",
}


@dataclass(frozen=True)
class Who:
    tenant_id: int
    user_id: int
    permissions: list[str]

    @property
    def manages(self) -> bool:
        return "sequences:manage" in self.permissions

    @property
    def writes(self) -> bool:
        return "leads:write" in self.permissions


# --- Loading and access --------------------------------------------------------------------


async def _visible(db: AsyncSession, who: Who) -> list[Any]:
    conds: list[Any] = [Sequence.tenant_id == who.tenant_id]
    if not who.manages:
        conds.append(or_(Sequence.visibility == "company", Sequence.owner_id == who.user_id))
    crm_ids = await visible_crm_ids(db, who.tenant_id, who.user_id, who.permissions)
    if crm_ids is not None:
        conds.append(or_(Sequence.crm_id.is_(None), Sequence.crm_id.in_(crm_ids)))
    return conds


async def load(db: AsyncSession, who: Who, sequence_id: int, *, lock: bool = False) -> Sequence:
    query = select(Sequence).where(Sequence.id == sequence_id, *await _visible(db, who))
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise ApiError("sequence_not_found", "Sequence not found.", 404)
    return row


def can_edit(who: Who, seq: Sequence) -> bool:
    if seq.status == "archived":
        return False
    if who.manages:
        return True
    return seq.visibility == "private" and seq.owner_id == who.user_id and who.writes


def _require_edit(who: Who, seq: Sequence) -> None:
    if seq.status == "archived":
        raise ApiError("sequence_archived", "This sequence is archived; copy it to reuse it.", 409)
    if not can_edit(who, seq):
        raise ApiError(
            "forbidden",
            "Only people who manage sequences can change company sequences.",
            403,
        )


async def _scope(db: AsyncSession, who: Who) -> CrmScope:
    return await crm_scope(db, who.tenant_id, who.user_id, who.permissions)


def _enrollment_scope(scope: CrmScope) -> list[Any]:
    conds: list[Any] = [SequenceEnrollment.tenant_id == scope.tenant_id]
    conds += scope.workspace(SequenceEnrollment.crm_id)
    if scope.owners is not None:
        conds.append(
            or_(
                SequenceEnrollment.owner_id.in_(scope.owners),
                and_(
                    SequenceEnrollment.owner_id.is_(None),
                    SequenceEnrollment.enrolled_by == scope.user_id,
                ),
            )
        )
    return conds


async def _settings(
    db: AsyncSession, tenant_id: int, saved: dict[str, Any] | None
) -> dict[str, Any]:
    tenant = await db.get(Tenant, tenant_id)
    base = timing.defaults(
        tenant.timezone if tenant else None, (tenant.business_hours if tenant else None) or {}
    )
    return timing.merged(saved, base)


async def steps_of(
    db: AsyncSession, seq: Sequence, version: int | None = None
) -> list[SequenceStep]:
    return list(
        (
            await db.scalars(
                select(SequenceStep)
                .where(
                    SequenceStep.sequence_id == seq.id,
                    SequenceStep.version == (version or seq.version),
                )
                .order_by(SequenceStep.position)
            )
        ).all()
    )


async def _templates(db: AsyncSession, ids: set[int]) -> dict[int, MessageTemplate]:
    if not ids:
        return {}
    rows = (await db.scalars(select(MessageTemplate).where(MessageTemplate.id.in_(ids)))).all()
    return {t.id: t for t in rows}


def _step_out(step: SequenceStep, template: MessageTemplate | None) -> s.StepOut:
    return s.StepOut(
        id=str(step.id),
        position=step.position,
        kind=step.kind,
        delayMinutes=step.delay_minutes,
        delayLabel=timing.describe(step.delay_minutes),
        templateId=str(step.template_id) if step.template_id else None,
        templateName=template.name if template else None,
        templateStatus=template.status if template else None,
        templateCategory=template.category if template else None,
        config=s.StepConfig.model_validate(step.config or {}),
    )


# --- Counts --------------------------------------------------------------------------------


async def _counts(db: AsyncSession, scope: CrmScope, ids: list[int]) -> dict[int, s.Counts]:
    out = {i: s.Counts() for i in ids}
    if not ids:
        return out
    conds = [SequenceEnrollment.sequence_id.in_(ids), *_enrollment_scope(scope)]
    rows = (
        await db.execute(
            select(
                SequenceEnrollment.sequence_id,
                SequenceEnrollment.status,
                SequenceEnrollment.stop_reason,
                func.count(),
            )
            .where(*conds)
            .group_by(
                SequenceEnrollment.sequence_id,
                SequenceEnrollment.status,
                SequenceEnrollment.stop_reason,
            )
        )
    ).all()
    for sequence_id, status, reason, count in rows:
        c = out[int(sequence_id)]
        c.enrolled += int(count)
        if status in ("active", "paused", "completed", "stopped", "failed"):
            setattr(c, status, getattr(c, status) + int(count))
        if reason == "replied":
            c.replied += int(count)
    sent = (
        await db.execute(
            select(SequenceEnrollment.sequence_id, SequenceStepExecution.kind, func.count())
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .where(*conds, SequenceStepExecution.status.in_(("sent", "task_open", "task_done")))
            .group_by(SequenceEnrollment.sequence_id, SequenceStepExecution.kind)
        )
    ).all()
    for sequence_id, kind, count in sent:
        c = out[int(sequence_id)]
        if kind == "whatsapp":
            c.whatsappSent += int(count)
        elif kind == "email":
            c.emailSent += int(count)
        else:
            c.tasksCreated += int(count)
    return out


async def _owner_names(db: AsyncSession, ids: set[int | None]) -> dict[int, str]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    rows = (await db.execute(select(User.id, User.name).where(User.id.in_(wanted)))).all()
    return {int(r.id): r.name for r in rows}


async def _kinds(db: AsyncSession, seqs: list[Sequence]) -> dict[int, list[str]]:
    if not seqs:
        return {}
    rows = (
        await db.execute(
            select(SequenceStep.sequence_id, SequenceStep.kind, SequenceStep.version)
            .where(SequenceStep.sequence_id.in_([q.id for q in seqs]))
            .order_by(SequenceStep.sequence_id, SequenceStep.position)
        )
    ).all()
    version = {q.id: q.version for q in seqs}
    out: dict[int, list[str]] = {q.id: [] for q in seqs}
    for sequence_id, kind, step_version in rows:
        if step_version == version[int(sequence_id)]:
            out[int(sequence_id)].append(kind)
    return out


# --- Sequences -----------------------------------------------------------------------------


async def list_sequences(
    db: AsyncSession, who: Who, status: str | None, q: str | None
) -> list[s.SequenceListItem]:
    conds = await _visible(db, who)
    if status == "archived":
        conds.append(Sequence.status == "archived")
    elif status in ("draft", "active", "paused"):
        conds.append(Sequence.status == status)
    else:
        conds.append(Sequence.status != "archived")
    if q:
        conds.append(Sequence.name.ilike(f"%{q.strip()[:100]}%"))
    rows = list(
        (
            await db.scalars(
                select(Sequence).where(*conds).order_by(Sequence.updated_at.desc()).limit(500)
            )
        ).all()
    )
    scope = await _scope(db, who)
    counts = await _counts(db, scope, [r.id for r in rows])
    names = await _owner_names(db, {r.owner_id for r in rows})
    kinds = await _kinds(db, rows)
    return [
        s.SequenceListItem(
            id=str(r.id),
            name=r.name,
            description=r.description or "",
            status=r.status,
            visibility=r.visibility,
            ownerId=str(r.owner_id) if r.owner_id else None,
            ownerName=names.get(r.owner_id or 0),
            version=r.version,
            stepKinds=kinds.get(r.id, []),
            counts=counts[r.id],
            canEdit=can_edit(who, r),
            updatedAt=r.updated_at,
        )
        for r in rows
    ]


async def detail(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    seq = await load(db, who, sequence_id)
    steps = await steps_of(db, seq)
    templates = await _templates(db, {st.template_id for st in steps if st.template_id})
    scope = await _scope(db, who)
    counts = (await _counts(db, scope, [seq.id]))[seq.id]
    names = await _owner_names(db, {seq.owner_id})
    versions = (
        await db.execute(
            select(SequenceEnrollment.sequence_version, func.count())
            .where(SequenceEnrollment.sequence_id == seq.id, SequenceEnrollment.status.in_(LIVE))
            .group_by(SequenceEnrollment.sequence_version)
        )
    ).all()
    current = sum(int(n) for version, n in versions if version == seq.version)
    older = sum(int(n) for version, n in versions if version != seq.version)
    settings = await _settings(db, seq.tenant_id, seq.settings)
    return s.SequenceOut(
        id=str(seq.id),
        name=seq.name,
        description=seq.description or "",
        status=seq.status,
        visibility=seq.visibility,
        ownerId=str(seq.owner_id) if seq.owner_id else None,
        ownerName=names.get(seq.owner_id or 0),
        version=seq.version,
        stepKinds=[st.kind for st in steps],
        counts=counts,
        canEdit=can_edit(who, seq),
        updatedAt=seq.updated_at,
        settings=settings,
        steps=[_step_out(st, templates.get(st.template_id or 0)) for st in steps],
        problems=await problems(db, seq, steps, templates, settings),
        enrolledOnOlderVersions=older,
        liveOnCurrentVersion=current,
        canEnroll=who.writes and seq.status in LIVE,
        createdAt=seq.created_at,
        archivedAt=seq.archived_at,
    )


def _settings_dump(data: s.SettingsIn | None) -> dict[str, Any]:
    if data is None:
        return {}
    return data.model_dump(exclude_none=True)


async def create(db: AsyncSession, who: Who, data: s.SequenceIn) -> s.SequenceOut:
    if data.visibility == "company" and not who.manages:
        raise ApiError(
            "forbidden",
            "Only people who manage sequences can create company sequences; "
            "make it private to use it yourself.",
            403,
        )
    seq = Sequence(
        tenant_id=who.tenant_id,
        name=data.name,
        description=data.description.strip() or None,
        status="draft",
        owner_id=who.user_id,
        visibility=data.visibility,
        settings=_settings_dump(data.settings),
        version=1,
        created_by=who.user_id,
    )
    db.add(seq)
    await db.flush()
    record(
        db,
        "crm.sequence.created",
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        details={"sequence_id": seq.id, "sequence": seq.name, "visibility": seq.visibility},
    )
    return await detail(db, who, seq.id)


async def patch(
    db: AsyncSession, who: Who, sequence_id: int, data: s.SequencePatch
) -> s.SequenceOut:
    seq = await load(db, who, sequence_id, lock=True)
    _require_edit(who, seq)
    changed: list[str] = []
    if data.name is not None:
        name = field_security.kept_text(
            "name", data.name, seq.name, field_security.current().hidden
        )
        if name != seq.name:
            seq.name, changed = name, [*changed, "name"]
    if data.description is not None:
        seq.description, changed = data.description.strip() or None, [*changed, "description"]
    if data.visibility is not None and data.visibility != seq.visibility:
        if data.visibility == "company" and not who.manages:
            raise ApiError("forbidden", "Only people who manage sequences can share one.", 403)
        seq.visibility, changed = data.visibility, [*changed, "visibility"]
    if data.settings is not None:
        incoming = _settings_dump(data.settings)
        for key in ("whatsappNumberId", "mailboxId"):
            if key in data.settings.model_fields_set and getattr(data.settings, key) is None:
                incoming[key] = None
        seq.settings = {**(seq.settings or {}), **incoming}
        changed.append("settings")
    seq.updated_at = now()
    await db.flush()
    if changed:
        record(
            db,
            "crm.sequence.updated",
            user_id=who.user_id,
            tenant_id=who.tenant_id,
            details={"sequence_id": seq.id, "changed": ",".join(changed)},
        )
    return await detail(db, who, seq.id)


def _step_config(step: s.StepIn) -> dict[str, Any]:
    c = step.config
    if step.kind == "whatsapp":
        return {"text": c.text.strip(), "parameters": c.parameters}
    if step.kind == "email":
        return {"subject": c.subject.strip(), "threaded": c.threaded}
    return {
        "subject": c.subject.strip(),
        "instructions": c.instructions.strip(),
        "priority": c.priority,
        "dueInHours": c.dueInHours,
        "waitForCompletion": c.waitForCompletion,
    }


def _kept_config(
    config: dict[str, Any], old: list[dict[str, Any]], hidden: frozenset[str]
) -> dict[str, Any]:
    """A step's text (and each WhatsApp parameter) sent back as shown is the old steps' text
    (`field_security.kept_among`): steps are saved as new rows, which the column listener
    (`keep_stored_text`) never sees."""

    def kept(key: str, value: Any) -> Any:
        if isinstance(value, list):
            return [kept(key, v) for v in value]
        if not isinstance(value, str):
            return value
        stored = [o.get(key) for o in old]
        texts = [t for v in stored for t in (v if isinstance(v, list) else [v])]
        return field_security.kept_among(
            key, value, [t for t in texts if isinstance(t, str)], hidden
        )

    return {k: kept(k, v) for k, v in config.items()}


async def put_steps(db: AsyncSession, who: Who, sequence_id: int, data: s.StepsIn) -> s.SequenceOut:
    seq = await load(db, who, sequence_id, lock=True)
    _require_edit(who, seq)
    wanted = {int(st.templateId) for st in data.steps if st.templateId}
    found = await _templates(db, wanted)
    for index, st in enumerate(data.steps):
        if st.templateId and int(st.templateId) not in found:
            raise ApiError(
                "template_not_found", f"Step {index + 1}: that template was not found.", 422
            )
        if st.templateId and st.kind in ("call", "task"):
            raise ApiError(
                "template_not_allowed", f"Step {index + 1}: calls and tasks have no template.", 422
            )
        template = found.get(int(st.templateId)) if st.templateId else None
        if template is not None and template.channel != st.kind:
            raise ApiError(
                "template_channel",
                f"Step {index + 1}: choose a {st.kind.replace('whatsapp', 'WhatsApp')} template.",
                422,
            )
    hidden = field_security.current().hidden
    old = [row.config or {} for row in await steps_of(db, seq)] if hidden else []
    # Somebody is on the current version: they keep it, and the new steps become a new version.
    in_use = await db.scalar(
        select(func.count())
        .select_from(SequenceEnrollment)
        .where(
            SequenceEnrollment.sequence_id == seq.id,
            SequenceEnrollment.sequence_version == seq.version,
        )
    )
    if in_use:
        seq.version += 1
    else:
        await db.execute(
            delete(SequenceStep).where(
                SequenceStep.sequence_id == seq.id, SequenceStep.version == seq.version
            )
        )
    for index, st in enumerate(data.steps):
        db.add(
            SequenceStep(
                tenant_id=seq.tenant_id,
                sequence_id=seq.id,
                version=seq.version,
                position=index,
                kind=st.kind,
                delay_minutes=st.delayMinutes,
                template_id=int(st.templateId) if st.templateId else None,
                config=_kept_config(_step_config(st), old, hidden),
            )
        )
    seq.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.sequence.steps_changed",
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        details={"sequence_id": seq.id, "version": seq.version, "steps": len(data.steps)},
    )
    after = await steps_of(db, seq)
    if seq.status == "active" and await problems(db, seq, after, None, None):
        # A live sequence never runs with a broken step: it waits until the step is fixed.
        seq.status = "paused"
        record(
            db,
            "crm.sequence.paused",
            user_id=who.user_id,
            tenant_id=who.tenant_id,
            details={"sequence_id": seq.id, "reason": "steps_need_attention"},
        )
        await db.flush()
    return await detail(db, who, seq.id)


async def problems(
    db: AsyncSession,
    seq: Sequence,
    steps: list[SequenceStep],
    templates: dict[int, MessageTemplate] | None,
    settings: dict[str, Any] | None,
) -> list[s.Problem]:
    """Everything that stops the sequence from running, step by step."""
    if templates is None:
        templates = await _templates(db, {st.template_id for st in steps if st.template_id})
    settings = settings or await _settings(db, seq.tenant_id, seq.settings)
    out: list[s.Problem] = []
    if not steps:
        out.append(s.Problem(code="no_steps", message="Add the first step."))
    for st in steps:
        n = st.position + 1
        template = templates.get(st.template_id or 0)
        config = st.config or {}
        if st.kind == "whatsapp":
            text = str(config.get("text") or "").strip()
            if template is None and not text:
                out.append(
                    s.Problem(
                        code="missing_message",
                        message=f"Step {n}: choose an approved template or write a message.",
                        stepIndex=st.position,
                    )
                )
            if template is not None:
                if template.channel != "whatsapp":
                    out.append(
                        s.Problem(
                            code="template_channel",
                            message=f"Step {n}: choose a WhatsApp template.",
                            stepIndex=st.position,
                        )
                    )
                elif template.status != "approved":
                    words = TEMPLATE_STATE.get(template.status, f"is {template.status}")
                    out.append(
                        s.Problem(
                            code="template_not_approved",
                            message=f"Step {n}: template “{template.name}” {words}.",
                            stepIndex=st.position,
                        )
                    )
                positions, _ = send.placeholders(template)
                chosen = [p for p in config.get("parameters") or [] if p]
                mapped = await send.template_mapping(db, template)
                if positions and len(chosen) < len(positions) and len(mapped) < len(positions):
                    out.append(
                        s.Problem(
                            code="missing_parameter",
                            message=f"Step {n}: choose a value for each {{{{n}}}} in the template.",
                            stepIndex=st.position,
                        )
                    )
        elif st.kind == "email":
            if template is None or template.channel != "email" or template.archived_at:
                out.append(
                    s.Problem(
                        code="template_missing",
                        message=f"Step {n}: choose an email template.",
                        stepIndex=st.position,
                    )
                )
            elif template.status not in EMAIL_READY:
                # A draft email template is still being written: publish it before it is sent.
                out.append(
                    s.Problem(
                        code="template_not_ready",
                        message=(
                            f"Step {n}: template “{template.name}” is a draft; publish it first."
                        ),
                        stepIndex=st.position,
                    )
                )
        elif not str(config.get("subject") or "").strip():
            out.append(
                s.Problem(
                    code="missing_subject",
                    message=f"Step {n}: say what the {st.kind} is about.",
                    stepIndex=st.position,
                )
            )
    kinds = {st.kind for st in steps}
    for kind, key, label in (
        ("whatsapp", "whatsappNumberId", "WhatsApp number"),
        ("email", "mailboxId", "mailbox"),
    ):
        if kind not in kinds:
            continue
        account = await send.channel_account(db, kind, settings.get(key))
        if account is None or not await send.is_connected(db, account):
            out.append(
                s.Problem(
                    code=f"{kind}_not_connected",
                    message=f"Connect a {label} in Customer chats before this sequence can send.",
                )
            )
    return out


async def _set_status(db: AsyncSession, who: Who, sequence_id: int, action: str) -> s.SequenceOut:
    seq = await load(db, who, sequence_id, lock=True)
    _require_edit(who, seq)
    moves = {
        "activate": (("draft", "paused"), "active"),
        "pause": (("active",), "paused"),
        "resume": (("paused",), "active"),
        "archive": (("draft", "active", "paused"), "archived"),
    }
    allowed, target = moves[action]
    if seq.status not in allowed:
        verb = {"activate": "turned on", "pause": "paused", "resume": "resumed"}.get(
            action, "archived"
        )
        raise ApiError("invalid_status", f"A {seq.status} sequence cannot be {verb}.", 409)
    stopped = 0
    if target == "active":
        found = await problems(db, seq, await steps_of(db, seq), None, None)
        if found:
            raise ApiError(found[0].code, found[0].message, 422)
    if target == "archived":
        live = (
            await db.scalars(
                select(SequenceEnrollment)
                .where(
                    SequenceEnrollment.sequence_id == seq.id, SequenceEnrollment.status.in_(LIVE)
                )
                .with_for_update()
            )
        ).all()
        for e in live:
            await stop(db, e, "sequence_archived", by=who.user_id, notify=False)
        stopped = len(live)
        seq.archived_at = now()
    seq.status = target
    seq.updated_at = now()
    await db.flush()
    event = {"activate": "activated", "pause": "paused", "resume": "resumed", "archive": "archived"}
    record(
        db,
        f"crm.sequence.{event[action]}",
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        details={"sequence_id": seq.id, "sequence": seq.name, "stopped": stopped},
    )
    return await detail(db, who, seq.id)


async def activate(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    return await _set_status(db, who, sequence_id, "activate")


async def pause(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    return await _set_status(db, who, sequence_id, "pause")


async def resume(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    return await _set_status(db, who, sequence_id, "resume")


async def archive(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    return await _set_status(db, who, sequence_id, "archive")


async def duplicate(db: AsyncSession, who: Who, sequence_id: int) -> s.SequenceOut:
    source = await load(db, who, sequence_id)
    if not who.writes:
        raise ApiError("forbidden", "You cannot create sequences.", 403)
    visibility = source.visibility if who.manages else "private"
    copy = Sequence(
        tenant_id=who.tenant_id,
        name=f"{source.name} (copy)"[:200],
        description=source.description,
        status="draft",
        owner_id=who.user_id,
        visibility=visibility,
        crm_id=source.crm_id,
        settings=dict(source.settings or {}),
        version=1,
        created_by=who.user_id,
    )
    db.add(copy)
    await db.flush()
    for st in await steps_of(db, source):
        db.add(
            SequenceStep(
                tenant_id=who.tenant_id,
                sequence_id=copy.id,
                version=1,
                position=st.position,
                kind=st.kind,
                delay_minutes=st.delay_minutes,
                template_id=st.template_id,
                config=dict(st.config or {}),
            )
        )
    await db.flush()
    record(
        db,
        "crm.sequence.duplicated",
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        details={"sequence_id": copy.id, "from_sequence_id": source.id},
    )
    return await detail(db, who, copy.id)


# --- Builder helpers -----------------------------------------------------------------------


async def options(db: AsyncSession, who: Who) -> s.OptionsOut:
    templates = (
        await db.scalars(
            select(MessageTemplate)
            .where(
                MessageTemplate.tenant_id == who.tenant_id,
                MessageTemplate.channel.in_(("whatsapp", "email")),
                MessageTemplate.archived_at.is_(None),
                MessageTemplate.status != "archived",
            )
            .order_by(MessageTemplate.channel, MessageTemplate.name)
        )
    ).all()
    rates = {
        r.category: r
        for r in (
            await db.scalars(
                select(WhatsAppRateCard)
                .where(WhatsAppRateCard.country_code == "IN")
                .order_by(WhatsAppRateCard.effective_from)
            )
        ).all()
    }
    out_templates = []
    for t in templates:
        header, body, footer = send.template_body(t)
        positions, named = send.placeholders(t)
        rate = rates.get((t.category or "").lower()) if t.channel == "whatsapp" else None
        out_templates.append(
            s.TemplateOption(
                id=str(t.id),
                name=t.name,
                channel=t.channel,
                status=t.status,
                approved=t.status in EMAIL_READY
                if t.channel == "email"
                else t.status == "approved",
                category=t.category,
                language=t.language,
                subject=t.subject or "",
                body="\n".join(filter(None, [header, body, footer]))
                if t.channel == "whatsapp"
                else body,
                placeholders=positions,
                namedVariables=named,
                costPerMessage=float(rate.cost_per_message) if rate else None,
                costCurrency=rate.currency if rate else None,
            )
        )
    numbers = []
    for row in (
        await db.scalars(
            select(WhatsAppConnection).order_by(
                WhatsAppConnection.channel,
                WhatsAppConnection.is_default.desc(),
                WhatsAppConnection.id,
            )
        )
    ).all():
        numbers.append(
            s.NumberOption(
                id=str(row.connection_id),
                label=row.label or row.verified_name or row.display_phone,
                channel="email" if row.channel == "email" else "whatsapp",
                connected=await send.is_connected(db, row),
                isDefault=row.is_default,
            )
        )
    stages_raw = await db.scalar(
        select(CrmWorkspace.pipeline_stages)
        .where(CrmWorkspace.tenant_id == who.tenant_id)
        .order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.id)
        .limit(1)
    )
    stages = [
        s.StageOption(key=str(x.get("key")), label=str(x.get("label") or x.get("key")))
        for x in (stages_raw or [])
        if isinstance(x, dict) and x.get("key")
    ]
    return s.OptionsOut(
        templates=out_templates,
        numbers=numbers,
        variables=[
            s.VariableOption(**v) for v in VARIABLE_CATALOGUE if not v["key"].startswith("invoice.")
        ],
        stages=stages,
        defaults=await _settings(db, who.tenant_id, None),
    )


async def preview(db: AsyncSession, who: Who, sequence_id: int, data: s.PreviewIn) -> s.PreviewOut:
    seq = await load(db, who, sequence_id)
    if data.steps is not None:
        if data.position >= len(data.steps):
            raise ApiError("step_not_found", "That step does not exist.", 404)
        raw = data.steps[data.position]
        kind = raw.kind
        template_id = int(raw.templateId) if raw.templateId else None
        config = _step_config(raw)
    else:
        steps = await steps_of(db, seq)
        if data.position >= len(steps):
            raise ApiError("step_not_found", "That step does not exist.", 404)
        kind = steps[data.position].kind  # type: ignore[assignment]
        template_id = steps[data.position].template_id
        config = steps[data.position].config or {}
    template = (await _templates(db, {template_id})).get(template_id) if template_id else None
    lead_name = None
    sample = data.leadId is None
    thread = None
    if data.leadId is not None:
        scope = await _scope(db, who)
        row = (
            await db.execute(
                select(Lead, Contact)
                .join(Contact, Contact.id == Lead.contact_id)
                .where(Lead.id == int(data.leadId), *scope.leads())
            )
        ).first()
        if row is None:
            raise ApiError("lead_not_found", "Lead not found.", 404)
        lead, contact = row
        values = await send.context(db, who.tenant_id, lead, contact, lead.owner_id or who.user_id)
        lead_name = field_security.contact_label(
            contact.name, contact.phone_e164, contact.email, f"Lead #{lead.id}"
        )
        if kind == "whatsapp":
            settings = await _settings(db, seq.tenant_id, seq.settings)
            account = await send.channel_account(db, "whatsapp", settings.get("whatsappNumberId"))
            if account is not None:
                thread = await db.scalar(
                    select(Conversation).where(
                        Conversation.connection_id == account.connection_id,
                        Conversation.contact_id == contact.id,
                    )
                )
    else:
        values = send.sample_context()
        tenant = await db.get(Tenant, who.tenant_id)
        values["company.name"] = tenant.name if tenant else values["company.name"]
    if kind in ("call", "task"):
        missing: list[str] = []
        return s.PreviewOut(
            kind=kind,
            mode="task",
            subject=send.fill(str(config.get("subject") or ""), values, missing),
            body=send.fill(str(config.get("instructions") or ""), values, missing),
            missing=sorted(set(missing)),
            sample=sample,
            leadName=lead_name,
        )
    # With a sample, show the text a customer whose window is open would get, else the template.
    open_window = send.window_open(thread) if thread is not None else template is None
    rendered = await send.render(db, kind, template, config, values, window_open=open_window)
    return s.PreviewOut(
        kind=kind,
        mode=rendered.mode,
        subject=rendered.subject,
        body=rendered.body,
        missing=sorted({m for m in rendered.missing if m}),
        sample=sample,
        leadName=lead_name,
    )


# --- Enrolment -----------------------------------------------------------------------------


async def enroll(
    db: AsyncSession, who: Who, sequence_id: int, lead_ids: list[int], source: str = "manual"
) -> s.EnrollOut:
    if not who.writes:
        raise ApiError("forbidden", "You cannot add leads to sequences.", 403)
    seq = await load(db, who, sequence_id)
    if seq.status not in LIVE:
        raise ApiError(
            "sequence_not_live",
            "Turn this sequence on before adding people to it."
            if seq.status == "draft"
            else "This sequence is archived.",
            409,
        )
    steps = await steps_of(db, seq)
    if not steps:
        raise ApiError("no_steps", "This sequence has no steps yet.", 409)
    settings = await _settings(db, seq.tenant_id, seq.settings)
    kinds = {st.kind for st in steps}
    template_only_whatsapp = any(
        st.kind == "whatsapp"
        and st.template_id
        and not str((st.config or {}).get("text") or "").strip()
        for st in steps
    )
    scope = await _scope(db, who)
    wanted = list(dict.fromkeys(lead_ids))
    rows = (
        await db.execute(
            select(Lead, Contact)
            .join(Contact, Contact.id == Lead.contact_id)
            .where(Lead.id.in_(wanted), *scope.leads())
        )
    ).all()
    found = {lead.id: (lead, contact) for lead, contact in rows}
    contact_ids = [c.id for _, c in found.values()]
    live = set(
        (
            await db.scalars(
                select(SequenceEnrollment.contact_id).where(
                    SequenceEnrollment.sequence_id == seq.id,
                    SequenceEnrollment.status.in_(LIVE),
                    SequenceEnrollment.contact_id.in_(contact_ids),
                )
            )
        ).all()
    )
    opted_out = set(
        (
            await db.scalars(
                select(Conversation.contact_id).where(
                    Conversation.contact_id.in_(contact_ids), Conversation.opted_out_at.is_not(None)
                )
            )
        ).all()
    )
    from janus_api.privacy.consent import withdrawn_for

    no_consent: set[int] = set()
    for purpose, channel in (("whatsapp", "whatsapp"), ("marketing_email", "email")):
        if channel in kinds:
            no_consent |= await withdrawn_for(db, who.tenant_id, contact_ids, purpose)
    emails = [c.email.lower() for _, c in found.values() if c.email]
    suppressed = (
        set(
            (
                await db.scalars(
                    select(SuppressionEntry.recipient).where(
                        SuppressionEntry.tenant_id == who.tenant_id,
                        SuppressionEntry.recipient.in_(emails),
                    )
                )
            ).all()
        )
        if emails
        else set()
    )
    closed = set(
        (
            await db.scalars(
                select(Deal.lead_id).where(
                    Deal.tenant_id == who.tenant_id,
                    Deal.lead_id.in_(list(found)),
                    Deal.stage.in_(("won", "lost")),
                )
            )
        ).all()
    )
    seen: dict[int, int] = {
        int(contact): int(last or 0)
        for contact, last in (
            await db.execute(
                select(Conversation.contact_id, func.max(Message.id))
                .join(Message, Message.conversation_id == Conversation.id)
                .where(Conversation.contact_id.in_(contact_ids), Message.direction == "inbound")
                .group_by(Conversation.contact_id)
            )
        ).all()
    }
    first_at = timing.after_delay(now(), steps[0].delay_minutes, settings)
    added: list[s.EnrolledLead] = []
    skipped: list[s.SkippedLead] = []
    for lead_id in wanted:
        if lead_id not in found:
            skipped.append(
                s.SkippedLead(
                    leadId=str(lead_id),
                    name=f"Lead #{lead_id}",
                    reason="not_found",
                    message=SKIP_WORDS["not_found"],
                )
            )
            continue
        lead, contact = found[lead_id]
        name = field_security.contact_label(
            contact.name, contact.phone_e164, contact.email, f"Lead #{lead_id}"
        )
        reason = None
        if seq.crm_id is not None and lead.crm_id != seq.crm_id:
            reason = "workspace"
        elif contact.do_not_contact:
            reason = "dnd"
        elif lead.stage in ("won", "lost") or lead.id in closed:
            reason = "closed"
        elif contact.id in live:
            reason = "already_enrolled"
        elif "whatsapp" in kinds and not contact.phone_e164:
            reason = "no_phone"
        elif "whatsapp" in kinds and contact.id in opted_out:
            reason = "opted_out"
        elif template_only_whatsapp and not contact.whatsapp_opt_in:
            reason = "no_whatsapp_opt_in"
        elif "email" in kinds and not contact.email:
            reason = "no_email"
        elif "email" in kinds and contact.email and contact.email.lower() in suppressed:
            reason = "email_suppressed"
        elif contact.id in no_consent:
            reason = "consent_withdrawn"
        if reason:
            skipped.append(
                s.SkippedLead(
                    leadId=str(lead_id), name=name, reason=reason, message=SKIP_WORDS[reason]
                )
            )
            continue
        e = SequenceEnrollment(
            tenant_id=who.tenant_id,
            sequence_id=seq.id,
            sequence_version=seq.version,
            lead_id=lead.id,
            contact_id=contact.id,
            crm_id=lead.crm_id,
            owner_id=lead.owner_id or who.user_id,
            current_step=0,
            status="active",
            source=source,
            lead_stage=lead.stage,
            last_inbound_id=seen.get(contact.id, 0),
            enrolled_by=who.user_id,
            enrolled_at=now(),
            next_step_at=first_at,
        )
        db.add(e)
        await db.flush()
        live.add(contact.id)
        added.append(
            s.EnrolledLead(
                leadId=str(lead_id), name=name, enrollmentId=str(e.id), nextStepAt=first_at
            )
        )
    if added or skipped:
        record(
            db,
            "crm.sequence.enrolled",
            user_id=who.user_id,
            tenant_id=who.tenant_id,
            details={
                "sequence_id": seq.id,
                "sequence": seq.name,
                "added": len(added),
                "skipped": len(skipped),
                "source": source,
            },
        )
    return s.EnrollOut(added=added, skipped=skipped)


async def enroll_from_workflow(
    db: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    permissions: list[str] | set[str],
    sequence_id: int,
    lead_id: int,
) -> dict[str, Any]:
    """The workflow step "Add to sequence": the same checks as adding someone by hand. A lead
    who is already in the sequence counts as done, so a retried run adds nothing."""
    who = Who(tenant_id, user_id, sorted(permissions))
    seq = await load(db, who, sequence_id)
    result = await enroll(db, who, sequence_id, [lead_id], source="workflow")
    if result.added:
        first = result.added[0]
        return {
            "detail": f"Added to the sequence “{seq.name}”",
            "output": {"sequenceId": seq.id, "enrollmentId": int(first.enrollmentId)},
        }
    skip = result.skipped[0]
    if skip.reason == "already_enrolled":
        return {
            "detail": f"Already in the sequence “{seq.name}”",
            "output": {"sequenceId": seq.id, "skipped": skip.reason},
        }
    if skip.reason == "not_found":
        raise ApiError("lead_not_found", "The person this run acts for cannot see this lead.", 404)
    return {
        "detail": f"Not added to “{seq.name}”: {skip.message}",
        "output": {"sequenceId": seq.id, "skipped": skip.reason},
    }


async def stop(
    db: AsyncSession,
    e: SequenceEnrollment,
    reason: str,
    *,
    by: int | None = None,
    notify: bool = True,
) -> None:
    if e.status not in LIVE:
        return
    e.status, e.stop_reason = "stopped", reason
    e.stopped_at = e.updated_at = now()
    e.next_step_at, e.wait_activity_id = None, None
    if reason == "replied":
        from janus_api.crm.sequences_stops import first_reply_at

        reply = await first_reply_at(db, e)
        if reply is not None:
            last = await db.scalar(
                select(SequenceStepExecution)
                .where(
                    SequenceStepExecution.enrollment_id == e.id,
                    SequenceStepExecution.status == "sent",
                    SequenceStepExecution.message_id < reply.id,
                )
                .order_by(SequenceStepExecution.step_index.desc())
                .limit(1)
            )
            if last is not None:
                last.replied_at = max(reply.created_at, last.executed_at or reply.created_at)
    if reason == "bounced":
        from janus_api.channels.outbound import add_suppression

        email = await db.scalar(select(Contact.email).where(Contact.id == e.contact_id))
        if email:
            await add_suppression(
                db,
                e.tenant_id,
                "email",
                email.lower(),
                "bounce",
                contact_id=e.contact_id,
                source="sequence_bounce",
            )
    await db.flush()
    if (
        notify
        and e.owner_id
        and reason in ("replied", "meeting", "opted_out", "unsubscribed", "bounced")
    ):
        from janus_api.whatsapp import routing

        name = (
            await db.scalar(select(Contact.name).where(Contact.id == e.contact_id)) or "A customer"
        )
        title = (
            await db.scalar(select(Sequence.name).where(Sequence.id == e.sequence_id))
            or "a sequence"
        )
        routing.notify(
            e.tenant_id,
            [e.owner_id],
            {
                "title": f"{name}: {LABELS.get(reason, reason).lower()}",
                "body": f"{title} stopped for them.",
                "url": f"/sequences/{e.sequence_id}?tab=people",
                "tag": f"sequence-{e.id}",
            },
        )


async def stop_for_contact(db: AsyncSession, tenant_id: int, contact_id: int, reason: str) -> int:
    rows = (
        await db.scalars(
            select(SequenceEnrollment)
            .where(
                SequenceEnrollment.tenant_id == tenant_id,
                SequenceEnrollment.contact_id == contact_id,
                SequenceEnrollment.status.in_(LIVE),
            )
            .with_for_update()
        )
    ).all()
    for e in rows:
        await stop(db, e, reason)
    return len(rows)


# --- People --------------------------------------------------------------------------------


async def _enrollment_rows(db: AsyncSession, conds: list[Any], limit: int) -> list[s.EnrollmentOut]:
    rows = (
        await db.execute(
            select(
                SequenceEnrollment,
                Sequence.name,
                Contact.name,
                Contact.company,
                Contact.phone_e164,
                Contact.email,
            )
            .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
            .join(Contact, Contact.id == SequenceEnrollment.contact_id)
            .where(*conds)
            .order_by(SequenceEnrollment.id.desc())
            .limit(limit)
        )
    ).all()
    owners = await _owner_names(db, {r[0].owner_id for r in rows})
    totals: dict[tuple[int, int], int] = {}
    kinds: dict[tuple[int, int, int], str] = {}
    pairs = {(r[0].sequence_id, r[0].sequence_version) for r in rows}
    if pairs:
        step_rows = (
            await db.execute(
                select(
                    SequenceStep.sequence_id,
                    SequenceStep.version,
                    SequenceStep.position,
                    SequenceStep.kind,
                ).where(
                    or_(
                        *[
                            and_(SequenceStep.sequence_id == a, SequenceStep.version == b)
                            for a, b in pairs
                        ]
                    )
                )
            )
        ).all()
        for sequence_id, version, position, kind in step_rows:
            totals[(sequence_id, version)] = totals.get((sequence_id, version), 0) + 1
            kinds[(sequence_id, version, position)] = kind
    out = []
    for e, sequence_name, name, company, phone, email in rows:
        out.append(
            s.EnrollmentOut(
                id=str(e.id),
                sequenceId=str(e.sequence_id),
                sequenceName=sequence_name,
                leadId=str(e.lead_id),
                leadName=field_security.contact_label(name, phone, email, f"Lead #{e.lead_id}"),
                company=company or "",
                contactId=str(e.contact_id),
                ownerId=str(e.owner_id) if e.owner_id else None,
                ownerName=owners.get(e.owner_id or 0),
                status=e.status,
                stopReason=e.stop_reason,
                stopLabel=LABELS.get(e.stop_reason or "", None) if e.stop_reason else None,
                pauseReason=e.pause_reason,
                currentStep=e.current_step,
                stepsTotal=totals.get((e.sequence_id, e.sequence_version), 0),
                currentKind=kinds.get((e.sequence_id, e.sequence_version, e.current_step)),
                waitingOnTask=e.wait_activity_id is not None,
                nextStepAt=e.next_step_at if e.status == "active" else None,
                lastStepAt=e.last_step_at,
                enrolledAt=e.enrolled_at,
                completedAt=e.completed_at,
                stoppedAt=e.stopped_at,
                source=e.source,
                version=e.sequence_version,
                canChange=e.status in LIVE,
            )
        )
    return out


async def enrollments(
    db: AsyncSession,
    who: Who,
    sequence_id: int,
    status: str | None,
    q: str | None,
    after_id: int,
    limit: int,
) -> s.EnrollmentPage:
    seq = await load(db, who, sequence_id)
    scope = await _scope(db, who)
    conds: list[Any] = [SequenceEnrollment.sequence_id == seq.id, *_enrollment_scope(scope)]
    if status in ("active", "paused", "completed", "stopped", "failed"):
        conds.append(SequenceEnrollment.status == status)
    if q:
        term = f"%{q.strip()[:100]}%"
        conds.append(
            or_(
                field_security.text_like(Contact.name, term),
                field_security.text_like(Contact.company, term),
                Contact.email.ilike(term) if field_security.searchable("email") else false(),
                Contact.phone_e164.ilike(phone_like(q[:100]))
                if field_security.searchable("phone")
                else false(),
            )
        )
    total = await db.scalar(
        select(func.count())
        .select_from(SequenceEnrollment)
        .join(Contact, Contact.id == SequenceEnrollment.contact_id)
        .where(*conds)
    )
    if after_id:
        conds.append(SequenceEnrollment.id < after_id)
    items = await _enrollment_rows(db, conds, limit + 1)
    more = len(items) > limit
    items = items[:limit]
    return s.EnrollmentPage(
        items=items, nextAfterId=items[-1].id if more and items else None, total=int(total or 0)
    )


async def lead_sequences(db: AsyncSession, who: Who, lead_id: int) -> list[s.EnrollmentOut]:
    scope = await _scope(db, who)
    visible = await db.scalar(select(Lead.id).where(Lead.id == lead_id, *scope.leads()))
    if visible is None:
        raise ApiError("lead_not_found", "Lead not found.", 404)
    return await _enrollment_rows(
        db,
        [SequenceEnrollment.lead_id == lead_id, SequenceEnrollment.tenant_id == who.tenant_id],
        50,
    )


async def change_enrollments(db: AsyncSession, who: Who, data: s.BulkAction) -> s.BulkOut:
    if not who.writes:
        raise ApiError("forbidden", "You cannot change sequence enrolments.", 403)
    scope = await _scope(db, who)
    rows = (
        await db.scalars(
            select(SequenceEnrollment)
            .where(SequenceEnrollment.id.in_([int(i) for i in data.ids]), *_enrollment_scope(scope))
            .with_for_update()
        )
    ).all()
    if not rows:
        raise ApiError("enrollment_not_found", "Nobody was found to change.", 404)
    changed = 0
    for e in rows:
        if data.action == "pause" and e.status == "active":
            e.status, e.pause_reason, e.updated_at = "paused", "manual", now()
            changed += 1
        elif data.action == "resume" and e.status == "paused":
            e.status, e.pause_reason, e.updated_at = "active", None, now()
            if e.next_step_at is not None and e.next_step_at < now():
                e.next_step_at = now()
            changed += 1
        elif data.action == "stop" and e.status in LIVE:
            await stop(db, e, "manual", by=who.user_id, notify=False)
            changed += 1
    await db.flush()
    if changed:
        record(
            db,
            "crm.sequence.enrollment_changed",
            user_id=who.user_id,
            tenant_id=who.tenant_id,
            details={"action": data.action, "count": changed},
        )
    return s.BulkOut(changed=changed, unchanged=len(data.ids) - changed)


# --- Report --------------------------------------------------------------------------------


def _ist_range(from_date: str | None, to_date: str | None) -> list[Any]:
    from zoneinfo import ZoneInfo

    ist = ZoneInfo("Asia/Kolkata")
    conds: list[Any] = []
    try:
        if from_date:
            start = datetime.fromisoformat(from_date).replace(tzinfo=ist)
            conds.append(SequenceEnrollment.enrolled_at >= start)
        if to_date:
            end = datetime.fromisoformat(to_date).replace(tzinfo=ist) + timedelta(days=1)
            conds.append(SequenceEnrollment.enrolled_at < end)
    except ValueError as error:
        raise ApiError("invalid_date", "Use dates like 2026-11-29.", 422) from error
    return conds


async def report(
    db: AsyncSession, who: Who, sequence_id: int, from_date: str | None, to_date: str | None
) -> s.ReportOut:
    seq = await load(db, who, sequence_id)
    scope = await _scope(db, who)
    conds = [
        SequenceEnrollment.sequence_id == seq.id,
        *_enrollment_scope(scope),
        *_ist_range(from_date, to_date),
    ]
    counts = s.Counts()
    reasons: dict[str, int] = {}
    for status, reason, n in (
        await db.execute(
            select(SequenceEnrollment.status, SequenceEnrollment.stop_reason, func.count())
            .where(*conds)
            .group_by(SequenceEnrollment.status, SequenceEnrollment.stop_reason)
        )
    ).all():
        counts.enrolled += int(n)
        setattr(counts, status, getattr(counts, status, 0) + int(n))
        if status == "stopped" and reason:
            reasons[reason] = reasons.get(reason, 0) + int(n)
        if reason == "replied":
            counts.replied += int(n)
    delivered = Message.status.in_(("delivered", "read"))
    sent = SequenceStepExecution.status == "sent"
    step_rows = (
        await db.execute(
            select(
                SequenceStepExecution.step_index,
                SequenceStepExecution.kind,
                func.count(),
                func.count().filter(sent),
                func.count().filter(and_(sent, delivered)),
                func.count().filter(and_(sent, Message.status == "read")),
                func.count().filter(SequenceStepExecution.replied_at.is_not(None)),
                func.count().filter(
                    or_(
                        SequenceStepExecution.status == "failed",
                        and_(sent, Message.status == "failed"),
                    )
                ),
                func.count().filter(SequenceStepExecution.status == "skipped"),
                func.count().filter(SequenceStepExecution.status.in_(("task_open", "task_done"))),
                func.count().filter(Activity.completed_at.is_not(None)),
            )
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .outerjoin(Message, Message.id == SequenceStepExecution.message_id)
            .outerjoin(Activity, Activity.id == SequenceStepExecution.activity_id)
            .where(*conds)
            .group_by(SequenceStepExecution.step_index, SequenceStepExecution.kind)
            .order_by(SequenceStepExecution.step_index)
        )
    ).all()
    steps = await steps_of(db, seq)
    by_pos: dict[int, s.ReportStep] = {}
    for st in steps:
        by_pos[st.position] = s.ReportStep(
            position=st.position,
            kind=st.kind,
            label=_step_label(st.kind, st.position, st.delay_minutes),
            reached=0,
            sent=0,
            delivered=0,
            read=0,
            replied=0,
            failed=0,
            skipped=0,
            tasksCreated=0,
            tasksDone=0,
        )
    channels: dict[str, s.ChannelReport] = {}
    for (
        index,
        kind,
        reached,
        n_sent,
        n_delivered,
        n_read,
        n_replied,
        n_failed,
        n_skipped,
        n_tasks,
        n_done,
    ) in step_rows:
        row = by_pos.get(index) or s.ReportStep(
            position=index,
            kind=kind or "task",
            label=_step_label(kind or "task", index, None),
            reached=0,
            sent=0,
            delivered=0,
            read=0,
            replied=0,
            failed=0,
            skipped=0,
            tasksCreated=0,
            tasksDone=0,
        )
        row.reached += reached
        row.sent += n_sent
        row.delivered += n_delivered
        row.read += n_read
        row.replied += n_replied
        row.failed += n_failed
        row.skipped += n_skipped
        row.tasksCreated += n_tasks
        row.tasksDone += n_done
        by_pos[index] = row
        if kind in ("whatsapp", "email"):
            ch = channels.setdefault(
                kind, s.ChannelReport(channel=kind, sent=0, replied=0, failed=0)
            )
            ch.sent += n_sent
            ch.replied += n_replied
            ch.failed += n_failed
    from janus_api.crm.email_tracking import sequence_step_counts

    for index, tracked in (await sequence_step_counts(db, conds)).items():
        if index in by_pos:
            step = by_pos[index]
            step.tracked, step.opened = tracked.tracked, tracked.opened
            step.openedLikelyHuman = tracked.opened_likely_human
            step.clicked, step.clickedLikelyHuman = tracked.clicked, tracked.clicked_likely_human
    for ch in channels.values():
        if ch.channel == "whatsapp":
            counts.whatsappSent = ch.sent
        else:
            counts.emailSent = ch.sent
    counts.tasksCreated = sum(r.tasksCreated for r in by_pos.values())
    older = await db.scalar(
        select(func.count())
        .select_from(SequenceEnrollment)
        .where(*conds, SequenceEnrollment.sequence_version != seq.version)
    )
    return s.ReportOut(
        counts=counts,
        replyRate=round(counts.replied / counts.enrolled, 4) if counts.enrolled else None,
        stopReasons=[
            s.ReasonCount(reason=k, label=LABELS.get(k, k), count=v)
            for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])
        ],
        steps=[by_pos[k] for k in sorted(by_pos)],
        channels=list(channels.values()),
        olderVersions=int(older or 0),
        fromDate=from_date,
        toDate=to_date,
    )


def _step_label(kind: str, position: int, delay: int | None) -> str:
    names = {"whatsapp": "WhatsApp", "email": "Email", "call": "Call", "task": "Task"}
    wait = f" · after {timing.describe(delay).lower()}" if delay else ""
    return f"Step {position + 1}: {names.get(kind, kind)}{wait}"


# --- The rep's queue -----------------------------------------------------------------------


async def queue(db: AsyncSession, who: Who, everyone: bool) -> list[s.QueueItem]:
    scope = await _scope(db, who)
    conds = [
        *scope.activities(),
        Activity.source == "sequence",
        Activity.completed_at.is_(None),
        SequenceEnrollment.status.in_(LIVE),
    ]
    if not everyone:
        conds.append(Activity.assigned_to == who.user_id)
    rows = (
        await db.execute(
            select(Activity, SequenceStepExecution, SequenceEnrollment, Sequence.name, Contact)
            .join(SequenceStepExecution, SequenceStepExecution.activity_id == Activity.id)
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
            .join(Contact, Contact.id == SequenceEnrollment.contact_id)
            .where(*conds)
            .order_by(Activity.due_at.asc().nulls_last(), Activity.id)
            .limit(300)
        )
    ).all()
    names = await _owner_names(db, {r[0].assigned_to for r in rows})
    moment = now()
    return [
        s.QueueItem(
            activityId=str(a.id),
            kind="call" if a.kind == "call" else "task",
            subject=subject,
            instructions=instructions or "",
            priority=a.priority,
            dueAt=a.due_at,
            overdue=bool(a.due_at and a.due_at < moment),
            sequenceId=str(e.sequence_id),
            sequenceName=name,
            enrollmentId=str(e.id),
            stepNumber=x.step_index + 1,
            leadId=str(e.lead_id),
            leadName=field_security.contact_label(
                c.name, c.phone_e164, c.email, f"Lead #{e.lead_id}"
            ),
            company=c.company or "",
            phone=c.phone_e164,
            contactId=str(c.id),
            doNotContact=c.do_not_contact,
            assignedTo=str(a.assigned_to) if a.assigned_to else None,
            assignedName=names.get(a.assigned_to or 0),
        )
        for a, x, e, name, c in rows
        for subject, instructions in [field_security.task_text(a)]
    ]


OUTCOMES = {
    "connected": "connected",
    "no_answer": "no_answer",
    "call_back": "call_back_later",
    "not_interested": "not_interested",
    "done": "completed",
}


async def task_outcome(
    db: AsyncSession, who: Who, activity_id: int, data: s.OutcomeIn
) -> dict[str, str]:
    from janus_api.crm import activities
    from janus_api.crm import schemas as crm_schemas

    row = (
        await db.execute(
            select(SequenceStepExecution, SequenceEnrollment)
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .where(
                SequenceStepExecution.activity_id == activity_id,
                SequenceStepExecution.tenant_id == who.tenant_id,
            )
        )
    ).first()
    if row is None:
        raise ApiError("not_found", "This is not a sequence task.", 404)
    execution, e = row
    await activities.complete_activity(
        db,
        who.tenant_id,
        who.user_id,
        who.permissions,
        activity_id,
        crm_schemas.ActivityCompleteIn(outcome=OUTCOMES[data.outcome], note=data.note),
    )
    execution.status = "task_done"
    if data.outcome == "not_interested":
        locked = await db.get(SequenceEnrollment, e.id, with_for_update=True)
        if locked is not None:
            await stop(db, locked, "not_interested", by=who.user_id, notify=False)
    await db.flush()
    record(
        db,
        "crm.sequence.task_outcome",
        user_id=who.user_id,
        tenant_id=who.tenant_id,
        details={"activity_id": activity_id, "enrollment_id": e.id, "outcome": data.outcome},
    )
    return {"status": "stopped" if data.outcome == "not_interested" else "continues"}


async def refresh_task_states(db: AsyncSession, enrollment_id: int) -> None:
    """Marks a call or task step done once its activity is completed (from any screen)."""
    await db.execute(
        update(SequenceStepExecution)
        .where(
            SequenceStepExecution.enrollment_id == enrollment_id,
            SequenceStepExecution.status == "task_open",
            SequenceStepExecution.activity_id.in_(
                select(Activity.id).where(
                    or_(Activity.completed_at.is_not(None), Activity.deleted_at.is_not(None))
                )
            ),
        )
        .values(
            status=case(
                (SequenceStepExecution.status == "task_open", "task_done"),
                else_=SequenceStepExecution.status,
            )
        )
    )
