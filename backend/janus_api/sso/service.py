"""A company's single sign-on: its settings, its verified email domains, signing in through the
company's identity provider, and the rule that a company requiring SSO keeps only SSO sessions
(its Owners keep their password, the way back in if the IdP is down or misconfigured).

How a sign-in goes:
1. The sign-in page sends the work email and a random browser key to /auth/sso/start. The email's
   domain finds the company (verified domains only) and Janus sends the browser to the IdP.
2a. Google / Microsoft send the browser back to {frontend}/sso/callback with a code and the state.
2b. A SAML IdP posts its response to the company's ACS ({frontend}/api/sso/saml/{key}/acs); the
    web app passes it to /auth/sso/saml/{key}/acs, which checks it and remembers the email, then
    sends the browser on to /sso/callback with the state.
3. /sso/callback sends the state, the browser key (and the code) to /auth/sso/finish, which signs
   the person in to that company (or asks for their two-step code first, as a password would).
"""

import asyncio
import hmac
import re
import secrets
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth import schemas as auth_schemas
from janus_api.auth.models import Session, User
from janus_api.business import webhooks
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now
from janus_api.core.tenancy import set_context
from janus_api.org.models import Membership, Role, Tenant
from janus_api.sso import oidc, saml
from janus_api.sso import schemas as s
from janus_api.sso.models import ScimLink, ScimToken, SsoDomain, SsoLogin, SsoSettings

LOGIN_MINUTES = 10
TXT_PREFIX = "janus-verification="
DOMAIN_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
GUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# Shared mailbox providers: nobody's company owns these, so they cannot be claimed.
PUBLIC_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "yahoo.co.in",
        "ymail.com",
        "rediffmail.com",
        "icloud.com",
        "me.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "zoho.com",
        "zohomail.in",
        "gmx.com",
        "mail.com",
    }
)
PROVIDER_NAMES = {"google": "Google Workspace", "microsoft": "Microsoft Entra ID", "saml": "SAML"}


# --- Addresses ---------------------------------------------------------------------------------


def _frontend() -> str:
    return get_settings().frontend_url.rstrip("/")


def sp_entity_id(key: str) -> str:
    return f"{_frontend()}/api/sso/saml/{key}/metadata"


def acs_url(key: str) -> str:
    return f"{_frontend()}/api/sso/saml/{key}/acs"


def scim_base_url() -> str:
    return f"{str(get_settings().public_api_url).rstrip('/')}/scim/v2"


def email_domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().casefold() if "@" in address else ""


# --- Settings ----------------------------------------------------------------------------------


