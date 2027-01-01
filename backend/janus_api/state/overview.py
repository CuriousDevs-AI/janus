"""What other modules may ask about the saved workspaces."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.state.links import project_customer
from janus_api.state.models import WorkspaceState

__all__ = ["assets_with", "project_customer"]


async def assets_with(db: AsyncSession, tenant_id: int, names: set[str]) -> list[dict[str, Any]]:
    """The equipment IT's register has with someone of one of these names."""
    data = await db.scalar(
        select(WorkspaceState.data).where(
            WorkspaceState.tenant_id == tenant_id, WorkspaceState.store_key == "janus.it.v1"
        )
    )
    held = data.get("state", data) if isinstance(data, dict) else {}
    assets = held.get("assets") if isinstance(held, dict) else None
    wanted = {name.strip().casefold() for name in names}
    return [
        item
        for item in (assets if isinstance(assets, list) else [])
        if isinstance(item, dict)
        and item.get("status") == "assigned"
        and str(item.get("assignedTo") or "").strip().casefold() in wanted
    ]
