"""Connecting Google Sheets, Google Forms and Typeform (Business Management → Plugins), and
Typeform's inbound webhook."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.plugins.providers import forms_family as family
from janus_api.plugins.providers import google_sheets as gs
from janus_api.plugins.providers import typeform as tf
from janus_api.plugins.schemas import Label

router = APIRouter(prefix="/v1", tags=["Plugins: Google and Typeform"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]
FormId = Annotated[str, Path(pattern=r"^[A-Za-z0-9]{1,32}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GoogleStart(Strict):
    plugin: Literal["google_sheets", "google_forms"] = "google_sheets"
    label: Label = "Google Sheets"
    crmId: int | None = Field(default=None, ge=1)
    # Sign in again for this connection (its sheet and mapping are kept).
    connectionId: int | None = Field(default=None, ge=1)


class Finish(Strict):
    code: str = Field(min_length=1, max_length=2048, pattern=r"^[\x21-\x7e]+$")
    state: str = Field(min_length=20, max_length=4096, pattern=r"^[A-Za-z0-9_=-]+$")


class Another(Strict):
    plugin: Literal["google_sheets", "google_forms"] | None = None
    label: Label
    crmId: int | None = Field(default=None, ge=1)


class Pick(Strict):
    spreadsheetId: str = Field(pattern=gs.SPREADSHEET_ID.pattern)


class Preview(Pick):
    sheetId: int = Field(ge=0, le=2**31 - 1)
    headerRow: int | None = Field(default=None, ge=1, le=10)


class Column(Strict):
    header: str = Field(max_length=200)
    target: Literal[gs.TARGETS] | None = None  # type: ignore[valid-type]


class Setup(Pick):
    sheetId: int = Field(ge=0, le=2**31 - 1)
    headerRow: int = Field(ge=1, le=10)
    columns: list[Column] = Field(min_length=1, max_length=200)
    # None keeps the current position when only the mapping changes.
    start: Literal["new", "existing"] | None = None


class TypeformStart(Strict):
    label: Label = "Typeform"
    crmId: int | None = Field(default=None, ge=1)
    region: Literal["us", "eu"] = "us"
    connectionId: int | None = Field(default=None, ge=1)


class Answer(Strict):
    ref: str = Field(min_length=1, max_length=120)
    title: str = Field(default="", max_length=400)
    type: str = Field(default="", max_length=40)
    target: Literal[tf.TARGETS] | None = None  # type: ignore[valid-type]


class FormChoice(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9]{1,32}$")
    title: str = Field(default="", max_length=400)
    columns: list[Answer] = Field(max_length=200)


class FormsSave(Strict):
    forms: list[FormChoice] = Field(max_length=50)
    backfill: bool = True


# ── Google ────────────────────────────────────────────────────────────────────────────────────


@router.post("/plugins/google/start")
async def google_start(data: GoogleStart, actor: Manager, db: Db) -> dict[str, str]:
    return await family.google_start(db, actor, data)


@router.post("/plugins/google/finish")
async def google_finish(data: Finish, actor: Manager, db: Db, request: Request) -> dict[str, str]:
    return await family.google_finish(db, actor, data, request_ip(request))


@router.get("/plugins/google/connections/{connection_id}")
async def google_detail(connection_id: Identifier, actor: Manager, db: Db) -> dict[str, Any]:
    return await family.google_detail(db, actor, connection_id)


@router.post("/plugins/google/connections/{connection_id}/picker")
async def google_picker(connection_id: Identifier, actor: Manager, db: Db) -> JSONResponse:
    data = await family.google_picker(db, actor, connection_id)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.post("/plugins/google/connections/{connection_id}/pick")
async def google_pick(
    connection_id: Identifier, data: Pick, actor: Manager, db: Db
) -> dict[str, Any]:
    return await family.google_pick(db, actor, connection_id, data)


@router.post("/plugins/google/connections/{connection_id}/preview")
async def google_preview(
    connection_id: Identifier, data: Preview, actor: Manager, db: Db
) -> dict[str, Any]:
    return await family.google_preview(db, actor, connection_id, data)


@router.put("/plugins/google/connections/{connection_id}/setup")
async def google_setup(
    connection_id: Identifier, data: Setup, actor: Manager, db: Db, request: Request
) -> dict[str, Any]:
    return await family.google_setup(db, actor, connection_id, data, request_ip(request))


@router.post("/plugins/google/connections/{connection_id}/poll")
async def google_poll(connection_id: Identifier, actor: Manager, db: Db) -> dict[str, Any]:
    return await family.google_poll_now(db, actor, connection_id)


@router.post("/plugins/google/connections/{connection_id}/another", status_code=201)
async def google_another(
    connection_id: Identifier, data: Another, actor: Manager, db: Db
) -> dict[str, str]:
    return await family.google_another(db, actor, connection_id, data)


# ── Typeform ──────────────────────────────────────────────────────────────────────────────────


@router.post("/plugins/typeform/start")
async def typeform_start(data: TypeformStart, actor: Manager, db: Db) -> dict[str, str]:
    return await family.typeform_start(db, actor, data)


@router.post("/plugins/typeform/finish")
async def typeform_finish(data: Finish, actor: Manager, db: Db, request: Request) -> dict[str, str]:
    return await family.typeform_finish(db, actor, data, request_ip(request))


@router.get("/plugins/typeform/connections/{connection_id}")
async def typeform_detail(connection_id: Identifier, actor: Manager, db: Db) -> dict[str, Any]:
    return await family.typeform_detail(db, actor, connection_id)


@router.get("/plugins/typeform/connections/{connection_id}/forms")
async def typeform_forms(connection_id: Identifier, actor: Manager, db: Db) -> list[dict[str, Any]]:
    return await family.typeform_forms(db, actor, connection_id)


@router.get("/plugins/typeform/connections/{connection_id}/forms/{form_id}")
async def typeform_fields(
    connection_id: Identifier, form_id: FormId, actor: Manager, db: Db
) -> dict[str, Any]:
    return await family.typeform_fields(db, actor, connection_id, form_id)


@router.put("/plugins/typeform/connections/{connection_id}/forms")
async def typeform_save(
    connection_id: Identifier, data: FormsSave, actor: Manager, db: Db, request: Request
) -> dict[str, Any]:
    return await family.typeform_save(db, actor, connection_id, data, request_ip(request))


@router.post("/ingest/typeform/{public_key}")
async def typeform_webhook(public_key: str, request: Request, db: Db) -> JSONResponse:
    status = await family.typeform_receive(db, public_key, request)
    return JSONResponse({}, status_code=status)
