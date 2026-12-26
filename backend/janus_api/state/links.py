"""The CRM customer a project is linked to, which only the saved Projects store holds.

Finance is told that customer's GST state for the project's bills, so a link counts only when
someone who may open the customer made it: otherwise saving a link would be a way to ask about
any customer.
"""

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.crm import overview as crm
from janus_api.state.models import WorkspaceState
from janus_api.state.privacy import Record, _lists, _records

PROJECTS = "janus.projects.v1"


def _customer(row: Record) -> int | None:
    value = row.get("customerId")
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 19:
        return int(value)
    return None


async def own_links(db: AsyncSession, actor: Actor, stored: Record | None, sent: Record) -> Record:
    """`sent` without the customer links this save adds to customers this person may not open.
    The rest is saved: a refused save would hold back everything else that browser has to send."""

    def linked(data: Record) -> list[tuple[Any, int]]:
        rows = _records(_lists(data), "projects")
        return [(row.get("id"), found) for row in rows if (found := _customer(row)) is not None]

    had = linked(stored or {})
    added = {link[1] for link in linked(sent) if link not in had}
    unseen = added - await crm.customers_open_to(db, actor, added)
    if not unseen:
        return sent
    sent = deepcopy(sent)
    for row in _records(_lists(sent), "projects"):
        customer = _customer(row)
        if customer in unseen and (row.get("id"), customer) not in had:
            del row["customerId"]
    return sent


async def project_customer(db: AsyncSession, tenant_id: int, project_key: str) -> int | None:
    """The customer (contact id) this company's project is linked to, if any."""
    data = await db.scalar(
        select(WorkspaceState.data).where(
            WorkspaceState.tenant_id == tenant_id, WorkspaceState.store_key == PROJECTS
        )
    )
    for row in _records(_lists(data or {}), "projects"):
        if row.get("id") == project_key:
            return _customer(row)
    return None
