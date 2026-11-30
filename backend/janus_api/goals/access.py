"""Who may set, change and see which goals.

The company's or a workspace's target is the owner's and admins' call (people who see the whole
company). A manager sets targets for the people in his team; a rep sees her own target and the
company's, not every colleague's quota.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError


async def reach(db: AsyncSession, actor: Actor) -> list[int] | None:
    """The people whose goals this person may see and set; None for everyone."""
    from janus_api.crm.service import visible_owners

    return await visible_owners(db, actor.session.tenant_id, actor.user.id, actor.permissions)


async def ensure_may_set(
    db: AsyncSession, actor: Actor, subject_kind: str, subject_id: str | int | None
) -> None:
    from janus_api.org import overview as org

    if subject_kind != "person":
        if "leads:read_all" not in actor.permissions:
            raise ApiError(
                "forbidden",
                "Only an owner or admin sets the company's, a workspace's or a team's target.",
                403,
            )
        return
    if (
        subject_id is None
        or not str(subject_id).isdigit()
        or await org.active_role(db, actor.session.tenant_id, int(subject_id)) is None
    ):
        raise ApiError(
            "invalid_owner", "Choose someone who is an active member of this company.", 422
        )
    people = await reach(db, actor)
    if people is not None and int(subject_id) not in people:
        raise ApiError("forbidden", "That person is not in your team.", 403)


def may_see(people: list[int] | None, subject_kind: str, subject_id: str | int | None) -> bool:
    """Company, workspace and team targets are for everyone; a person's only within reach."""
    if subject_kind != "person" or people is None:
        return True
    return subject_id is not None and str(subject_id).isdigit() and int(subject_id) in people
