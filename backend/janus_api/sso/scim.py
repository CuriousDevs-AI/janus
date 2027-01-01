"""SCIM 2.0 provisioning (RFC 7643 / 7644) for a company's identity provider: Okta, Microsoft Entra,
Google, OneLogin, JumpCloud and others create, update and switch off Janus members from the
company directory.

- Authentication: a bearer token made in Business → Sign-in & security; only its sha256 is
  stored, and the token names its company, so a token from one company never sees another.
- Users are this company's members. `id` is the Janus account id, `userName` the email. New people
  join with the role chosen for single sign-on (Agent unless changed); never as Owner.
  `active: false`, PATCH active=false or DELETE switch the membership off (the account and its
  history stay) and sign the person out of every device in this company at once.
- Groups are this company's teams; members are users by id.
- Supported filters: `userName eq "…"`, `externalId eq "…"`, `emails.value eq "…"` (Users) and
  `displayName eq "…"`, `externalId eq "…"` (Groups). No sorting, bulk or ETags.
"""

import re
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.deps import Credentials, Db
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now
from janus_api.core.tenancy import set_context
from janus_api.org.models import Membership, Role, Team, TeamMember, Tenant
from janus_api.sso.models import ScimLink, ScimToken
from janus_api.sso.service import (
    email_domain,
    end_sessions,
    scim_base_url,
    settings_row,
    verified_domains,
)

router = APIRouter(prefix="/scim/v2", tags=["SCIM provisioning"])

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
MEDIA = "application/scim+json"
FILTER = re.compile(r'^\s*([A-Za-z][\w.]*)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)
MEMBER_PATH = re.compile(r'^members\[\s*value\s+eq\s+"([^"]+)"\s*\]$', re.IGNORECASE)


class ScimError(ApiError):
    """Answered in SCIM's own error format (core/errors.py looks for /scim/ paths)."""

    def __init__(self, status: int, detail: str, scim_type: str | None = None):
        super().__init__(scim_type or "scim_error", detail, status)
        self.scim_type = scim_type


def scim_json(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, media_type=MEDIA)


# --- Authentication ----------------------------------------------------------------------------


async def scim_tenant(db: Db, credentials: Credentials, request: Request) -> int:
    if credentials is None or not credentials.credentials:
        raise ScimError(401, "A bearer token is required.")
    token_hash = digest(credentials.credentials)
    tenant_id = await db.scalar(text("SELECT scim_token_tenant(:hash)"), {"hash": token_hash})
    if tenant_id is None:
        raise ScimError(401, "This token is not valid or was revoked.")
    await set_context(db, tenant_id=int(tenant_id))
    token = await db.scalar(select(ScimToken).where(ScimToken.token_hash == token_hash))
    # Who made the token decides what it may change (an Owner, or not: see _by_owner).
    request.state.scim_token_maker = token.created_by if token is not None else None
    if token is not None and (
        token.last_used_at is None or (now() - token.last_used_at).total_seconds() > 300
    ):
        token.last_used_at = now()
    return int(tenant_id)


Company = Annotated[int, Depends(scim_tenant)]


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError as error:
        raise ScimError(400, "The request body is not JSON.", "invalidSyntax") from error
    if not isinstance(body, dict):
        raise ScimError(400, "The request body must be a JSON object.", "invalidSyntax")
    return body


def _parse_filter(value: str | None, allowed: dict[str, str]) -> tuple[str, str] | None:
    if not value:
        return None
    match = FILTER.match(value)
    if not match or match.group(1).lower() not in allowed:
        raise ScimError(
            400,
            "Only these filters are supported: "
            + ", ".join(f'{name} eq "…"' for name in allowed.values()),
            "invalidFilter",
        )
    return allowed[match.group(1).lower()], match.group(2).replace('\\"', '"')


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ScimError(400, "active must be true or false.", "invalidValue")


async def _link(db: AsyncSession, tenant_id: int, kind: str, local_id: int) -> ScimLink | None:
    link: ScimLink | None = await db.scalar(
        select(ScimLink).where(
            ScimLink.tenant_id == tenant_id, ScimLink.kind == kind, ScimLink.local_id == local_id
        )
    )
    return link


async def _set_external(
    db: AsyncSession, tenant_id: int, kind: str, local_id: int, external_id: Any, via: str
) -> None:
    if external_id is None:
        return
    link = await _link(db, tenant_id, kind, local_id)
    if link is None:
        db.add(
            ScimLink(
                tenant_id=tenant_id,
                kind=kind,
                local_id=local_id,
                external_id=str(external_id)[:300],
                created_via=via,
            )
        )
    else:
        link.external_id = str(external_id)[:300]


# --- Users -------------------------------------------------------------------------------------


def _user_resource(user: User, member: Membership, link: ScimLink | None) -> dict[str, Any]:
    given, _, family = user.name.partition(" ")
    resource: dict[str, Any] = {
        "schemas": [USER_SCHEMA],
        "id": str(user.id),
        "userName": user.email,
        "displayName": user.name,
        "name": {"formatted": user.name, "givenName": given, "familyName": family},
        "emails": [{"value": user.email, "type": "work", "primary": True}],
        "active": member.status == "active",
        "meta": {
            "resourceType": "User",
            "created": user.created_at.isoformat() if user.created_at else None,
            "location": f"{scim_base_url()}/Users/{user.id}",
        },
    }
    if link is not None and link.external_id:
        resource["externalId"] = link.external_id
    return resource


async def _member(db: AsyncSession, tenant_id: int, user_id: str) -> tuple[User, Membership]:
    if not user_id.isdigit() or len(user_id) > 18:
        raise ScimError(404, "User not found.")
    row = (
        await db.execute(
            select(User, Membership)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.tenant_id == tenant_id, User.id == int(user_id))
        )
    ).first()
    if row is None:
        raise ScimError(404, "User not found.")
    return row[0], row[1]


