"""The money a project holds on its budget line in Finance.

A project draws its budget when it is created (the Projects screen, noted "Project: <name>"),
an approved change draws or releases the difference, and closing hands back what was not spent.
The amounts are worked out from the project's own movements, never from its budget: budgets were
changed before changes moved money, so a budget does not say what was drawn.
"""

from dataclasses import dataclass
from datetime import datetime

from fastapi import Request, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.calendar import today_in
from janus_api.finance.models import FinanceBudgetLine, FinanceBudgetMovement
from janus_api.finance.router import MovementOut, MovementRequest, _move


@dataclass(frozen=True)
class BudgetedProject:
    id: int
    key: str
    name: str
    recorded_at: datetime


async def _first_draw(
    db: AsyncSession, tenant_id: int, project: BudgetedProject
) -> FinanceBudgetMovement | None:
    """The draw the project was created with. The screen keys it on the project; one from before
    that is known by its note and, among projects of the same name, by when it was made: the
    project is recorded right after its draw."""
    draws = select(FinanceBudgetMovement).where(
        FinanceBudgetMovement.tenant_id == tenant_id, FinanceBudgetMovement.kind == "draw"
    )
    keyed: FinanceBudgetMovement | None = await db.scalar(
        draws.where(FinanceBudgetMovement.idempotency_key == f"project:{project.key}")
    )
    if keyed is not None:
        return keyed
    apart = func.extract("epoch", FinanceBudgetMovement.created_at - project.recorded_at)
    noted: FinanceBudgetMovement | None = await db.scalar(
        draws.where(
            FinanceBudgetMovement.note == f"Project: {project.name}",
            FinanceBudgetMovement.idempotency_key.not_like("project:%"),
            FinanceBudgetMovement.idempotency_key.not_like("project-%"),
        )
        .order_by(func.abs(apart), FinanceBudgetMovement.id)
        .limit(1)
    )
    return noted


async def move_project_budget(
    db: AsyncSession,
    actor: Actor,
    request: Request,
    project: BudgetedProject,
    *,
    to_paise: int,
    may_draw: bool,
    reason: str,
) -> MovementOut | None:
    """Draws or releases so the project holds `to_paise` on its line; the caller has locked the
    project. `reason` names what moved it, once per project. Without `may_draw` money only goes
    back to the line. None when nothing moved: a project that never drew has no line."""
    tenant_id = actor.session.tenant_id
    first = await _first_draw(db, tenant_id, project)
    if first is None:
        return None
    line = await db.scalar(
        select(FinanceBudgetLine).where(FinanceBudgetLine.id == first.line_id).with_for_update()
    )
    if line is None:
        return None
    later = await db.scalar(
        select(func.coalesce(func.sum(FinanceBudgetMovement.amount_paise), 0)).where(
            FinanceBudgetMovement.tenant_id == tenant_id,
            FinanceBudgetMovement.line_id == line.id,
            FinanceBudgetMovement.id > first.id,
            or_(
                FinanceBudgetMovement.idempotency_key.like(f"project-{project.id}:%"),
                # A release from before they were keyed on the project.
                and_(
                    FinanceBudgetMovement.kind == "release",
                    FinanceBudgetMovement.note == f"Project: {project.name}",
                    FinanceBudgetMovement.idempotency_key.not_like("project-%"),
                ),
            ),
        )
    )
    difference = to_paise - (first.amount_paise + int(later or 0))
    if difference == 0 or (difference > 0 and not may_draw):
        return None
    return await _move(
        kind="draw" if difference > 0 else "release",
        sign=1 if difference > 0 else -1,
        key=line.external_key,
        data=MovementRequest(
            amount_paise=abs(difference),
            note=f"Project: {project.name}",
            booked_on=today_in("Asia/Kolkata"),
        ),
        idempotency_key=f"project-{project.id}:{reason}",
        actor=actor,
        db=db,
        request=request,
        response=Response(),
    )
