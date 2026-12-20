"""A customer's projects under a privacy erasure (privacy/service.erase)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.person import ERASED, Person
from janus_api.projects.models import Project


async def erase_client(db: AsyncSession, tenant_id: int, person: Person, keys: set[str]) -> None:
    """Takes the person out of the client and name of their projects (`keys`: the screens' ids),
    which the Projects screen would otherwise show again from here."""
    rows = await db.scalars(
        select(Project)
        .where(Project.tenant_id == tenant_id, Project.external_key.in_(keys))
        .with_for_update()
    )
    for project in rows.all():
        project.client = ERASED
        project.name = person.scrub(project.name)[:160]