async def settings_row(db: AsyncSession, tenant_id: int, *, lock: bool = False) -> SsoSettings:
    query = select(SsoSettings).where(SsoSettings.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        row = SsoSettings(tenant_id=tenant_id, key=secrets.token_hex(8))
        db.add(row)
        await db.flush()
    return row


def domain_out(row: SsoDomain) -> s.DomainOut:
    return s.DomainOut(
        id=str(row.id),
        domain=row.domain,
        verified=row.verified_at is not None,
        verifiedAt=row.verified_at,
        lastCheckedAt=row.last_checked_at,
        lastError=row.last_error,
        txtName=row.domain,
        txtValue=f"{TXT_PREFIX}{row.token}",
    )


async def _domains(db: AsyncSession, tenant_id: int) -> list[SsoDomain]:
    return list(
        (
            await db.scalars(
                select(SsoDomain).where(SsoDomain.tenant_id == tenant_id).order_by(SsoDomain.id)
            )
        ).all()
    )


def _missing(row: SsoSettings, domains: list[SsoDomain]) -> list[str]:
    missing: list[str] = []
    if row.provider == "none":
        missing.append("Choose how your people sign in: Google Workspace, Microsoft Entra or SAML.")
    elif row.provider in ("google", "microsoft") and not oidc.ready(row.provider):
        missing.append(
            f"Sign-in with {PROVIDER_NAMES[row.provider]} is waiting for setup on this Janus"
            " server: whoever runs Janus must add its OAuth client"
            f" (JANUS_{row.provider.upper()}_CLIENT_ID and _SECRET) with the redirect address"
            f" {oidc.redirect_uri()}."
        )
    if row.provider == "microsoft" and not GUID_RE.match(row.microsoft_tenant_id):
        missing.append("Enter your Microsoft Entra tenant ID (a GUID, from the Entra overview).")
    if row.provider == "saml" and not (row.saml_idp_sso_url and row.saml_idp_certs):
        missing.append("Paste your identity provider's SAML metadata (XML or its URL).")
    if not any(item.verified_at for item in domains):
        missing.append("Verify at least one email domain with a DNS TXT record.")
    return missing


async def _scim_tokens(db: AsyncSession, tenant_id: int) -> list[s.ScimTokenOut]:
    rows = (
        await db.scalars(
            select(ScimToken)
            .where(ScimToken.tenant_id == tenant_id, ScimToken.revoked_at.is_(None))
            .order_by(ScimToken.id.desc())
        )
    ).all()
    return [
        s.ScimTokenOut(
            id=str(row.id),
            label=row.label,
            hint=row.hint,
            createdAt=row.created_at,
            lastUsedAt=row.last_used_at,
        )
        for row in rows
    ]


async def view(
    db: AsyncSession, tenant_id: int, role: str, permissions: list[str]
) -> s.SsoSettingsOut:
    row = await settings_row(db, tenant_id)
    domains = await _domains(db, tenant_id)
    jit_role = await db.get(Role, row.jit_role_id) if row.jit_role_id else None
    can_scim = "members:manage" in permissions
    return s.SsoSettingsOut(
        provider=row.provider,  # type: ignore[arg-type]
        enabled=row.enabled,
        allowPassword=row.allow_password,
        jitEnabled=row.jit_enabled,
        jitRole=jit_role.name if jit_role else "agent",
        microsoftTenantId=row.microsoft_tenant_id,
        saml=s.SamlOut(
            spEntityId=sp_entity_id(row.key),
            acsUrl=acs_url(row.key),
            spMetadataUrl=sp_entity_id(row.key),
            idpEntityId=row.saml_idp_entity_id,
            idpSsoUrl=row.saml_idp_sso_url,
            idpMetadataUrl=row.saml_metadata_url,
            certificates=[
                s.CertificateOut(expiresAt=expiry, daysLeft=(expiry - now()).days)
                for expiry in (saml.cert_expiry(pem) for pem in row.saml_idp_certs)
            ],
        ),
        domains=[domain_out(item) for item in domains],
        googleReady=oidc.ready("google"),
        microsoftReady=oidc.ready("microsoft"),
        redirectUri=oidc.redirect_uri(),
        missing=_missing(row, domains),
        canEdit="settings:manage" in permissions,
        canRequire=role == "owner",
        canManageScim=can_scim,
        scimBaseUrl=scim_base_url(),
        scimTokens=await _scim_tokens(db, tenant_id) if can_scim else [],
    )


async def _fetch_metadata(url: str) -> bytes:
    """The IdP's metadata from a public https address only, in every environment: the name is
    looked up and refused when it points inside, and the request goes to the address checked (as
    a workflow webhook). What answered is not repeated back."""
    try:
        host, target, host_header = await webhooks.pinned(url)
    except webhooks.WebhookError as error:
        raise ApiError(
            "validation_error",
            "The metadata URL must be a public https:// address. Or paste the XML instead.",
            422,
        ) from error
    try:
        async with httpx.AsyncClient(
            timeout=10, transport=webhooks.TRANSPORT, follow_redirects=False, trust_env=False
        ) as client:
            response = await client.get(
                target,
                headers={"Host": host_header, "Accept": "application/xml"},
                extensions={"sni_hostname": host},
            )
    except httpx.HTTPError:
        response = None
    if response is None or response.status_code != 200:
        raise ApiError(
            "metadata_unreachable",
            "Janus could not download the metadata from that URL. Check the address, or paste"
            " the XML instead.",
            422,
        )
    return response.content[: saml.MAX_XML_BYTES + 1]


def _changes_trust(row: SsoSettings, data: s.SsoSettingsUpdate) -> bool:
    """Whether this change decides who vouches for sign-ins: the provider, its directory or
    certificates, or switching single sign-on on."""
    return (
        (data.provider is not None and data.provider != row.provider)
        or (
            data.microsoftTenantId is not None
            and data.microsoftTenantId.casefold() != row.microsoft_tenant_id
        )
        or bool(data.samlMetadataXml and data.samlMetadataXml.strip())
        or bool(data.samlMetadataUrl)
        or (data.enabled is True and not row.enabled)
    )


async def update_settings(
    db: AsyncSession,
    user: User,
    tenant_id: int,
    role: str,
    permissions: list[str],
    data: s.SsoSettingsUpdate,
    ip: str,
) -> s.SsoSettingsOut:
    from janus_api.auth.service import reauthenticate
    from janus_api.org.service import (
        ensure_can_give,
        lock_workspace,
        membership,
        resolve_role,
        system_role,
    )

    await lock_workspace(db, tenant_id, user.id, "settings:manage")
    row = await settings_row(db, tenant_id, lock=True)
    changed: dict[str, str | int | bool] = {}
    if _changes_trust(row, data):
        # The identity provider can sign in anyone on the company's domains, the Owner included,
        # so choosing it is the Owner's, with their password.
        if role != "owner":
            raise ApiError(
                "forbidden",
                "Only the Owner can change the identity provider or switch single sign-on on.",
                403,
            )
        if not data.password:
            raise ApiError(
                "reauth_required", "Confirm your password to change single sign-on.", 403
            )
        await reauthenticate(db, user.id, tenant_id, data.password, data.code, ip, "sso_setup")
        row.idp_approved_by = user.id
    if data.provider is not None and data.provider != row.provider:
        row.provider = data.provider
        changed["provider"] = data.provider
    if data.microsoftTenantId is not None:
        value = data.microsoftTenantId.casefold()
        if value and not GUID_RE.match(value):
            raise ApiError(
                "validation_error",
                "The Entra tenant ID is a GUID like 72f988bf-86f1-41af-91ab-2d7cd011db47.",
                422,
            )
        if value != row.microsoft_tenant_id:
            row.microsoft_tenant_id = value
            changed["microsoft_tenant_id"] = value
    metadata: bytes | None = None
    if data.samlMetadataXml is not None and data.samlMetadataXml.strip():
        metadata = data.samlMetadataXml.strip().encode()
        row.saml_metadata_url = ""
    elif data.samlMetadataUrl:
        metadata = await _fetch_metadata(data.samlMetadataUrl)
        row.saml_metadata_url = data.samlMetadataUrl
    if metadata is not None:
        parsed = saml.parse_metadata(metadata)
        row.saml_idp_entity_id = parsed.entity_id[:500]
        row.saml_idp_sso_url = parsed.sso_url[:1000]
        row.saml_idp_certs = parsed.certs
        changed["saml_idp"] = parsed.entity_id[:200]
        changed["saml_certificates"] = len(parsed.certs)
    if data.jitEnabled is not None and data.jitEnabled != row.jit_enabled:
        row.jit_enabled = data.jitEnabled
        changed["jit_enabled"] = data.jitEnabled
    if data.jitRole is not None:
        if data.jitRole == "owner":
            raise ApiError(
                "validation_error", "New people cannot join as Owner. Choose another role.", 422
            )
        jit_role = await resolve_role(db, tenant_id, data.jitRole)
        if jit_role.id != row.jit_role_id:
            row.jit_role_id = jit_role.id
            changed["jit_role"] = jit_role.name
    if "jit_role" in changed or changed.get("jit_enabled") is True:
        # Choosing who newcomers join as (or letting them in as it) is handing out that role.
        giver, giver_role = await membership(db, user.id, tenant_id)
        joins_as = (
            await db.get(Role, row.jit_role_id)
            if row.jit_role_id
            else await system_role(db, "agent")
        )
        assert joins_as is not None
        ensure_can_give(giver, giver_role, joins_as)
    if data.allowPassword is not None and data.allowPassword != row.allow_password:
        if role != "owner":
            raise ApiError(
                "forbidden", "Only the Owner can decide whether single sign-on is required.", 403
            )
        row.allow_password = data.allowPassword
        changed["allow_password"] = data.allowPassword
    if data.enabled is not None and data.enabled != row.enabled:
        row.enabled = data.enabled
        changed["enabled"] = data.enabled
    if row.enabled:
        missing = _missing(row, await _domains(db, tenant_id))
        if missing:
            raise ApiError("sso_not_ready", "Not yet: " + " ".join(missing), 409)
    ended = 0
    if (
        row.enabled
        and not row.allow_password
        and ("allow_password" in changed or "enabled" in changed)
    ):
        ended = await _end_password_sessions(db, tenant_id)
        changed["sessions_ended"] = ended
    if changed:
        row.updated_by, row.updated_at = user.id, now()
        record(
            db,
            "organization.sso_updated",
            tenant_id=tenant_id,
            user_id=user.id,
            ip=ip[:45],
            details=changed,
        )
        await db.flush()
    return await view(db, tenant_id, role, permissions)


async def _end_password_sessions(db: AsyncSession, tenant_id: int) -> int:
    """SSO just became required: everyone but the Owners signs in again, through the IdP."""
    owners = (
        select(Membership.user_id)
        .join(Role, Role.id == Membership.role_id)
        .where(Membership.tenant_id == tenant_id, Role.name == "owner")
    )
    result = await db.execute(
        update(Session)
        .where(
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
            Session.via != "sso",
            Session.user_id.not_in(owners),
        )
        .values(revoked_at=now())
    )
    return int(getattr(result, "rowcount", 0) or 0)


# --- Verified domains --------------------------------------------------------------------------


async def add_domain(
    db: AsyncSession, user: User, tenant_id: int, domain: str, ip: str
) -> s.DomainOut:
    from janus_api.org.service import lock_workspace

    await lock_workspace(db, tenant_id, user.id, "settings:manage")
    value = domain.strip().casefold().removeprefix("@").rstrip(".")
    if not DOMAIN_RE.match(value):
        raise ApiError("validation_error", "Enter a domain like yourcompany.in.", 422)
    if value in PUBLIC_DOMAINS:
        raise ApiError(
            "validation_error",
            f"{value} is a public email service, so no single company can claim it.",
            422,
        )
    if await db.scalar(
        select(SsoDomain.id).where(SsoDomain.tenant_id == tenant_id, SsoDomain.domain == value)
    ):
        raise ApiError("duplicate", f"{value} is already listed.", 409)
    if len(await _domains(db, tenant_id)) >= 20:
        raise ApiError("validation_error", "A company can list up to 20 domains.", 422)
    row = SsoDomain(
        tenant_id=tenant_id, domain=value, token=secrets.token_urlsafe(24), created_by=user.id
    )
    db.add(row)
    await db.flush()
    record(
        db,
        "organization.sso_domain_added",
        tenant_id=tenant_id,
        user_id=user.id,
        ip=ip[:45],
        details={"domain": value},
    )
    return domain_out(row)


async def txt_records(domain: str) -> list[str]:
    """The domain's TXT records (tests replace this)."""
    import dns.asyncresolver
    import dns.exception
    import dns.resolver

    try:
        answer = await asyncio.wait_for(dns.asyncresolver.resolve(domain, "TXT"), timeout=8)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return []
    except (dns.exception.DNSException, TimeoutError) as error:
        raise ApiError(
            "dns_unavailable", "Janus could not look up DNS just now. Try again in a minute.", 503
        ) from error
    records: list[str] = []
    for item in answer:
        strings: Any = getattr(item, "strings", [])
        records.append(b"".join(strings).decode(errors="replace"))
    return records


async def check_domain(
    db: AsyncSession, user: User, tenant_id: int, domain_id: int, ip: str
) -> s.DomainOut:
    from janus_api.org.service import lock_workspace

    await lock_workspace(db, tenant_id, user.id, "settings:manage")
    row = await db.scalar(
        select(SsoDomain).where(SsoDomain.id == domain_id, SsoDomain.tenant_id == tenant_id)
    )
    if row is None:
        raise ApiError("not_found", "Domain not found.", 404)
    if row.verified_at:
        return domain_out(row)
    expected = f"{TXT_PREFIX}{row.token}"
    records = await txt_records(row.domain)
    row.last_checked_at = now()
    if not any(hmac.compare_digest(item.strip(), expected) for item in records):
        row.last_error = (
            "The TXT record is not there yet. DNS changes can take up to a few hours to show."
            if records
            else "No TXT records were found on this domain yet."
        )
        return domain_out(row)
    if await db.scalar(text("SELECT sso_domain_tenant(:domain)"), {"domain": row.domain}):
        row.last_error = "Another Janus company has already verified this domain."
        return domain_out(row)
    row.verified_at, row.last_error = now(), ""
    record(
        db,
        "organization.sso_domain_verified",
        tenant_id=tenant_id,
        user_id=user.id,
        ip=ip[:45],
        details={"domain": row.domain},
    )
    await db.flush()
    return domain_out(row)


async def remove_domain(
    db: AsyncSession, user: User, tenant_id: int, domain_id: int, ip: str
) -> auth_schemas.Message:
    from janus_api.org.service import lock_workspace

    await lock_workspace(db, tenant_id, user.id, "settings:manage")
    row = await db.scalar(
        select(SsoDomain).where(SsoDomain.id == domain_id, SsoDomain.tenant_id == tenant_id)
    )
    if row is None:
        raise ApiError("not_found", "Domain not found.", 404)
    settings = await settings_row(db, tenant_id, lock=True)
    others = [
        item for item in await _domains(db, tenant_id) if item.verified_at and item.id != row.id
    ]
    if settings.enabled and row.verified_at and not others:
        raise ApiError(
            "sso_needs_domain",
            "Single sign-on is on and this is its only verified domain. Switch SSO off first.",
            409,
        )
    await db.delete(row)
    record(
        db,
        "organization.sso_domain_removed",
        tenant_id=tenant_id,
        user_id=user.id,
        ip=ip[:45],
        details={"domain": row.domain},
    )
    return auth_schemas.Message(message=f"{row.domain} is removed.")


async def verified_domains(db: AsyncSession, tenant_id: int) -> set[str]:
    return set(
        (
            await db.scalars(
                select(SsoDomain.domain).where(
                    SsoDomain.tenant_id == tenant_id, SsoDomain.verified_at.is_not(None)
                )
            )
        ).all()
    )


# --- The password rule -------------------------------------------------------------------------


async def password_allowed(db: AsyncSession, tenant_id: int) -> bool:
    return bool(
        await db.scalar(text("SELECT sso_password_allowed(:tenant)"), {"tenant": tenant_id})
    )


def sso_required_error(name: str) -> ApiError:
    return ApiError(
        "sso_required",
        f"{name} signs in with single sign-on. Choose Continue with SSO and use your work email.",
        403,
    )


async def check_session_method(db: AsyncSession, tenant_id: int, role: str, via: str) -> None:
    """Before a session is issued: a company that requires SSO admits only its own SSO sign-ins,
    invitations (a one-time link the company sent) and its Owners."""
    if via in ("sso", "invitation") or role == "owner":
        return
    if not await password_allowed(db, tenant_id):
        name = await db.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
        raise sso_required_error(name or "This company")


async def password_workspace(db: AsyncSession, user_id: int) -> int:
    """The company a password sign-in opens: the first active one that still allows a password
    for this person; refuses (sso_required) when every one of them requires single sign-on."""
    # Before a company is chosen only Janus's built-in roles are visible, the Owner among them.
    owner_role = await db.scalar(
        select(Role.id).where(Role.name == "owner", Role.tenant_id.is_(None))
    )
    rows = (
        await db.execute(
            select(Membership.tenant_id, Membership.role_id)
            .where(Membership.user_id == user_id, Membership.status == "active")
            .order_by(Membership.id)
        )
    ).all()
    if not rows:
        raise ApiError("membership_inactive", "No active workspace membership.", 403)
    for tenant_id, role_id in rows:
        if role_id == owner_role or await password_allowed(db, int(tenant_id)):
            return int(tenant_id)
    raise ApiError(
        "sso_required",
        "Your company signs in with single sign-on. Choose Continue with SSO and use your work"
        " email.",
        403,
    )


# --- Signing in --------------------------------------------------------------------------------


def _no_sso(address: str) -> ApiError:
    return ApiError(
        "sso_not_found",
        f"Single sign-on is not set up for {email_domain(address) or 'that address'}. Sign in"
        " with your password, or ask your company's Janus admin.",
        404,
    )


async def start(db: AsyncSession, data: s.SsoStart, ip: str) -> s.SsoRedirect:
    address = data.email.casefold()
    domain = email_domain(address)
    if not domain:
        raise ApiError("validation_error", "Enter your work email address.", 422)
    tenant_id = await db.scalar(text("SELECT sso_domain_tenant(:domain)"), {"domain": domain})
    if tenant_id is None:
        raise _no_sso(address)
    tenant_id = int(tenant_id)
    await set_context(db, tenant_id=tenant_id)
    row = await settings_row(db, tenant_id)
    if not row.enabled or _missing(row, await _domains(db, tenant_id)):
        raise _no_sso(address)
    # Finished and abandoned sign-ins are tidied away as new ones start.
    await db.execute(
        delete(SsoLogin).where(
            SsoLogin.tenant_id == tenant_id, SsoLogin.expires_at < now() - timedelta(hours=1)
        )
    )
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    login = SsoLogin(
        tenant_id=tenant_id,
        state_hash=digest(state),
        browser_hash=digest(data.browserKey),
        provider=row.provider,
        nonce=nonce,
        login_hint=address,
        expires_at=now() + timedelta(minutes=LOGIN_MINUTES),
    )
    if row.provider == "saml":
        login.saml_request_id = saml.new_request_id()
        url = saml.authn_request_url(
            idp_sso_url=row.saml_idp_sso_url,
            sp_entity_id=sp_entity_id(row.key),
            acs_url=acs_url(row.key),
            request_id=login.saml_request_id,
            relay_state=state,
            login_hint=address,
        )
    else:
        url = oidc.authorize_url(
            row.provider,
            state=state,
            nonce=nonce,
            login_hint=address,
            domain=domain,
            microsoft_tenant_id=row.microsoft_tenant_id,
        )
    db.add(login)
    record(
        db,
        "auth.sso_started",
        tenant_id=tenant_id,
        ip=ip[:45],
        details={"provider": row.provider, "domain": domain},
    )
    return s.SsoRedirect(redirectUrl=url, provider=row.provider)


async def _pending(db: AsyncSession, state: str) -> SsoLogin:
    state_hash = digest(state)
    tenant_id = await db.scalar(text("SELECT sso_login_tenant(:hash)"), {"hash": state_hash})
    if tenant_id is None:
        raise ApiError(
            "sso_expired", "That sign-in has expired or was already used. Start again.", 401
        )
    await set_context(db, tenant_id=int(tenant_id))
    login = await db.scalar(
        select(SsoLogin).where(SsoLogin.state_hash == state_hash).with_for_update()
    )
    if login is None or login.used_at is not None or login.expires_at <= now():
        raise ApiError(
            "sso_expired", "That sign-in has expired or was already used. Start again.", 401
        )
    return login


async def saml_acs(
    db: AsyncSession, key: str, saml_response: str, relay_state: str, ip: str
) -> s.SamlAcsResult:
    """The IdP's response, posted by the browser to the company's ACS."""
    tenant_id = await db.scalar(text("SELECT sso_key_tenant(:key)"), {"key": key})
    if tenant_id is None or not re.match(r"^[A-Za-z0-9_-]{32,128}$", relay_state or ""):
        raise ApiError("sso_expired", "This sign-in is not one Janus started. Start again.", 401)
    login = await _pending(db, relay_state)
    if login.tenant_id != int(tenant_id) or login.provider != "saml" or login.asserted_email:
        raise ApiError("sso_expired", "This sign-in is not one Janus started. Start again.", 401)
    row = await settings_row(db, login.tenant_id)
    try:
        email = saml.validate_response(
            saml_response,
            certs=list(row.saml_idp_certs),
            idp_entity_id=row.saml_idp_entity_id,
            sp_entity_id=sp_entity_id(row.key),
            acs_url=acs_url(row.key),
            request_id=login.saml_request_id,
        )
    except ApiError as error:
        # The attempt is spent and the reason is kept for the company's admins.
        login.used_at = now()
        record(
            db,
            "auth.sso_failed",
            tenant_id=login.tenant_id,
            ip=ip[:45],
            details={"provider": "saml", "reason": error.message[:200]},
        )
        error.commit = True
        raise
    login.asserted_email = email
    return s.SamlAcsResult(state=relay_state)


async def _jit_member(
    db: AsyncSession, tenant_id: int, row: SsoSettings, address: str, name: str
) -> User:
    from janus_api.auth.service import create_user
    from janus_api.billing import service as billing

    await db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    await billing.check_room(db, tenant_id)
    user = await db.scalar(select(User).where(User.email == address, User.deleted_at.is_(None)))
    if user is None:
        # No password anyone knows: this person signs in through the IdP (or resets one).
        user = await create_user(
            db,
            (name or address.split("@", 1)[0])[:120],
            address,
            secrets.token_urlsafe(32),
            verified=True,
        )
        await set_context(db, tenant_id=tenant_id)
    role_id = row.jit_role_id
    if role_id is None:
        from janus_api.org.service import system_role

        role_id = (await system_role(db, "agent")).id
    db.add(Membership(tenant_id=tenant_id, user_id=user.id, role_id=role_id))
    db.add(ScimLink(tenant_id=tenant_id, kind="user", local_id=user.id, created_via="jit"))
    await db.flush()
    record(
        db,
        "membership.sso_created",
        tenant_id=tenant_id,
        details={"member_user_id": user.id, "via": "jit"},
    )
    return user


async def _is_owner(db: AsyncSession, member: Membership) -> bool:
    role = await db.scalar(select(Role.name).where(Role.id == member.role_id))
    return role == "owner"


async def finish(
    db: AsyncSession, data: s.SsoFinish, ip: str, device: str
) -> auth_schemas.TokenPair | auth_schemas.TwoStepChallenge:
    from janus_api.auth import two_step
    from janus_api.auth.service import issue_session

    login = await _pending(db, data.state)
    tenant_id = login.tenant_id
    if not hmac.compare_digest(login.browser_hash, digest(data.browserKey)):
        raise ApiError(
            "sso_expired", "This sign-in was started in another browser. Start again here.", 401
        )
    login.used_at = now()
    row = await settings_row(db, tenant_id)

    def failed(error: ApiError) -> ApiError:
        record(
            db,
            "auth.sso_failed",
            tenant_id=tenant_id,
            ip=ip[:45],
            details={"provider": login.provider, "reason": error.message[:200]},
        )
        error.commit = True
        return error

    if not row.enabled or row.provider != login.provider:
        raise failed(
            ApiError("sso_not_found", "Single sign-on was switched off. Start again.", 409)
        )
    domains = await verified_domains(db, tenant_id)
    name = ""
    if login.provider == "saml":
        if not login.asserted_email:
            raise failed(
                ApiError("sso_expired", "The IdP's answer did not arrive. Start again.", 401)
            )
        address = login.asserted_email
    else:
        if not data.code:
            raise failed(ApiError("sso_rejected", "The sign-in was cancelled.", 401))
        try:
            identity = await oidc.exchange(
                login.provider,
                data.code,
                nonce=login.nonce,
                domain_ok=domains,
                microsoft_tenant_id=row.microsoft_tenant_id,
            )
        except ApiError as error:
            raise failed(error) from None
        address, name = identity.email, identity.name
    if email_domain(address) not in domains:
        raise failed(
            ApiError(
                "sso_wrong_domain",
                f"{address} is not on one of your company's verified domains.",
                403,
            )
        )
    user = await db.scalar(select(User).where(User.email == address, User.deleted_at.is_(None)))
    member = (
        await db.scalar(
            select(Membership).where(
                Membership.tenant_id == tenant_id, Membership.user_id == user.id
            )
        )
        if user
        else None
    )
    if member is not None and member.status != "active":
        raise failed(
            ApiError(
                "membership_inactive",
                "Your access to this company is switched off. Ask your Janus admin.",
                403,
            )
        )
    if member is not None and row.idp_approved_by is None and await _is_owner(db, member):
        raise failed(
            ApiError(
                "sso_owner_unconfirmed",
                "An Owner signs in through single sign-on only once an Owner has confirmed the"
                " identity provider with their password. Sign in with your password.",
                403,
            )
        )
    if member is None:
        if not row.jit_enabled:
            raise failed(
                ApiError(
                    "sso_not_member",
                    "You signed in with your company's IdP, but you have not been added to Janus"
                    " yet. Ask your Janus admin to invite you.",
                    403,
                )
            )
        user = await _jit_member(db, tenant_id, row, address, name)
    assert user is not None
    if user.totp_enabled_at is not None:
        # Two-step sign-in still applies, as it would after a password.
        record(
            db,
            "auth.sso_verified",
            tenant_id=tenant_id,
            ip=ip[:45],
            details={"provider": login.provider, "member_user_id": user.id},
        )
        return two_step.challenge_for(user, tenant_id=tenant_id, via="sso")
    pair = await issue_session(db, user, tenant_id, ip, device, via="sso")
    record(
        db,
        "auth.login",
        user_id=user.id,
        tenant_id=tenant_id,
        ip=ip[:45],
        details={"sso": login.provider},
    )
    return pair


async def sp_metadata(db: AsyncSession, key: str) -> str:
    tenant_id = await db.scalar(text("SELECT sso_key_tenant(:key)"), {"key": key})
    if tenant_id is None:
        raise ApiError("not_found", "Not found.", 404)
    return saml.sp_metadata(entity_id=sp_entity_id(key), acs_url=acs_url(key))


# --- Ending a person's sessions in one company -------------------------------------------------


async def end_sessions(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    """Signs a person out of every device in this company. Sessions are each person's own rows
    (RLS), so this runs as that person for the one statement, then returns to the company."""
    await set_context(db, tenant_id=tenant_id, user_id=user_id)
    result = await db.execute(
        update(Session)
        .where(
            Session.user_id == user_id,
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
        )
        .values(revoked_at=now())
    )
    await set_context(db, tenant_id=tenant_id)
    return int(getattr(result, "rowcount", 0) or 0)


async def count_live_sessions(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    await set_context(db, tenant_id=tenant_id, user_id=user_id)
    count = await db.scalar(
        select(func.count())
        .select_from(Session)
        .where(
            Session.user_id == user_id,
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
        )
    )
    await set_context(db, tenant_id=tenant_id)
    return int(count or 0)


# --- SCIM tokens -------------------------------------------------------------------------------


async def create_scim_token(
    db: AsyncSession, user: User, tenant_id: int, label: str, ip: str
) -> s.ScimTokenCreated:
    from janus_api.org.service import lock_workspace

    await lock_workspace(db, tenant_id, user.id, "members:manage")
    live = await db.scalar(
        select(func.count())
        .select_from(ScimToken)
        .where(ScimToken.tenant_id == tenant_id, ScimToken.revoked_at.is_(None))
    )
    if (live or 0) >= 5:
        raise ApiError("validation_error", "Revoke an old token first (5 at most).", 422)
    token = "jscim_" + secrets.token_urlsafe(32)
    row = ScimToken(
        tenant_id=tenant_id,
        token_hash=digest(token),
        label=label or "Provisioning",
        hint=token[-4:],
        created_by=user.id,
        created_at=now(),
    )
    db.add(row)
    await db.flush()
    record(
        db,
        "organization.scim_token_created",
        tenant_id=tenant_id,
        user_id=user.id,
        ip=ip[:45],
        details={"token_id": row.id, "label": row.label},
    )
    return s.ScimTokenCreated(
        id=str(row.id),
        label=row.label,
        hint=row.hint,
        createdAt=row.created_at,
        lastUsedAt=None,
        token=token,
    )


async def revoke_scim_token(
    db: AsyncSession, user: User, tenant_id: int, token_id: int, ip: str
) -> auth_schemas.Message:
    from janus_api.org.service import lock_workspace

    await lock_workspace(db, tenant_id, user.id, "members:manage")
    row = await db.scalar(
        select(ScimToken).where(
            ScimToken.id == token_id,
            ScimToken.tenant_id == tenant_id,
            ScimToken.revoked_at.is_(None),
        )
    )
    if row is None:
        raise ApiError("not_found", "That token is already revoked.", 404)
    row.revoked_at = now()
    record(
        db,
        "organization.scim_token_revoked",
        tenant_id=tenant_id,
        user_id=user.id,
        ip=ip[:45],
        details={"token_id": row.id, "label": row.label},
    )
    return auth_schemas.Message(message="The token is revoked. Provisioning with it stops now.")
