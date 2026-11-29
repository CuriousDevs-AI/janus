"""Who may open each department workspace, and refusing a workspace the Owner switched off.

One access model for the whole business: a person's role permissions plus the extra workspace
access given to them (org.service.permissions_of) decide which workspaces they open. The web app
reads the same table (lib/access.ts), so a menu never offers what the server would refuse.

A workspace the Owner deactivates keeps every record, but while it is off the server refuses its
routes for everyone and its workflows do not run (migration 0170 makes the workflow runner skip
them). Activating it again brings all of it back.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.business.models import BusinessWorkspace
from janus_api.core.deps import Credentials, Db, current_actor
from janus_api.core.errors import ApiError

NAMES = {
    "crm_sales": "CRM & Sales",
    "hr_people": "HR & People",
    "finance_accounting": "Finance & Accounting",
    "projects_delivery": "Projects & Delivery",
    "customer_support": "Customer Support & Success",
    "operations_inventory": "Operations & Inventory",
    "it_infrastructure": "IT & Infrastructure",
}
# The permission that opens each workspace (lib/access.ts WORKSPACE_PERMISSION).
OPENS: dict[str, str] = {
    "crm_sales": "leads:read_own",
    "hr_people": "hr:self",
    "finance_accounting": "billing:manage",
    "projects_delivery": "projects:manage",
    "customer_support": "leads:read_team",
    "operations_inventory": "stock:adjust",
    "it_infrastructure": "it:manage",
}
# The permission of the people who run it day to day: they approve its requests and follow its work
# up. Shown on the Workspaces page as its managers.
LEADS: dict[str, str] = {
    "crm_sales": "leads:assign",
    "hr_people": "hr:approve",
    "finance_accounting": "billing:manage",
    "projects_delivery": "projects:manage",
    "customer_support": "leads:assign",
    "operations_inventory": "stock:adjust",
    "it_infrastructure": "it:manage",
}


def may_open(workspace_type: str, permissions: set[str] | list[str]) -> bool:
    held = set(permissions)
    # People managers see HR & People for the company's people, without their own HR record.
    if workspace_type == "hr_people" and "members:manage" in held:
        return True
    needed = OPENS.get(workspace_type)
    return needed is not None and needed in held


def leads(workspace_type: str, permissions: set[str] | list[str]) -> bool:
    needed = LEADS.get(workspace_type)
    return needed is not None and needed in set(permissions)


async def switched_off(db: AsyncSession, tenant_id: int, workspace_type: str) -> bool:
    """True only when the workspace was created and then deactivated. A workspace never created is
    not refused here: its own permissions decide, as before."""
    status = await db.scalar(
        select(BusinessWorkspace.status).where(
            BusinessWorkspace.tenant_id == tenant_id,
            BusinessWorkspace.workspace_type == workspace_type,
        )
    )
    return status is not None and status != "active"


def refuse_off(workspace_type: str) -> None:
    raise ApiError(
        "workspace_inactive",
        f"{NAMES.get(workspace_type, 'This workspace')} is switched off for this business. Its "
        "records are kept; the Owner can switch it on again in Business Management → Workspaces.",
        403,
    )


async def ensure_on(db: AsyncSession, tenant_id: int, workspace_type: str) -> None:
    if await switched_off(db, tenant_id, workspace_type):
        refuse_off(workspace_type)


def workspace_on(workspace_type: str) -> Callable[..., Coroutine[Any, Any, None]]:
    """A router dependency: refuses every signed-in call to this workspace's routes while the
    Owner has it switched off. Calls without a sign-in (a customer's quote link, an unsubscribe
    page) are left to the route, which decides on its own."""
    if workspace_type not in NAMES:
        raise ValueError(f"Unknown workspace: {workspace_type}")

    async def check(request: Request, db: Db, credentials: Credentials) -> None:
        if credentials is None:
            return
        actor = await current_actor(db, credentials, request)
        await ensure_on(db, actor.session.tenant_id, workspace_type)

    return check


def on(workspace_type: str) -> Any:
    return Depends(workspace_on(workspace_type))