def _name_from(body: dict[str, Any], fallback: str) -> str:
    name = body.get("name") if isinstance(body.get("name"), dict) else {}
    assert isinstance(name, dict)
    formatted = str(name.get("formatted") or "").strip()
    joined = " ".join(
        part
        for part in (str(name.get("givenName") or ""), str(name.get("familyName") or ""))
        if part.strip()
    ).strip()
    display = str(body.get("displayName") or "").strip()
    return (formatted or joined or display or fallback)[:120]


def _email_from(body: dict[str, Any]) -> str:
    address = str(body.get("userName") or "").strip()
    if "@" not in address and isinstance(body.get("emails"), list):
        emails = [item for item in body["emails"] if isinstance(item, dict) and item.get("value")]
        primary = next(
            (item for item in emails if item.get("primary")), emails[0] if emails else None
        )
        address = str(primary["value"]).strip() if primary else ""
    if "@" not in address or len(address) > 320 or " " in address:
        raise ScimError(400, "userName must be the person's work email address.", "invalidValue")
    return address.casefold()


async def _by_owner(db: AsyncSession, tenant_id: int, request: Request) -> bool:
    """Whether the token in use was made by someone who is an Owner of this company now."""
    maker = getattr(request.state, "scim_token_maker", None)
    if maker is None:
        return False
    role = await db.scalar(
        select(Role.name)
        .join(Membership, Membership.role_id == Role.id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == maker,
            Membership.status == "active",
        )
    )
    return role == "owner"


async def _set_active(
    db: AsyncSession,
    tenant_id: int,
    user: User,
    member: Membership,
    active: bool,
    request: Request,
) -> None:
    from janus_api.auth.service import account_is_active
    from janus_api.org.service import ensure_other_owner, tell_left_behind

    if active == (member.status == "active"):
        return
    role = await db.get(Role, member.role_id)
    if role is not None and role.name == "owner" and not await _by_owner(db, tenant_id, request):
        # As in People & Access: only an Owner changes another Owner.
        raise ScimError(403, "Only a token made by an Owner can switch an Owner on or off.")
    if active:
        if not await account_is_active(db, user.id):
            raise ScimError(409, "This Janus account was deleted and cannot be switched on.")
        member.status, member.suspended_at, member.suspended_by = "active", None, None
        record(
            db,
            "membership.updated",
            tenant_id=tenant_id,
            details={"membership_id": member.id, "status": "active", "via": "scim"},
        )
        return
    if role is not None and role.name == "owner":
        try:
            await ensure_other_owner(db, tenant_id, member.id)
        except ApiError as error:
            raise ScimError(400, error.message, "mutability") from error
    member.status, member.suspended_at, member.suspended_by = "disabled", now(), None
    await tell_left_behind(db, member, None)
    record(
        db,
        "membership.updated",
        tenant_id=tenant_id,
        details={"membership_id": member.id, "status": "disabled", "via": "scim"},
    )
    ended = await end_sessions(db, tenant_id, user.id)
    record(
        db,
        "auth.member_signed_out",
        tenant_id=tenant_id,
        details={"member_user_id": user.id, "sessions": ended, "via": "scim"},
    )


