"""Two-step sign-in (an authenticator app's 6-digit code, RFC 6238), recovery codes, the company's
sign-in policy and the sessions its admins can see and end.

The authenticator secret is encrypted with the app's encryption key (core.security.cipher), so a
copy of the database alone cannot produce codes. Recovery codes are random and kept only as
SHA-256 hashes; each works once.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import timedelta
from urllib.parse import quote

import jwt
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth import schemas
from janus_api.auth.models import LoginAttempt, Session, User
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, digest, now, verify_password
from janus_api.core.tenancy import set_context
from janus_api.org.models import Membership, Tenant

STEP_SECONDS = 30
DIGITS = 6
RECOVERY_CODES = 10
# How long the code page stays valid after the password was right.
CHALLENGE_MINUTES = 5
# Choices for signing a device out after a time unused; None keeps the 30-day session limit only.
IDLE_CHOICES = (None, 30, 120, 480, 1440, 10080)
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


# --- RFC 6238 ---------------------------------------------------------------------------------


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def current_step(at: float | None = None) -> int:
    return int((time.time() if at is None else at) // STEP_SECONDS)


def otpauth_uri(secret: str, account: str) -> str:
    label = quote(f"Janus:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer=Janus&digits={DIGITS}&period=30"


def _secret(user: User) -> str:
    if not user.totp_secret:
        raise ApiError("two_step_not_set_up", "Two-step sign-in is not set up.", 409)
    return cipher().decrypt(user.totp_secret.encode()).decode()


def _normal_recovery(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def new_recovery_codes(user: User) -> list[str]:
    codes = [
        "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(8)) for _ in range(RECOVERY_CODES)
    ]
    user.recovery_codes = [digest(code) for code in codes]
    return [f"{code[:4]}-{code[4:]}" for code in codes]


def check_code(user: User, code: str, *, allow_recovery: bool = True) -> str | None:
    """Whether `code` is the authenticator's current code (one step either side, never one used
    before) or an unused recovery code. Returns "app" or "recovery", or None; uses the code up."""
    cleaned = code.strip().replace(" ", "")
    if cleaned.isdigit() and len(cleaned) == DIGITS:
        secret = _secret(user)
        step = current_step()
        for candidate in (step - 1, step, step + 1):
            if candidate > (user.totp_last_step or 0) and hmac.compare_digest(
                code_at(secret, candidate), cleaned
            ):
                user.totp_last_step = candidate
                return "app"
        return None
    if not allow_recovery:
        return None
    hashed = digest(_normal_recovery(cleaned))
    if hashed in (user.recovery_codes or []):
        user.recovery_codes = [item for item in user.recovery_codes if item != hashed]
        return "recovery"
    return None


# --- The sign-in challenge --------------------------------------------------------------------


def challenge_for(
    user: User, *, tenant_id: int | None = None, via: str | None = None
) -> schemas.TwoStepChallenge:
    """After a password, or after a company's single sign-on (`tenant_id`, `via` = "sso"), whose
    code then opens that company."""
    extra: dict[str, str] = {"t": str(tenant_id), "via": via} if tenant_id and via else {}
    token = jwt.encode(
        {
            **extra,
            "sub": str(user.id),
            "iat": now(),
            "exp": now() + timedelta(minutes=CHALLENGE_MINUTES),
            "iss": "janus",
            "aud": "janus-two-step",
            "type": "two_step",
            # Turning two-step off and on again, or a new password, ends codes pages already open.
            "v": digest(f"{user.totp_enabled_at}:{user.password_hash}")[:16],
        },
        get_settings().jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return schemas.TwoStepChallenge(challenge=token)


def _challenge_user(token: str) -> tuple[int, str, int | None]:
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            audience="janus-two-step",
            issuer="janus",
            options={"require": ["exp", "sub", "type", "v"]},
        )
        if claims["type"] != "two_step":
            raise ValueError
        sso_tenant = int(claims["t"]) if claims.get("via") == "sso" and claims.get("t") else None
        return int(claims["sub"]), str(claims["v"]), sso_tenant
    except (jwt.PyJWTError, ValueError, TypeError) as error:
        raise ApiError(
            "challenge_expired", "That sign-in has expired. Enter your password again.", 401
        ) from error


async def _attempt(db: AsyncSession, address: str, ip: str) -> LoginAttempt:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"login:{address}:{ip}"},
    )
    attempt = await db.scalar(
        select(LoginAttempt).where(
            LoginAttempt.email_hash == digest(address), LoginAttempt.ip == ip
        )
    )
    if attempt is None:
        attempt = LoginAttempt(email_hash=digest(address), ip=ip, failed_count=0)
        db.add(attempt)
    return attempt


async def complete_login(
    db: AsyncSession, data: schemas.TwoStepLogin, ip: str, device: str
) -> schemas.TokenPair:
    from janus_api.auth.service import active_user, issue_session
    from janus_api.sso.service import password_workspace

    user_id, version, sso_tenant = _challenge_user(data.challenge)
    await set_context(db, user_id=user_id)
    user = await active_user(db, user_id, lock=True)
    if not user.totp_enabled_at or not hmac.compare_digest(
        version, digest(f"{user.totp_enabled_at}:{user.password_hash}")[:16]
    ):
        raise ApiError(
            "challenge_expired", "That sign-in has expired. Enter your password again.", 401
        )
    attempt = await _attempt(db, user.email, ip)
    if attempt.locked_until is not None and attempt.locked_until > now():
        raise ApiError(
            "too_many_attempts",
            "Too many wrong codes. Wait 15 minutes, then sign in again.",
            429,
        )
    used = check_code(user, data.code)
    if used is None:
        if attempt.locked_until is not None:
            attempt.failed_count = 0
        attempt.failed_count += 1
        attempt.locked_until = now() + timedelta(minutes=15) if attempt.failed_count >= 5 else None
        attempt.updated_at = now()
        user.failed_login_count, user.locked_until = attempt.failed_count, attempt.locked_until
        record(db, "auth.two_step_failed", user_id=user.id, ip=ip)
        raise ApiError(
            "invalid_code",
            "That code is not right. Check that your phone's clock is set automatically and"
            " try the newest code.",
            401,
            commit=True,
        )
    attempt.failed_count, attempt.locked_until = 0, None
    user.failed_login_count, user.locked_until = 0, None
    try:
        tenant_id = sso_tenant or await password_workspace(db, user.id)
    except ApiError as error:
        error.commit = True
        raise
    pair = await issue_session(
        db, user, tenant_id, ip, device, via="sso" if sso_tenant else "password"
    )
    details: dict[str, str | int | bool] = {"two_step": True}
    if sso_tenant:
        details["sso"] = True
    record(db, "auth.login", user_id=user.id, tenant_id=tenant_id, ip=ip, details=details)
    if used == "recovery":
        record(
            db,
            "auth.recovery_code_used",
            user_id=user.id,
            tenant_id=tenant_id,
            ip=ip,
            details={"left": len(user.recovery_codes or [])},
        )
    return pair


# --- Your own two-step sign-in ----------------------------------------------------------------


async def requires(db: AsyncSession, tenant_id: int) -> bool:
    return bool(await db.scalar(select(Tenant.require_two_step).where(Tenant.id == tenant_id)))


async def status(db: AsyncSession, user: User, tenant_id: int) -> schemas.TwoStepStatus:
    return schemas.TwoStepStatus(
        enabled=user.totp_enabled_at is not None,
        enabledAt=user.totp_enabled_at,
        settingUp=user.totp_enabled_at is None and user.totp_secret is not None,
        recoveryCodesLeft=len(user.recovery_codes or []) if user.totp_enabled_at else 0,
        requiredByCompany=await requires(db, tenant_id),
    )


async def _password(user: User, password: str) -> None:
    if not await verify_password(user.password_hash, password):
        raise ApiError("invalid_password", "Password is incorrect.", 400)


async def begin(db: AsyncSession, user: User, password: str) -> schemas.TwoStepSetup:
    await _password(user, password)
    if user.totp_enabled_at:
        raise ApiError("two_step_on", "Two-step sign-in is already on.", 409)
    secret = new_secret()
    user.totp_secret = cipher().encrypt(secret.encode()).decode()
    user.totp_last_step = None
    return schemas.TwoStepSetup(secret=secret, otpauthUri=otpauth_uri(secret, user.email))


async def confirm(
    db: AsyncSession, user: User, tenant_id: int, code: str, ip: str
) -> schemas.RecoveryCodes:
    if user.totp_enabled_at:
        raise ApiError("two_step_on", "Two-step sign-in is already on.", 409)
    if check_code(user, code, allow_recovery=False) is None:
        raise ApiError(
            "invalid_code",
            "That code is not right. Enter the newest 6-digit code from your authenticator app.",
            400,
        )
    user.totp_enabled_at = now()
    codes = new_recovery_codes(user)
    record(db, "auth.two_step_enabled", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return schemas.RecoveryCodes(codes=codes)


async def disable(
    db: AsyncSession, user: User, tenant_id: int, data: schemas.TwoStepConfirmed, ip: str
) -> schemas.Message:
    if await requires(db, tenant_id):
        raise ApiError(
            "two_step_required",
            "Your company requires two-step sign-in, so it cannot be switched off.",
            409,
        )
    await _password(user, data.password)
    if not user.totp_enabled_at:
        raise ApiError("two_step_off", "Two-step sign-in is already off.", 409)
    if check_code(user, data.code) is None:
        raise ApiError("invalid_code", "That code is not right.", 400)
    user.totp_secret, user.totp_enabled_at, user.totp_last_step = None, None, None
    user.recovery_codes = []
    record(db, "auth.two_step_disabled", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return schemas.Message(message="Two-step sign-in is off.")


async def regenerate(
    db: AsyncSession, user: User, tenant_id: int, data: schemas.TwoStepConfirmed, ip: str
) -> schemas.RecoveryCodes:
    await _password(user, data.password)
    if not user.totp_enabled_at:
        raise ApiError("two_step_off", "Two-step sign-in is off.", 409)
    if check_code(user, data.code, allow_recovery=False) is None:
        raise ApiError("invalid_code", "That code is not right.", 400)
    codes = new_recovery_codes(user)
    record(db, "auth.recovery_codes_regenerated", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return schemas.RecoveryCodes(codes=codes)


# --- The company's sign-in policy -------------------------------------------------------------


async def policy(db: AsyncSession, tenant_id: int, role: str) -> schemas.SecurityPolicy:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    without = (
        select(User.name, User.email)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.status == "active",
            User.deleted_at.is_(None),
            User.totp_enabled_at.is_(None),
        )
    )
    count = await db.scalar(select(func.count()).select_from(without.subquery()))
    rows = (await db.execute(without.order_by(User.name).limit(50))).all()
    return schemas.SecurityPolicy(
        requireTwoStep=tenant.require_two_step,
        idleTimeoutMinutes=tenant.idle_timeout_minutes,
        withoutTwoStepCount=int(count or 0),
        withoutTwoStep=[schemas.PersonBrief(name=name, email=email) for name, email in rows],
        canRequireTwoStep=role == "owner",
    )


async def set_policy(
    db: AsyncSession,
    user: User,
    tenant_id: int,
    role: str,
    data: schemas.SecurityPolicyUpdate,
    ip: str,
) -> schemas.SecurityPolicy:
    from janus_api.org.service import lock_workspace

    tenant = await lock_workspace(db, tenant_id, user.id, "settings:manage")
    changed: dict[str, str | int | bool] = {}
    if data.requireTwoStep is not None and data.requireTwoStep != tenant.require_two_step:
        if role != "owner":
            raise ApiError(
                "forbidden", "Only the Owner can require two-step sign-in for everyone.", 403
            )
        if data.requireTwoStep and not user.totp_enabled_at:
            raise ApiError(
                "two_step_off",
                "Switch on two-step sign-in for yourself first, in My account → Security.",
                409,
            )
        tenant.require_two_step = data.requireTwoStep
        changed["require_two_step"] = data.requireTwoStep
    if "idleTimeoutMinutes" in data.model_fields_set:
        if data.idleTimeoutMinutes not in IDLE_CHOICES:
            raise ApiError("validation_error", "Choose one of the listed times.", 422)
        tenant.idle_timeout_minutes = data.idleTimeoutMinutes
        changed["idle_timeout_minutes"] = data.idleTimeoutMinutes or 0
    if changed:
        record(
            db,
            "organization.security_policy_updated",
            tenant_id=tenant_id,
            user_id=user.id,
            ip=ip,
            details=changed,
        )
        await db.flush()
    return await policy(db, tenant_id, role)


async def enforce_policy(
    db: AsyncSession, session: Session, user: User, ip: str | None = None
) -> bool:
    """Refuses a request from outside the company's approved networks (when `ip` is given),
    signs out a session unused for longer than the company allows (raises), and says whether
    the company requires two-step sign-in that this person has not set up."""
    from janus_api.auth import ip_allowlist

    row = (
        await db.execute(
            select(
                Tenant.require_two_step,
                Tenant.idle_timeout_minutes,
                Tenant.ip_allowlist_enabled,
                Tenant.ip_allowlist,
            ).where(Tenant.id == session.tenant_id)
        )
    ).first()
    if row is None:
        return False
    required, idle, networks_on, networks = row
    if ip is not None:
        ip_allowlist.check(
            db,
            enabled=bool(networks_on),
            entries=networks,
            tenant_id=session.tenant_id,
            user_id=user.id,
            ip=ip,
        )
    if idle and session.last_used_at < now() - timedelta(minutes=idle):
        session.revoked_at = now()
        record(
            db,
            "auth.session_timed_out",
            user_id=user.id,
            tenant_id=session.tenant_id,
            details={"session_id": session.id, "minutes": idle},
        )
        raise ApiError(
            "session_idle",
            "You were signed out after a time without use. Sign in again.",
            401,
            commit=True,
        )
    return bool(required) and user.totp_enabled_at is None


# --- Members' sessions, for those who manage members -------------------------------------------


async def company_sessions(
    db: AsyncSession, tenant_id: int, current_id: int, before: int | None, limit: int
) -> schemas.CompanySessionsPage:
    query = (
        select(Session, User)
        .join(User, User.id == Session.user_id)
        .where(
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
            Session.expires_at > now(),
        )
    )
    if before:
        query = query.where(Session.id < before)
    rows = (await db.execute(query.order_by(Session.id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return schemas.CompanySessionsPage(
        items=[
            schemas.CompanySessionOut(
                id=str(session.id),
                userId=str(user.id),
                name=user.name,
                email=user.email,
                twoStep=user.totp_enabled_at is not None,
                device=session.device,
                ip=session.ip,
                createdAt=session.created_at,
                lastUsedAt=session.last_used_at,
                current=session.id == current_id,
            )
            for session, user in rows
        ],
        nextBefore=str(rows[-1][0].id) if more and rows else None,
    )


async def end_session(
    db: AsyncSession, tenant_id: int, actor_id: int, session_id: int, ip: str
) -> schemas.Message:
    session = await db.scalar(
        select(Session).where(
            Session.id == session_id,
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
        )
    )
    if session is None:
        raise ApiError("not_found", "That session has already ended.", 404)
    session.revoked_at = now()
    record(
        db,
        "auth.member_session_ended",
        user_id=actor_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"session_id": session_id, "member_user_id": session.user_id},
    )
    return schemas.Message(message="That device is signed out.")


async def sign_out_member(
    db: AsyncSession, tenant_id: int, actor_id: int, current_id: int, user_id: int, ip: str
) -> schemas.Message:
    member = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.user_id == user_id
        )
    )
    if member is None:
        raise ApiError("not_found", "That person is not in this company.", 404)
    result = await db.execute(
        update(Session)
        .where(
            Session.user_id == user_id,
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
            Session.id != current_id,
        )
        .values(revoked_at=now())
    )
    ended = int(getattr(result, "rowcount", 0) or 0)
    record(
        db,
        "auth.member_signed_out",
        user_id=actor_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"member_user_id": user_id, "sessions": ended},
    )
    return schemas.Message(
        message=f"Signed out of {ended} {'device' if ended == 1 else 'devices'} in this company."
    )
