"""My notes: one person's own notes, tasks and reminders, the same in every company and browser.

Only that person reads or changes them (row-level security on personal_notes, migration 0170).
They are private jottings, not the company's work: nothing here is audited or shared.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, String, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base
from janus_api.core.deps import CurrentActor, Db
from janus_api.core.errors import ApiError
from janus_api.core.security import now

router = APIRouter(prefix="/v1", tags=["My notes"])
MAX_NOTES = 2000
Kind = Literal["note", "task", "reminder"]
Color = Literal["default", "blue", "green", "amber", "rose", "purple"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class PersonalNote(Base):
    __tablename__ = "personal_notes"
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(10), default="note")
    title: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(String(5000), default="")
    due_date: Mapped[date | None] = mapped_column(Date)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned: Mapped[bool] = mapped_column(default=False)
    color: Mapped[str] = mapped_column(String(10), default="default")
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class NoteIn(BaseModel):
    kind: Kind = "note"
    title: Title
    body: str = Field(default="", max_length=5000)
    dueDate: date | None = None
    completed: bool = False
    pinned: bool = False
    color: Color = "default"
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    # Only when moving notes kept in a browser before: when each was written and finished.
    createdAt: datetime | None = None
    completedAt: datetime | None = None


class NotePatch(BaseModel):
    title: Title | None = None
    body: str | None = Field(default=None, max_length=5000)
    dueDate: date | None = None
    completed: bool | None = None
    pinned: bool | None = None
    color: Color | None = None
    tags: list[Tag] | None = Field(default=None, max_length=20)


class NoteOut(BaseModel):
    id: str
    kind: Kind
    title: str
    body: str
    dueDate: str
    completed: bool
    completedAt: str | None
    pinned: bool
    color: Color
    tags: list[str]
    createdAt: str
    updatedAt: str


def _out(note: PersonalNote) -> NoteOut:
    return NoteOut(
        id=str(note.id),
        kind=note.kind,  # type: ignore[arg-type]
        title=note.title,
        body=note.body,
        dueDate=note.due_date.isoformat() if note.due_date else "",
        completed=note.completed_at is not None,
        completedAt=note.completed_at.isoformat() if note.completed_at else None,
        pinned=note.pinned,
        color=note.color,  # type: ignore[arg-type]
        tags=list(note.tags or []),
        createdAt=note.created_at.isoformat(),
        updatedAt=note.updated_at.isoformat(),
    )


async def _room(db: Db, user_id: int, adding: int) -> None:
    count = int(
        await db.scalar(
            select(func.count(PersonalNote.id)).where(PersonalNote.user_id == user_id)
        )
        or 0
    )
    if count + adding > MAX_NOTES:
        raise ApiError(
            "too_many_notes", f"You can keep up to {MAX_NOTES} notes. Delete some first.", 409
        )


def _new(user_id: int, data: NoteIn) -> PersonalNote:
    if data.kind == "task" and data.dueDate is None:
        raise ApiError("validation_error", "Pick a due date for the task.", 422)
    stamp = now()
    return PersonalNote(
        user_id=user_id,
        kind=data.kind,
        title=data.title,
        body=data.body,
        due_date=data.dueDate,
        completed_at=(data.completedAt or stamp) if data.completed else None,
        pinned=data.pinned,
        color=data.color,
        tags=sorted(set(data.tags)),
        created_at=data.createdAt or stamp,
        updated_at=stamp,
    )


@router.get("/me/notes", response_model=list[NoteOut])
async def list_notes(actor: CurrentActor, db: Db) -> list[NoteOut]:
    rows = await db.scalars(
        select(PersonalNote)
        .where(PersonalNote.user_id == actor.user.id)
        .order_by(PersonalNote.id)
        .limit(MAX_NOTES)
    )
    return [_out(row) for row in rows.all()]


@router.post("/me/notes", response_model=NoteOut, status_code=201)
async def add_note(data: NoteIn, actor: CurrentActor, db: Db) -> NoteOut:
    await _room(db, actor.user.id, 1)
    note = _new(actor.user.id, data)
    db.add(note)
    await db.flush()
    return _out(note)


@router.post("/me/notes/import", response_model=list[NoteOut], status_code=201)
async def import_notes(
    data: Annotated[list[NoteIn], Field(max_length=500)], actor: CurrentActor, db: Db
) -> list[NoteOut]:
    """Moves the notes a browser kept before they lived here, in one go."""
    await _room(db, actor.user.id, len(data))
    notes = [_new(actor.user.id, item) for item in data]
    db.add_all(notes)
    await db.flush()
    return [_out(note) for note in notes]


async def _note(db: Db, user_id: int, note_id: int) -> PersonalNote:
    note = await db.scalar(
        select(PersonalNote)
        .where(PersonalNote.id == note_id, PersonalNote.user_id == user_id)
        .with_for_update()
    )
    if note is None:
        raise ApiError("not_found", "Note not found.", 404)
    return note


@router.patch("/me/notes/{note_id}", response_model=NoteOut)
async def change_note(note_id: int, data: NotePatch, actor: CurrentActor, db: Db) -> NoteOut:
    note = await _note(db, actor.user.id, note_id)
    fields = data.model_fields_set
    if "title" in fields and data.title is not None:
        note.title = data.title
    if "body" in fields and data.body is not None:
        note.body = data.body
    if "dueDate" in fields:
        if note.kind == "task" and data.dueDate is None:
            raise ApiError("validation_error", "A task keeps a due date.", 422)
        note.due_date = data.dueDate
    if "completed" in fields and data.completed is not None:
        note.completed_at = (note.completed_at or now()) if data.completed else None
    if "pinned" in fields and data.pinned is not None:
        note.pinned = data.pinned
    if "color" in fields and data.color is not None:
        note.color = data.color
    if "tags" in fields and data.tags is not None:
        note.tags = sorted(set(data.tags))
    note.updated_at = now()
    await db.flush()
    return _out(note)


@router.delete("/me/notes/{note_id}", status_code=204)
async def delete_note(note_id: int, actor: CurrentActor, db: Db) -> Response:
    note = await _note(db, actor.user.id, note_id)
    await db.delete(note)
    return Response(status_code=204)