async def _rename(db: AsyncSession, tenant_id: int, user: User, name: str) -> None:
    """Only an account this company's IdP created is renamed from it: a person's own account,
    shared with other companies, keeps the name they chose."""
    link = await _link(db, tenant_id, "user", user.id)
    if link is not None and link.created_via in ("scim", "jit") and name and name != user.name:
        user.name = name


@router.get("/Users")
async def list_users(
    tenant_id: Company,
    db: Db,
    filter: str | None = None,  # noqa: A002 - SCIM's own parameter name
    startIndex: Annotated[int, Query(ge=1)] = 1,  # noqa: N803
    count: Annotated[int, Query(ge=0, le=200)] = 100,
) -> JSONResponse:
    parsed = _parse_filter(
        filter,
        {"username": "userName", "externalid": "externalId", "emails.value": "emails.value"},
    )
    query = (
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == tenant_id)
    )
    if parsed:
        field, value = parsed
        if field in ("userName", "emails.value"):
            query = query.where(User.email == value.casefold())
        else:
            query = query.where(
                User.id.in_(
                    select(ScimLink.local_id).where(
                        ScimLink.tenant_id == tenant_id,
                        ScimLink.kind == "user",
                        ScimLink.external_id == value,
                    )
                )
            )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(query.order_by(User.id).offset(startIndex - 1).limit(count))).all()
    links = {
        link.local_id: link
        for link in (
            await db.scalars(
                select(ScimLink).where(
                    ScimLink.tenant_id == tenant_id,
                    ScimLink.kind == "user",
                    ScimLink.local_id.in_([user.id for user, _ in rows]),
                )
            )
        ).all()
    }
    return scim_json(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": int(total or 0),
            "startIndex": startIndex,
            "itemsPerPage": len(rows),
            "Resources": [
                _user_resource(user, member, links.get(user.id)) for user, member in rows
            ],
        }
    )


@router.get("/Users/{user_id}")
async def get_user(user_id: str, tenant_id: Company, db: Db) -> JSONResponse:
    user, member = await _member(db, tenant_id, user_id)
    return scim_json(_user_resource(user, member, await _link(db, tenant_id, "user", user.id)))


@router.post("/Users")
async def create_user(request: Request, tenant_id: Company, db: Db) -> JSONResponse:
    from janus_api.auth.service import create_user as new_account
    from janus_api.billing import service as billing
    from janus_api.org.service import system_role

    body = await _body(request)
    address = _email_from(body)
    active = _truthy(body.get("active", True))
    # The company's identity provider speaks only for addresses on the company's own domains.
    if email_domain(address) not in await verified_domains(db, tenant_id):
        raise ScimError(
            400,
            f"{address} is not on one of your company's verified domains. Verify the domain"
            " under Sign-in & security, or invite the person instead.",
            "invalidValue",
        )
    await db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update(key_share=True))
    user = await db.scalar(select(User).where(User.email == address))
    if user is not None and user.deleted_at is not None:
        raise ScimError(409, "This email belonged to a deleted Janus account.", "uniqueness")
    if user is not None and await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.user_id == user.id
        )
    ):
        raise ScimError(409, "This person is already a member of this company.", "uniqueness")
    if user is not None:
        # Someone who already has a Janus account (often with another company) joins only by
        # accepting an invitation, never by the IdP alone.
        raise ScimError(
            409,
            "This person already has a Janus account. Invite them from People & Access; they"
            " join when they accept.",
            "uniqueness",
        )
    if active:
        await billing.check_room(db, tenant_id)
    user = await new_account(
        db,
        _name_from(body, address.split("@", 1)[0]),
        address,
        secrets.token_urlsafe(32),
        verified=True,
    )
    await set_context(db, tenant_id=tenant_id)
    settings = await settings_row(db, tenant_id)
    role_id = settings.jit_role_id or (await system_role(db, "agent")).id
    member = Membership(
        tenant_id=tenant_id,
        user_id=user.id,
        role_id=role_id,
        status="active" if active else "disabled",
        suspended_at=None if active else now(),
    )
    db.add(member)
    db.add(
        ScimLink(
            tenant_id=tenant_id,
            kind="user",
            local_id=user.id,
            external_id=str(body.get("externalId") or "")[:300],
            created_via="scim",
        )
    )
    await db.flush()
    await db.refresh(user)
    record(
        db,
        "membership.sso_created",
        tenant_id=tenant_id,
        details={"member_user_id": user.id, "via": "scim", "active": active},
    )
    return scim_json(_user_resource(user, member, await _link(db, tenant_id, "user", user.id)), 201)


