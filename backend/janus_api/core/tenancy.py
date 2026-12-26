from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement


async def set_context(
    db: AsyncSession, *, tenant_id: int | None = None, user_id: int | None = None
) -> None:
    # Persist pending rows under their original tenant before switching contexts.
    await db.flush()
    # set_config(..., true) is the parameterized equivalent of SET LOCAL.
    await db.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant, true), "
            "set_config('app.user_id', :actor, true)"
        ),
        {"tenant": str(tenant_id or ""), "actor": str(user_id or "")},
    )


@asynccontextmanager
async def released(db: AsyncSession) -> AsyncIterator[None]:
    """`db` without its connection while the block runs, for a long wait in the middle of a
    request: others can use it meanwhile. What was written so far is committed (so only wait where
    that may stand on its own), and the same company and person are set again after."""
    tenant, actor = (
        await db.execute(
            text(
                "SELECT nullif(current_setting('app.tenant_id', true), ''),"
                " nullif(current_setting('app.user_id', true), '')"
            )
        )
    ).one()
    await db.commit()
    yield
    await set_context(
        db, tenant_id=int(tenant) if tenant else None, user_id=int(actor) if actor else None
    )


def current_tenant() -> ColumnElement[int]:
    """The company the request is working for (app.tenant_id), as SQL.

    Row-level security already keeps each company to its own rows; a lookup that also says
    `Model.tenant_id == current_tenant()` stays correct even under a role that bypasses it (a
    misconfigured connection, a superuser in development).
    """
    return func.app_tenant()
