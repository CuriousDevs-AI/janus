"""Field access for CRM records, per role: /v1/field-access.

The admin screen sits in Business → People & Access → Roles, next to the role editor, and needs
the same Roles permission. Everyone signed in reads their own access (/v1/field-access/me), so
their screens can hide or lock fields the server already hides or refuses.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select

from janus_api.audit.service import record
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.calendars.service import role_access_changed
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.crm import field_security as fs
from janus_api.org.models import Role
from janus_api.org.service import holds_all, lock_workspace, membership

router = APIRouter(prefix="/v1/field-access", tags=["Field access"])
RoleManager = Annotated[Actor, Depends(require("roles:manage"))]

AccessValue = Annotated[str, Field(pattern=r"^(edit|read|hidden)$")]


class FieldOut(BaseModel):
    key: str
    label: str
    description: str
    records: list[str]


class RoleAccessOut(BaseModel):
    id: str
    name: str
    builtIn: bool
    # The Owner always edits everything; their row cannot be changed.
    fixed: bool
    fields: dict[str, str]


class FieldAccessOut(BaseModel):
    fields: list[FieldOut]
    roles: list[RoleAccessOut]


class MyFieldAccessOut(BaseModel):
    fields: dict[str, str]


class RoleAccessIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: dict[str, AccessValue]


def _catalogue() -> list[FieldOut]:
    return [
        FieldOut(key=f.key, label=f.label, description=f.description, records=list(f.records))
        for f in fs.FIELDS
    ]


async def _roles(db: Db, tenant_id: int) -> list[Role]:
    return list(
        (
            await db.scalars(
                select(Role)
                .where((Role.tenant_id.is_(None)) | (Role.tenant_id == tenant_id))
                .order_by(Role.tenant_id.is_not(None), Role.id)
            )
        ).all()
    )


async def _role_out(db: Db, tenant_id: int, role: Role) -> RoleAccessOut:
    fixed = role.name == "owner" and role.tenant_id is None
    rules = {} if fixed else await fs.rules_of(db, tenant_id, role.id)
    return RoleAccessOut(
        id=str(role.id),
        name=role.name,
        builtIn=role.tenant_id is None,
        fixed=fixed,
        fields={f.key: rules.get(f.key, "edit") for f in fs.FIELDS},
    )


@router.get("", response_model=FieldAccessOut)
async def field_access(actor: RoleManager, db: Db) -> FieldAccessOut:
    """Every field in the catalogue and, per role, Edit, Read only or Hidden."""
    tenant_id = actor.session.tenant_id
    roles = [await _role_out(db, tenant_id, r) for r in await _roles(db, tenant_id)]
    return FieldAccessOut(fields=_catalogue(), roles=roles)


@router.get("/me", response_model=MyFieldAccessOut)
async def my_field_access(actor: CurrentActor, db: Db) -> MyFieldAccessOut:
    """The signed-in person's own access, for their screens."""
    return MyFieldAccessOut(fields=(await fs.policy_for(db, actor)).as_map())


@router.put("/{role_id}", response_model=RoleAccessOut)
async def set_field_access(
    role_id: Identifier, data: RoleAccessIn, actor: RoleManager, db: Db, request: Request
) -> RoleAccessOut:
    """Sets one role's access to every field sent; fields left out stay as they are."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "roles:manage")
    role = await db.scalar(
        select(Role).where(
            Role.id == role_id, (Role.tenant_id.is_(None)) | (Role.tenant_id == tenant_id)
        )
    )
    if role is None:
        raise ApiError("not_found", "Role not found.", 404)
    if role.name == "owner" and role.tenant_id is None:
        raise ApiError("owner_fixed", "The Owner always sees and edits every field.", 422)
    unknown = set(data.fields) - fs.FIELD_KEYS
    if unknown:
        raise ApiError("invalid_field", f"Unknown fields: {', '.join(sorted(unknown))}.", 422)
    # Nobody sets the access of a role that does more than they can (as with editing a role).
    caller, caller_role = await membership(db, actor.user.id, tenant_id)
    if not holds_all(caller, caller_role, role.permissions):
        raise ApiError(
            "forbidden",
            "This role can do more than yours, so only an Owner changes its field access.",
            403,
        )
    before = await fs.rules_of(db, tenant_id, role.id)
    changed: dict[str, str] = {}
    for key, access in data.fields.items():
        if before.get(key, "edit") == access:
            continue
        changed[key] = access
        await db.execute(
            delete(fs.FieldRule).where(
                fs.FieldRule.tenant_id == tenant_id,
                fs.FieldRule.role_id == role.id,
                fs.FieldRule.field == key,
            )
        )
        if access != "edit":
            db.add(
                fs.FieldRule(
                    tenant_id=tenant_id,
                    role_id=role.id,
                    field=key,
                    access=access,
                    updated_by=actor.user.id,
                )
            )
    await db.flush()
    if changed:
        await role_access_changed(db, tenant_id, role.id)
        record(
            db,
            "role.field_access_changed",
            tenant_id=tenant_id,
            user_id=actor.user.id,
            ip=request_ip(request),
            details={
                "role_id": role.id,
                "name": role.name,
                "fields": ", ".join(f"{fs.LABELS[k]}: {v}" for k, v in sorted(changed.items())),
            },
        )
    return await _role_out(db, tenant_id, role)