@router.put("/Users/{user_id}")
async def replace_user(user_id: str, request: Request, tenant_id: Company, db: Db) -> JSONResponse:
    body = await _body(request)
    user, member = await _member(db, tenant_id, user_id)
    if "userName" in body and _email_from(body) != user.email:
        raise ScimError(
            400,
            "Janus does not change a member's email from SCIM; they change it in Janus.",
            "mutability",
        )
    await _rename(db, tenant_id, user, _name_from(body, user.name))
    await _set_external(db, tenant_id, "user", user.id, body.get("externalId"), "linked")
    await _set_active(db, tenant_id, user, member, _truthy(body.get("active", True)), request)
    await db.flush()
    return scim_json(_user_resource(user, member, await _link(db, tenant_id, "user", user.id)))


@router.patch("/Users/{user_id}")
async def patch_user(user_id: str, request: Request, tenant_id: Company, db: Db) -> JSONResponse:
    body = await _body(request)
    user, member = await _member(db, tenant_id, user_id)
    operations = body.get("Operations")
    if not isinstance(operations, list):
        raise ScimError(400, "Operations must be a list.", "invalidSyntax")
    for operation in operations:
        if not isinstance(operation, dict):
            raise ScimError(400, "Each operation must be an object.", "invalidSyntax")
        op = str(operation.get("op") or "").lower()
        if op not in ("add", "replace", "remove"):
            raise ScimError(400, f"Unsupported op {op!r}.", "invalidSyntax")
        path = str(operation.get("path") or "")
        value = operation.get("value")
        changes: dict[str, Any] = (
            dict(value) if not path and isinstance(value, dict) else {path: value}
        )
        for key, item in changes.items():
            field = key.lower()
            if op == "remove" and field != "externalid":
                continue
            if field == "active":
                await _set_active(db, tenant_id, user, member, _truthy(item), request)
            elif field in ("displayname", "name.formatted"):
                await _rename(db, tenant_id, user, str(item or "").strip()[:120])
            elif field in ("name.givenname", "name.familyname", "name"):
                given, _, family = user.name.partition(" ")
                if field == "name" and isinstance(item, dict):
                    await _rename(db, tenant_id, user, _name_from({"name": item}, user.name))
                elif field == "name.givenname":
                    await _rename(db, tenant_id, user, f"{item} {family}".strip()[:120])
                elif field == "name.familyname":
                    await _rename(db, tenant_id, user, f"{given} {item}".strip()[:120])
            elif field == "externalid":
                await _set_external(
                    db, tenant_id, "user", user.id, "" if op == "remove" else item, "linked"
                )
            elif field == "username" and str(item or "").casefold() != user.email:
                raise ScimError(
                    400,
                    "Janus does not change a member's email from SCIM; they change it in Janus.",
                    "mutability",
                )
            # Other attributes (title, phone numbers, enterprise extension) are not kept.
    await db.flush()
    return scim_json(_user_resource(user, member, await _link(db, tenant_id, "user", user.id)))


@router.delete("/Users/{user_id}", status_code=204)
async def delete_user(user_id: str, request: Request, tenant_id: Company, db: Db) -> Response:
    """Switches the membership off; the account and everything it did stay."""
    user, member = await _member(db, tenant_id, user_id)
    await _set_active(db, tenant_id, user, member, False, request)
    return Response(status_code=204)


# --- Groups (teams) ----------------------------------------------------------------------------


async def _team(db: AsyncSession, tenant_id: int, group_id: str) -> Team:
    if not group_id.isdigit() or len(group_id) > 18:
        raise ScimError(404, "Group not found.")
    team = await db.scalar(
        select(Team).where(Team.id == int(group_id), Team.tenant_id == tenant_id)
    )
    if team is None:
        raise ScimError(404, "Group not found.")
    return team


