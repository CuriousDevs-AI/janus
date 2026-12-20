"""A customer's projects under a privacy erasure (privacy/service.erase)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.person import ERASED, Person
from janus_api.projects.effort_models import ProjectChange, ProjectTimesheet
from janus_api.projects.models import Project
from janus_api.projects.planning_models import ProjectMilestone, ProjectTask
from janus_api.timeline import service as timeline

# What people typed about the work of a project, and how long it may be.
TYPED = (
    (ProjectMilestone, "name", 160),
    (ProjectTask, "title", 200),
    (ProjectChange, "description", 300),
    (ProjectTimesheet, "note", 300),
)


async def erase_client(db: AsyncSession, tenant_id: int, person: Person, keys: set[str]) -> None:
    """Takes the person out of their projects (`keys`: the screens' ids), which the Projects
    screen would otherwise show again from here: the client and name, the milestones, tasks,
    changes and hours, and the timeline. Dates, amounts, statuses and who did what stay."""
    projects = (
        await db.scalars(
            select(Project)
            .where(Project.tenant_id == tenant_id, Project.external_key.in_(keys))
            .with_for_update()
        )
    ).all()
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
