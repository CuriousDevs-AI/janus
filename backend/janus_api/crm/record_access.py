"""Whether a person may see one CRM record, for the things that hang off records (attachments,
custom field values, customer feedback and issues). Each follows its record: a rep sees what
hangs off her own leads, deals and customers, a manager his team's, owners and admins all."""

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError

RECORD_KINDS = ("lead", "deal", "contact", "customer")


async def ensure_visible(db: AsyncSession, actor: Actor, kind: str, record_id: int) -> None:
    """Not found unless the record exists in this company and the person may see it."""
    from janus_api.crm import deals
    from janus_api.crm.service import _visible_contact, _visible_lead

    tenant_id, user_id, permissions = actor.session.tenant_id, actor.user.id, actor.permissions
    if kind == "lead":
        await _visible_lead(db, tenant_id, user_id, permissions, record_id)
    elif kind == "deal":
        await deals.get(db, actor, record_id)
    elif kind in ("contact", "customer"):
        await _visible_contact(db, tenant_id, user_id, permissions, record_id)
    else:
        raise ApiError("not_found", "Record not found.", 404)
