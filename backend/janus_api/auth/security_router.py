"""Two-step sign-in, the company's sign-in policy and members' sessions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from janus_api.auth import ip_allowlist, schemas, two_step
from janus_api.auth.service import Actor, active_user
from janus_api.core.deps import (
    CurrentActor,
    Db,
    client_address,
    request_device,
    request_ip,
    require,
    require_any,
)

router = APIRouter(prefix="/v1", tags=["Security"])
MemberManager = Annotated[Actor, Depends(require("members:manage"))]
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]
PolicyReader = Annotated[Actor, Depends(require_any("settings:manage", "members:manage"))]


@router.post("/auth/two-step", response_model=schemas.TokenPair)
async def two_step_login(data: schemas.TwoStepLogin, db: Db, request: Request) -> schemas.TokenPair:
    """The second step of signing in: the challenge from /auth/login and a code."""
    return await two_step.complete_login(db, data, request_ip(request), request_device(request))


@router.get("/me/two-step", response_model=schemas.TwoStepStatus)
async def my_two_step(actor: CurrentActor, db: Db) -> schemas.TwoStepStatus:
    return await two_step.status(db, actor.user, actor.session.tenant_id)


@router.post("/me/two-step/setup", response_model=schemas.TwoStepSetup)
async def begin_two_step(
    data: schemas.PasswordOnly, actor: CurrentActor, db: Db
) -> schemas.TwoStepSetup:
    """A new authenticator key. Nothing changes at sign-in until a code from it is confirmed."""
    user = await active_user(db, actor.user.id, lock=True)
    return await two_step.begin(db, user, data.password)


@router.post("/me/two-step/confirm", response_model=schemas.RecoveryCodes)
async def confirm_two_step(
    data: schemas.TwoStepCode, actor: CurrentActor, db: Db, request: Request
) -> schemas.RecoveryCodes:
    """Switches two-step sign-in on with a code from the app; returns recovery codes, once."""
    user = await active_user(db, actor.user.id, lock=True)
    return await two_step.confirm(db, user, actor.session.tenant_id, data.code, request_ip(request))


@router.post("/me/two-step/disable", response_model=schemas.Message)
async def disable_two_step(
    data: schemas.TwoStepConfirmed, actor: CurrentActor, db: Db, request: Request
) -> schemas.Message:
    user = await active_user(db, actor.user.id, lock=True)
    return await two_step.disable(db, user, actor.session.tenant_id, data, request_ip(request))


@router.post("/me/two-step/recovery-codes", response_model=schemas.RecoveryCodes)
async def new_recovery_codes(
    data: schemas.TwoStepConfirmed, actor: CurrentActor, db: Db, request: Request
) -> schemas.RecoveryCodes:
    """Ten new recovery codes; the old ones stop working."""
    user = await active_user(db, actor.user.id, lock=True)
    return await two_step.regenerate(db, user, actor.session.tenant_id, data, request_ip(request))


@router.get("/security/policy", response_model=schemas.SecurityPolicy)
async def security_policy(actor: PolicyReader, db: Db) -> schemas.SecurityPolicy:
    return await two_step.policy(db, actor.session.tenant_id, actor.role)


@router.patch("/security/policy", response_model=schemas.SecurityPolicy)
async def update_security_policy(
    data: schemas.SecurityPolicyUpdate, actor: SettingsManager, db: Db, request: Request
) -> schemas.SecurityPolicy:
    """The idle sign-out time (admins) and two-step sign-in for everyone (the Owner)."""
    return await two_step.set_policy(
        db, actor.user, actor.session.tenant_id, actor.role, data, request_ip(request)
    )


@router.get("/security/networks", response_model=schemas.NetworkRules)
async def network_rules(actor: PolicyReader, db: Db, request: Request) -> schemas.NetworkRules:
    """The approved networks, and the address this request came from."""
    ip, via_proxy = client_address(request)
    return await ip_allowlist.rules(db, actor.session.tenant_id, actor.role, ip, via_proxy)


@router.put("/security/networks", response_model=schemas.NetworkRules)
async def update_network_rules(
    data: schemas.NetworkRulesUpdate, actor: SettingsManager, db: Db, request: Request
) -> schemas.NetworkRules:
    """The Owner switches the approved networks on or off and replaces the list. Switching on,
    or editing while on, is refused unless the Owner's own address stays in the list."""
    ip, via_proxy = client_address(request)
    return await ip_allowlist.set_rules(
        db, actor.user, actor.session.tenant_id, actor.role, data, ip, via_proxy
    )


@router.get("/security/sessions", response_model=schemas.CompanySessionsPage)
async def company_sessions(
    actor: MemberManager,
    db: Db,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> schemas.CompanySessionsPage:
    """Every device signed in to this company, newest first."""
    return await two_step.company_sessions(
        db, actor.session.tenant_id, actor.session.id, before, limit
    )


@router.delete("/security/sessions/{session_id}", response_model=schemas.Message)
async def end_company_session(
    session_id: schemas.Identifier, actor: MemberManager, db: Db, request: Request
) -> schemas.Message:
    return await two_step.end_session(
        db, actor.session.tenant_id, actor.user.id, session_id, request_ip(request)
    )


@router.post("/security/members/{user_id}/sign-out", response_model=schemas.Message)
async def sign_out_member(
    user_id: schemas.Identifier, actor: MemberManager, db: Db, request: Request
) -> schemas.Message:
    """Signs a person out of every device in this company (not your own current one)."""
    return await two_step.sign_out_member(
        db, actor.session.tenant_id, actor.user.id, actor.session.id, user_id, request_ip(request)
    )
