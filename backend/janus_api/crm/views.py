"""Saved views: a person's own named filters for a CRM list (GET/POST /v1/crm/views).

Only the filter part of a list's link is kept (`stage=new&owner=me`), never a whole URL, so a
view can only ever reopen the same list with filters. Rows are private to their person (RLS).
"""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import BigInteger, DateTime, ForeignKey, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.db import Base
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError

ListName = Literal["leads", "deals", "customers", "activities", "quotes"]
MAX_VIEWS = 30
# Parameters a view never keeps: where the page is, not what it shows.
NOT_KEPT = {"workspace", "after", "after_id", "new", "open"}


class SavedView(Base):
    __tablename__ = "crm_saved_views"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    list: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(60))
    query: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ViewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    list: ListName
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    query: str = Field(max_length=1000)


class ViewOut(BaseModel):
    id: str
    list: ListName
    name: str
    query: str


def clean_query(text: str) -> str:
    """Only plain name=value filter pairs, re-encoded; anything else is dropped."""
    pairs = [
        (k, v)
        for k, v in parse_qsl(text.lstrip("?"), keep_blank_values=False)
        if k not in NOT_KEPT and k.replace("_", "").isalnum() and len(k) <= 30 and len(v) <= 200
    ]
    return urlencode(pairs)


def _out(view: SavedView) -> ViewOut:
    return ViewOut(id=str(view.id), list=view.list, name=view.name, query=view.query)  # type: ignore[arg-type]


router = APIRouter(prefix="/v1/crm/views", tags=["CRM"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


@router.get("", response_model=list[ViewOut])
async def list_views(actor: Reader, db: Db, list: ListName) -> list[ViewOut]:
    rows = await db.scalars(
        select(SavedView)
        .where(
            SavedView.tenant_id == actor.session.tenant_id,
            SavedView.user_id == actor.user.id,
            SavedView.list == list,
        )
        .order_by(SavedView.name)
    )
    return [_out(v) for v in rows]


@router.post("", response_model=ViewOut, status_code=201)
async def save_view(data: ViewIn, actor: Reader, db: Db) -> ViewOut:
    """Save the list's current filters under a name; the same name again replaces them."""
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    query = clean_query(data.query)
    existing = await db.scalar(
        select(SavedView).where(
            SavedView.tenant_id == tenant_id,
            SavedView.user_id == user_id,
            SavedView.list == data.list,
            SavedView.name == data.name,
        )
    )
    if existing is not None:
        existing.query = query
        await db.flush()
        return _out(existing)
    count = await db.scalar(
        select(func.count()).where(
            SavedView.tenant_id == tenant_id,
            SavedView.user_id == user_id,
            SavedView.list == data.list,
        )
    )
    if (count or 0) >= MAX_VIEWS:
        raise ApiError(
            "too_many_views",
            f"You can keep up to {MAX_VIEWS} views per list. Remove one first.",
            422,
        )
    view = SavedView(
        tenant_id=tenant_id, user_id=user_id, list=data.list, name=data.name, query=query
    )
    db.add(view)
    await db.flush()
    return _out(view)


@router.delete("/{view_id}", status_code=204)
async def delete_view(view_id: Identifier, actor: Reader, db: Db) -> None:
    view = await db.scalar(
        select(SavedView).where(
            SavedView.tenant_id == actor.session.tenant_id,
            SavedView.user_id == actor.user.id,
            SavedView.id == view_id,
        )
    )
    if view is None:
        raise ApiError("not_found", "View not found.", 404)
    await db.delete(view)
