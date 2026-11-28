"""Email sequences: multi-step follow-up workflows."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.models import EmailSequence, Lead, SequenceEnrollment


def _out(s: EmailSequence) -> schemas.SequenceOut:
    return schemas.SequenceOut(
        id=str(s.id),
        name=s.name,
        description=s.description,
        steps=s.steps or [],
        active=s.active,
        createdBy=str(s.created_by),
        createdAt=s.created_at,
        updatedAt=s.updated_at,
    )


async def list_sequences(
    db: AsyncSession,
    tenant_id: int,
) -> list[schemas.SequenceOut]:
    rows = (
        (
            await db.execute(
                select(EmailSequence)
                .where(
                    EmailSequence.tenant_id == tenant_id,
                    EmailSequence.active.is_(True),
                )
                .order_by(EmailSequence.name)
            )
        )
        .scalars()
        .all()
    )
    return [_out(s) for s in rows]


async def create_sequence(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.SequenceIn,
) -> schemas.SequenceOut:
    steps = [step.model_dump() for step in data.steps]
    s = EmailSequence(
        tenant_id=tenant_id,
        name=data.name,
        description=data.description or None,
        steps=steps,
        created_by=user_id,
    )
    db.add(s)
    await db.flush()
    record(
        db,
        "crm.sequence.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"sequence": data.name, "steps": len(steps)},
    )
    return _out(s)


async def update_sequence(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    sequence_id: int,
    data: schemas.SequenceUpdate,
) -> schemas.SequenceOut:
    s = await db.scalar(
        select(EmailSequence).where(
            EmailSequence.tenant_id == tenant_id,
            EmailSequence.id == sequence_id,
        )
    )
    if not s:
        raise ApiError("sequence_not_found", "Email sequence not found", 404)
    if data.name is not None:
        s.name = data.name
    if data.description is not None:
        s.description = data.description or None
    if data.steps is not None:
        s.steps = [step.model_dump() for step in data.steps]
    if data.active is not None:
        s.active = data.active
    s.updated_at = now()
    await db.flush()
    return _out(s)


async def delete_sequence(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    sequence_id: int,
) -> None:
    s = await db.scalar(
        select(EmailSequence).where(
            EmailSequence.tenant_id == tenant_id,
            EmailSequence.id == sequence_id,
        )
    )
    if not s:
        raise ApiError("sequence_not_found", "Email sequence not found", 404)
    s.active = False
    s.updated_at = now()
    await db.flush()


# ---------------------------------------------------------------------------
# Enrollments
# ---------------------------------------------------------------------------


def _enrollment_out(e: SequenceEnrollment) -> schemas.EnrollmentOut:
    return schemas.EnrollmentOut(
        id=str(e.id),
        sequenceId=str(e.sequence_id),
        leadId=str(e.lead_id),
        contactId=str(e.contact_id) if e.contact_id else None,
        currentStep=e.current_step,
        status=e.status,
        enrolledBy=str(e.enrolled_by),
        enrolledAt=e.enrolled_at,
        nextStepAt=e.next_step_at,
        completedAt=e.completed_at,
    )


async def enroll_leads(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    sequence_id: int,
    data: schemas.EnrollIn,
) -> list[schemas.EnrollmentOut]:
    seq = await db.scalar(
        select(EmailSequence).where(
            EmailSequence.tenant_id == tenant_id,
            EmailSequence.id == sequence_id,
        )
    )
    if not seq:
        raise ApiError("sequence_not_found", "Email sequence not found", 404)
    if not seq.active:
        raise ApiError("sequence_inactive", "Cannot enroll in a paused sequence", 400)

    lead_ids = [int(lid) for lid in data.leadIds]
    leads = (
        await db.scalars(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id.in_(lead_ids)))
    ).all()
    if not leads:
        raise ApiError("no_valid_leads", "No valid leads found", 400)

    existing = {
        e.lead_id: e
        for e in (
            await db.scalars(
                select(SequenceEnrollment).where(
                    SequenceEnrollment.tenant_id == tenant_id,
                    SequenceEnrollment.sequence_id == sequence_id,
                    SequenceEnrollment.lead_id.in_([lead.id for lead in leads]),
                )
            )
        ).all()
    }

    enrolled = []
    for lead in leads:
        prev = existing.get(lead.id)
        if prev and prev.status == "active":
            continue
        if prev:
            prev.status = "active"
            prev.current_step = 0
            prev.enrolled_by = user_id
            prev.enrolled_at = now()
            prev.completed_at = None
            prev.next_step_at = None
            enrolled.append(prev)
        else:
            enrollment = SequenceEnrollment(
                tenant_id=tenant_id,
                sequence_id=sequence_id,
                lead_id=lead.id,
                contact_id=lead.contact_id if hasattr(lead, "contact_id") else None,
                enrolled_by=user_id,
            )
            db.add(enrollment)
            enrolled.append(enrollment)

    if enrolled:
        await db.flush()
        record(
            db,
            "crm.sequence.enrolled",
            user_id=user_id,
            tenant_id=tenant_id,
            details={
                "sequence": seq.name,
                "sequence_id": sequence_id,
                "count": len(enrolled),
            },
        )

    return [_enrollment_out(e) for e in enrolled]


async def list_enrollments(
    db: AsyncSession,
    tenant_id: int,
    sequence_id: int,
) -> list[schemas.EnrollmentOut]:
    rows = (
        await db.scalars(
            select(SequenceEnrollment)
            .where(
                SequenceEnrollment.tenant_id == tenant_id,
                SequenceEnrollment.sequence_id == sequence_id,
            )
            .order_by(SequenceEnrollment.enrolled_at.desc())
        )
    ).all()
    return [_enrollment_out(e) for e in rows]


async def enrollment_stats(
    db: AsyncSession,
    tenant_id: int,
    sequence_id: int,
) -> schemas.EnrollmentStatsOut:
    rows = (
        await db.execute(
            select(
                SequenceEnrollment.status,
                func.count(SequenceEnrollment.id),
            )
            .where(
                SequenceEnrollment.tenant_id == tenant_id,
                SequenceEnrollment.sequence_id == sequence_id,
            )
            .group_by(SequenceEnrollment.status)
        )
    ).all()
    counts: dict[str, int] = {r[0]: int(r[1]) for r in rows}
    return schemas.EnrollmentStatsOut(
        sequenceId=str(sequence_id),
        active=counts.get("active", 0),
        completed=counts.get("completed", 0),
        failed=counts.get("failed", 0),
        total=sum(counts.values()),
    )


async def unenroll(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    sequence_id: int,
    enrollment_id: int,
) -> None:
    enrollment = await db.scalar(
        select(SequenceEnrollment).where(
            SequenceEnrollment.tenant_id == tenant_id,
            SequenceEnrollment.sequence_id == sequence_id,
            SequenceEnrollment.id == enrollment_id,
        )
    )
    if not enrollment:
        raise ApiError("enrollment_not_found", "Enrollment not found", 404)
    enrollment.status = "cancelled"
    enrollment.completed_at = now()
    await db.flush()
    record(
        db,
        "crm.sequence.unenrolled",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "sequence_id": sequence_id,
            "enrollment_id": enrollment_id,
            "lead_id": enrollment.lead_id,
        },
    )
