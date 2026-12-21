"""A customer's projects under a privacy erasure (privacy/service.erase)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.person import ERASED, Person
from janus_api.finance import service as finance
from janus_api.projects.effort_models import ProjectChange, ProjectTimesheet
from janus_api.projects.models import Project
from janus_api.projects.planning_models import ProjectMilestone, ProjectTask
from janus_api.team import service as team
from janus_api.timeline import service as timeline

# What people typed about the work of a project, and how long it may be.
TYPED = (
    (ProjectMilestone, "name", 160),
    (ProjectTask, "title", 200),
    (ProjectChange, "description", 300),
    (ProjectTimesheet, "note", 300),
)


async def erase_client(
    db: AsyncSession, tenant_id: int, person: Person, named: dict[str, str]
) -> None:
    """Takes the person out of their projects (`named`: the screens' ids, with the names the
    screens had for them), which the Projects screen would otherwise show again from here: the
    client and name, the milestones, tasks, changes and hours, the timeline and the project's
    channel, and the name in what Finance wrote about the budget each drew. Dates, amounts,
    statuses and who did what stay."""
    keys = set(named)
    projects = (
        await db.scalars(
            select(Project)
            .where(Project.tenant_id == tenant_id, Project.external_key.in_(keys))
            .with_for_update()
        )
    ).all()
    names = {*named.values(), *(project.name for project in projects)}
    for project in projects:
        project.client = ERASED
        project.name = person.scrub(project.name)[:160]
    ids = [project.id for project in projects]
    for model, field, limit in TYPED:
        rows = await db.scalars(
            select(model).where(model.tenant_id == tenant_id, model.project_id.in_(ids))
        )
        for row in rows.all():
            setattr(row, field, person.scrub(getattr(row, field))[:limit])
    await timeline.erase_person(db, tenant_id, person, keys)
    await team.erase_project_channels(db, tenant_id, person, keys)
    # Another project still called the same is not theirs to rename.
    kept = await db.scalars(
        select(Project.name).where(
            Project.tenant_id == tenant_id,
            Project.name.in_(names),
            Project.external_key.not_in(keys),
        )
    )
    renamed = {name: person.scrub(name) for name in names - set(kept.all())}
    await finance.erase_project_notes(db, tenant_id, renamed)
