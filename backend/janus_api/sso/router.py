"""Single sign-on: the company's settings (Business → Sign-in & security) and the public sign-in
steps. SCIM provisioning is in sso/scim.py."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response

from janus_api.auth import schemas as auth_schemas
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_device, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.sso import schemas, service

router = APIRouter(prefix="/v1", tags=["Single sign-on"])
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]
MemberManager = Annotated[Actor, Depends(require("members:manage"))]


async def _scim_manager(actor: MemberManager) -> Actor:
    """A SCIM token adds and removes people (members:manage) and is a sign-in setting, listed
    and revoked only on Sign-in & security (settings:manage): it takes both."""
    if "settings:manage" not in actor.permissions:
        raise ApiError("forbidden", "You do not have permission for this action.", 403)
    return actor


ScimManager = Annotated[Actor, Depends(_scim_manager)]


@router.get("/security/sso", response_model=schemas.SsoSettingsOut)
async def sso_settings(actor: SettingsManager, db: Db) -> schemas.SsoSettingsOut:
    return await service.view(db, actor.session.tenant_id, actor.role, actor.permissions)


@router.patch("/security/sso", response_model=schemas.SsoSettingsOut)
async def update_sso_settings(
    data: schemas.SsoSettingsUpdate, actor: SettingsManager, db: Db, request: Request
) -> schemas.SsoSettingsOut:
    """Owners and admins set it up; only the Owner can require it."""
    return await service.update_settings(
        db,
        actor.user,
        actor.session.tenant_id,
        actor.role,
        actor.permissions,
        data,
        request_ip(request),
    )


@router.post("/security/sso/domains", response_model=schemas.DomainOut, status_code=201)
async def add_domain(
    data: schemas.DomainCreate, actor: SettingsManager, db: Db, request: Request
) -> schemas.DomainOut:
    return await service.add_domain(
        db, actor.user, actor.session.tenant_id, data.domain, request_ip(request)
    )


@router.post("/security/sso/domains/{domain_id}/check", response_model=schemas.DomainOut)
async def check_domain(
    domain_id: auth_schemas.Identifier, actor: SettingsManager, db: Db, request: Request
) -> schemas.DomainOut:
    """Looks for the TXT record now; says honestly when it is not there yet."""
    return await service.check_domain(
        db, actor.user, actor.session.tenant_id, domain_id, request_ip(request)
    )


@router.delete("/security/sso/domains/{domain_id}", response_model=auth_schemas.Message)
async def remove_domain(
    domain_id: auth_schemas.Identifier, actor: SettingsManager, db: Db, request: Request
) -> auth_schemas.Message:
    return await service.remove_domain(
        db, actor.user, actor.session.tenant_id, domain_id, request_ip(request)
    )


@router.post("/security/scim-tokens", response_model=schemas.ScimTokenCreated, status_code=201)
async def create_scim_token(
    data: schemas.ScimTokenCreate, actor: ScimManager, db: Db, request: Request
) -> schemas.ScimTokenCreated:
    """A new SCIM token, shown this once."""
    return await service.create_scim_token(
        db, actor.user, actor.session.tenant_id, data.label, request_ip(request)
    )


@router.delete("/security/scim-tokens/{token_id}", response_model=auth_schemas.Message)
async def revoke_scim_token(
    token_id: auth_schemas.Identifier, actor: ScimManager, db: Db, request: Request
) -> auth_schemas.Message:
    return await service.revoke_scim_token(
        db, actor.user, actor.session.tenant_id, token_id, request_ip(request)
    )


# --- Public sign-in steps ----------------------------------------------------------------------


@router.post("/auth/sso/start", response_model=schemas.SsoRedirect)
async def start(data: schemas.SsoStart, db: Db, request: Request) -> schemas.SsoRedirect:
    """Finds the company by the work email's verified domain and returns where to send the
    browser."""
    return await service.start(db, data, request_ip(request))


@router.post(
    "/auth/sso/finish",
    response_model=auth_schemas.TokenPair | auth_schemas.TwoStepChallenge,
)
async def finish(
    data: schemas.SsoFinish, db: Db, request: Request
) -> auth_schemas.TokenPair | auth_schemas.TwoStepChallenge:
    return await service.finish(db, data, request_ip(request), request_device(request))


@router.post("/auth/sso/saml/{key}/acs", response_model=schemas.SamlAcsResult)
async def saml_acs(
    key: str,
    db: Db,
    request: Request,
    SAMLResponse: Annotated[str, Form(max_length=700_000)],  # noqa: N803 - SAML's field name
    RelayState: Annotated[str, Form(max_length=200)] = "",  # noqa: N803
) -> schemas.SamlAcsResult:
    """The IdP's answer, passed on by the web app's ACS address."""
    return await service.saml_acs(db, key[:32], SAMLResponse, RelayState, request_ip(request))


@router.get("/auth/sso/saml/{key}/metadata")
async def saml_metadata(key: str, db: Db) -> Response:
    return Response(
        await service.sp_metadata(db, key[:32]), media_type="application/samlmetadata+xml"
    )