async def _group_resource(db: AsyncSession, tenant_id: int, team: Team) -> dict[str, Any]:
    members = (
        await db.execute(
            select(User.id, User.name)
            .join(Membership, Membership.user_id == User.id)
            .join(TeamMember, TeamMember.membership_id == Membership.id)
            .where(TeamMember.team_id == team.id, TeamMember.tenant_id == tenant_id)
            .order_by(User.id)
        )
    ).all()
    link = await _link(db, tenant_id, "group", team.id)
    resource: dict[str, Any] = {
        "schemas": [GROUP_SCHEMA],
        "id": str(team.id),
        "displayName": team.name,
        "members": [{"value": str(uid), "display": name} for uid, name in members],
        "meta": {"resourceType": "Group", "location": f"{scim_base_url()}/Groups/{team.id}"},
    }
    if link is not None and link.external_id:
        resource["externalId"] = link.external_id
    return resource


async def _membership_ids(db: AsyncSession, tenant_id: int, values: Any) -> list[int]:
    if not isinstance(values, list):
        values = [values] if values else []
    ids: list[int] = []
    for item in values:
        raw = str(item.get("value") if isinstance(item, dict) else item)
        if not raw.isdigit() or len(raw) > 18:
            raise ScimError(400, f"Unknown member {raw!r}.", "invalidValue")
        member_id = await db.scalar(
            select(Membership.id).where(
                Membership.tenant_id == tenant_id, Membership.user_id == int(raw)
            )
        )
        if member_id is None:
            raise ScimError(400, f"User {raw} is not a member of this company.", "invalidValue")
        ids.append(int(member_id))
    return ids


async def _add_members(db: AsyncSession, tenant_id: int, team: Team, ids: list[int]) -> None:
    present = set(
        (
            await db.scalars(select(TeamMember.membership_id).where(TeamMember.team_id == team.id))
        ).all()
    )
    for member_id in ids:
        if member_id not in present:
            db.add(TeamMember(tenant_id=tenant_id, team_id=team.id, membership_id=member_id))
            present.add(member_id)


async def _remove_members(db: AsyncSession, team: Team, ids: list[int] | None) -> None:
    rows = (await db.scalars(select(TeamMember).where(TeamMember.team_id == team.id))).all()
    for row in rows:
        if ids is None or row.membership_id in ids:
            await db.delete(row)


async def _check_name(db: AsyncSession, tenant_id: int, name: str, exclude: int = 0) -> str:
    clean = name.strip()[:120]
    if not clean:
        raise ScimError(400, "displayName is required.", "invalidValue")
    if await db.scalar(
        select(Team.id).where(
            Team.tenant_id == tenant_id,
            func.lower(Team.name) == clean.lower(),
            Team.id != exclude,
        )
    ):
        raise ScimError(409, f"A team called {clean} already exists.", "uniqueness")
    return clean


@router.get("/Groups")
async def list_groups(
    tenant_id: Company,
    db: Db,
    filter: str | None = None,  # noqa: A002
    startIndex: Annotated[int, Query(ge=1)] = 1,  # noqa: N803
    count: Annotated[int, Query(ge=0, le=200)] = 100,
) -> JSONResponse:
    parsed = _parse_filter(filter, {"displayname": "displayName", "externalid": "externalId"})
    query = select(Team).where(Team.tenant_id == tenant_id)
    if parsed:
        field, value = parsed
        if field == "displayName":
            query = query.where(func.lower(Team.name) == value.lower())
        else:
            query = query.where(
                Team.id.in_(
                    select(ScimLink.local_id).where(
                        ScimLink.tenant_id == tenant_id,
                        ScimLink.kind == "group",
                        ScimLink.external_id == value,
                    )
                )
            )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    teams = (await db.scalars(query.order_by(Team.id).offset(startIndex - 1).limit(count))).all()
    return scim_json(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": int(total or 0),
            "startIndex": startIndex,
            "itemsPerPage": len(teams),
            "Resources": [await _group_resource(db, tenant_id, team) for team in teams],
        }
    )


@router.get("/Groups/{group_id}")
async def get_group(group_id: str, tenant_id: Company, db: Db) -> JSONResponse:
    return scim_json(await _group_resource(db, tenant_id, await _team(db, tenant_id, group_id)))


@router.post("/Groups")
async def create_group(request: Request, tenant_id: Company, db: Db) -> JSONResponse:
    body = await _body(request)
    name = await _check_name(db, tenant_id, str(body.get("displayName") or ""))
    ids = await _membership_ids(db, tenant_id, body.get("members"))
    team = Team(tenant_id=tenant_id, name=name, description="")
    db.add(team)
    await db.flush()
    await _add_members(db, tenant_id, team, ids)
    await _set_external(db, tenant_id, "group", team.id, body.get("externalId"), "scim")
    record(db, "team.created", tenant_id=tenant_id, details={"team_id": team.id, "via": "scim"})
    await db.flush()
    return scim_json(await _group_resource(db, tenant_id, team), 201)


@router.put("/Groups/{group_id}")
async def replace_group(
    group_id: str, request: Request, tenant_id: Company, db: Db
) -> JSONResponse:
    body = await _body(request)
    team = await _team(db, tenant_id, group_id)
    if "displayName" in body:
        team.name = await _check_name(db, tenant_id, str(body["displayName"] or ""), team.id)
    ids = await _membership_ids(db, tenant_id, body.get("members"))
    await _remove_members(db, team, None)
    await db.flush()
    await _add_members(db, tenant_id, team, ids)
    await _set_external(db, tenant_id, "group", team.id, body.get("externalId"), "scim")
    record(db, "team.updated", tenant_id=tenant_id, details={"team_id": team.id, "via": "scim"})
    await db.flush()
    return scim_json(await _group_resource(db, tenant_id, team))


@router.patch("/Groups/{group_id}")
async def patch_group(group_id: str, request: Request, tenant_id: Company, db: Db) -> JSONResponse:
    body = await _body(request)
    team = await _team(db, tenant_id, group_id)
    operations = body.get("Operations")
    if not isinstance(operations, list):
        raise ScimError(400, "Operations must be a list.", "invalidSyntax")
    for operation in operations:
        if not isinstance(operation, dict):
            raise ScimError(400, "Each operation must be an object.", "invalidSyntax")
        op = str(operation.get("op") or "").lower()
        path = str(operation.get("path") or "")
        value = operation.get("value")
        one = MEMBER_PATH.match(path)
        if op == "remove" and one:
            await _remove_members(db, team, await _membership_ids(db, tenant_id, one.group(1)))
        elif path.lower() == "members":
            ids = await _membership_ids(db, tenant_id, value)
            if op == "add":
                await _add_members(db, tenant_id, team, ids)
            elif op == "remove":
                await _remove_members(db, team, ids if ids else None)
            elif op == "replace":
                await _remove_members(db, team, None)
                await db.flush()
                await _add_members(db, tenant_id, team, ids)
        elif op in ("replace", "add"):
            changes = dict(value) if not path and isinstance(value, dict) else {path: value}
            for key, item in changes.items():
                if key.lower() == "displayname":
                    team.name = await _check_name(db, tenant_id, str(item or ""), team.id)
                elif key.lower() == "externalid":
                    await _set_external(db, tenant_id, "group", team.id, item, "scim")
                elif key.lower() == "members":
                    await _add_members(
                        db, tenant_id, team, await _membership_ids(db, tenant_id, item)
                    )
        else:
            raise ScimError(400, f"Unsupported operation {op} {path}.", "invalidPath")
        await db.flush()
    record(db, "team.updated", tenant_id=tenant_id, details={"team_id": team.id, "via": "scim"})
    return scim_json(await _group_resource(db, tenant_id, team))


@router.delete("/Groups/{group_id}", status_code=204)
async def delete_group(group_id: str, tenant_id: Company, db: Db) -> Response:
    team = await _team(db, tenant_id, group_id)
    link = await _link(db, tenant_id, "group", team.id)
    if link is not None:
        await db.delete(link)
    await db.delete(team)
    record(
        db, "team.deleted", tenant_id=tenant_id, details={"team_id": int(group_id), "via": "scim"}
    )
    return Response(status_code=204)


# --- Discovery ---------------------------------------------------------------------------------


@router.get("/ServiceProviderConfig")
async def service_provider_config(tenant_id: Company) -> JSONResponse:
    return scim_json(
        {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
            "patch": {"supported": True},
            "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
            "filter": {"supported": True, "maxResults": 200},
            "changePassword": {"supported": False},
            "sort": {"supported": False},
            "etag": {"supported": False},
            "authenticationSchemes": [
                {
                    "type": "oauthbearertoken",
                    "name": "Bearer token",
                    "description": "A token made in Janus, Business → Sign-in & security.",
                }
            ],
        }
    )
