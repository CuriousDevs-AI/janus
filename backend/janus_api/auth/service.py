from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.auth import attempts, ip_allowlist, reach, schemas, two_step
from janus_api.auth.models import (
    EmailChange,
    EmailVerification,
    LoginAttempt,
    PasswordReset,
    RetiredRefresh,
    Session,
    User,
)
from janus_api.core import email, storage
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import (
    DUMMY_HASH,
    access_token,
    decode_access,
    digest,
    hash_password,
    now,
    random_token,
    verify_password,
)
from janus_api.core.tenancy import set_context
from janus_api.org import service as org
from janus_api.org.schemas import InvitationOut


@dataclass
class Actor:
    user: User
    session: Session
    role: str
    permissions: list[str]
    # The company requires two-step sign-in and this person has not set it up yet.
    two_step_missing: bool = False


def user_out(user: User) -> schemas.UserOut:
    return schemas.UserOut(
        id=str(user.id),
        name=user.name,
        email=user.email,
        username=user.username,
        phone=user.phone,
        avatar_url=user.avatar_url,
        timezone=user.timezone,
        language=user.language,
        bio=user.bio,
        title=user.title,
        status_text=user.status_text,
        email_verified_at=user.email_verified_at,
    )


async def email_lock(db: AsyncSession, address: str) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"email:{address}"}
    )


async def active_user(db: AsyncSession, user_id: int, *, lock: bool = False) -> User:
    statement = select(User).where(User.id == user_id, User.deleted_at.is_(None))
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    # Acquire the user lock before flushing session writes (consistent lock order).
    with db.no_autoflush:
        user = await db.scalar(statement)
    if user is None:
        raise ApiError("unauthorized", "Invalid or expired session.", 401)
    return user


async def reauthenticate(
    db: AsyncSession,
    user_id: int,
    tenant_id: int,
    password: str,
    code: str,
    ip: str,
    action: str,
) -> None:
    """The person's password again, and their 2-step code when they use 2-step sign-in."""
    user = await active_user(db, user_id, lock=True)
    ok = await verify_password(user.password_hash, password)
    if ok and user.totp_enabled_at is not None:
        if not code.strip():
            raise ApiError("two_step_code_required", "Enter the code from your authenticator.", 400)
        ok = two_step.check_code(user, code) is not None
    if not ok:
        record(
            db,
            "company.reauth_failed",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=ip,
            details={"for": action},
        )
        error = ApiError("invalid_password", "That password or code is not right.", 400)
        error.commit = True
        raise error


async def create_user(
    db: AsyncSession,
    name: str,
    address: str,
    password: str,
    *,
    verified: bool = False,
    username: str | None = None,
) -> User:
    await email_lock(db, address)
    if await db.scalar(select(User.id).where(User.email == address)):
        raise ApiError("account_unavailable", "Unable to create this account. Try signing in.", 409)
    if username is not None:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"username:{username}"},
        )
        if await db.scalar(select(User.id).where(User.username == username)):
            raise ApiError("username_taken", "That username is taken. Try another.", 409)
    user = User(
        name=name.strip(),
        email=address,
        username=username,
        password_hash=await hash_password(password),
        email_verified_at=now() if verified else None,
    )
    db.add(user)
    await db.flush()
    await set_context(db, user_id=user.id)
    return user


async def verification_email(db: AsyncSession, user: User, *, resend: bool = False) -> None:
    token = random_token()
    db.add(
        EmailVerification(
            user_id=user.id,
            token_hash=digest(token),
            expires_at=now() + timedelta(hours=24),
            is_resend=resend,
        )
    )
    await db.flush()
    await email.send_token(user.email, "verify-email", token)


async def signup(db: AsyncSession, data: schemas.Signup, ip: str) -> schemas.Message:
    user = await create_user(
        db, data.name, str(data.email).casefold(), data.password, username=data.username
    )
    # The first company is named after the person until the setup wizard gives it its real name
    # (docs/decisions.md, 2 November 2026); the wizard knows this name as a placeholder.
    company = (data.business_name or "").strip() or f"{user.name}'s company"[:160]
    tenant_id = await org.create_workspace(db, user.id, company)
    from janus_api.crm.crm_workspace import ensure_default_crm

    await ensure_default_crm(db, tenant_id, user.id)
    if get_settings().environment == "development":
        user.email_verified_at = now()
    else:
        await verification_email(db, user)
    record(db, "auth.signup", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return schemas.Message(message="Account created. Check your email to verify it.")


async def issue_session(
    db: AsyncSession,
    user: User,
    tenant_id: int,
    ip: str,
    device: str,
    *,
    via: str = "password",
) -> schemas.TokenPair:
    from janus_api.sso.service import check_session_method

    await set_context(db, user_id=user.id, tenant_id=tenant_id)
    _, role = await org.membership(db, user.id, tenant_id)
    # Every way in to a company (password, two-step code, switching company, an invitation,
    # single sign-on) comes through here, so its approved networks are checked once, here, and
    # a company that requires single sign-on refuses the other ways (its Owners excepted).
    await ip_allowlist.check_sign_in(db, tenant_id, user.id, ip)
    await check_session_method(db, tenant_id, role.name, via)
    refresh = random_token()
    session = Session(
        user_id=user.id,
        tenant_id=tenant_id,
        refresh_hash=digest(refresh),
        ip=ip,
        device=device[:512],
        expires_at=now() + timedelta(days=30),
        via=via,
    )
    db.add(session)
    await db.flush()
    return schemas.TokenPair(
        access_token=access_token(user.id, tenant_id, session.id), refresh_token=refresh
    )


async def login(
    db: AsyncSession, data: schemas.Login, ip: str, device: str
) -> schemas.TokenPair | schemas.TwoStepChallenge:
    address = data.email.casefold()
    if "@" not in address:
        # A username: sign in as the account that chose it. Attempts are still counted per
        # username, so guessing passwords for it is limited the same way.
        found = await db.scalar(select(User.email).where(User.username == address))
        address = found or address
    attempt = await attempts.for_address(db, address, ip)
    user = await db.scalar(
        select(User).where(User.email == address, User.deleted_at.is_(None)).with_for_update()
    )
    await set_context(db, user_id=user.id if user else None)
    try:
        await attempts.check(db, address, attempt, "passwords")
    except ApiError as error:
        record(
            db,
            "auth.login_failed",
            user_id=user.id if user else None,
            ip=ip,
            details={"email_hash": digest(address), "reason": "too_many_attempts"},
        )
        error.commit = True
        raise
    valid = await verify_password(user.password_hash if user else DUMMY_HASH, data.password)
    if not valid or user is None:
        attempts.failed(attempt)
        if user:
            user.failed_login_count, user.locked_until = attempt.failed_count, attempt.locked_until
        record(
            db,
            "auth.login_failed",
            user_id=user.id if user else None,
            ip=ip,
            details={"email_hash": digest(address)},
        )
        raise ApiError(
            "invalid_credentials", "Invalid email, username or password.", 401, commit=True
        )
    from janus_api.sso.service import password_workspace

    if user.totp_enabled_at is not None:
        # The password is right; the code comes next. Failures are not cleared until the code is
        # right too, so wrong codes and wrong passwords share the same limit.
        await password_workspace(db, user.id)
        return two_step.challenge_for(user)
    attempt.failed_count, attempt.locked_until = 0, None
    user.failed_login_count, user.locked_until = 0, None
    try:
        # The first company that still takes a password from this person (single sign-on).
        tenant_id = await password_workspace(db, user.id)
    except ApiError as error:
        record(
            db,
            "auth.login_failed",
            user_id=user.id,
            ip=ip,
            details={"reason": "membership_inactive"},
        )
        error.commit = True
        raise
    pair = await issue_session(db, user, tenant_id, ip, device)
    record(db, "auth.login", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return pair


async def authenticate(db: AsyncSession, token: str, ip: str | None = None) -> Actor:
    """The signed-in person for an access token. With `ip`, the company's approved networks are
    checked too (core/deps.current_actor passes it for every signed-in request)."""
    user_id, tenant_id, session_id = decode_access(token)
    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    # No row lock: it would be held for the whole request, so one person's requests would run one
    # at a time and anyone saving a row that names this person would wait for them.
    user = await active_user(db, user_id)
    session = await db.scalar(
        select(Session).where(
            Session.id == session_id,
            Session.user_id == user_id,
            Session.tenant_id == tenant_id,
            Session.revoked_at.is_(None),
            Session.expires_at > now(),
        )
    )
    if session is None:
        raise ApiError("unauthorized", "Invalid or expired session.", 401)
    member, role = await org.membership(db, user_id, tenant_id)
    missing = await two_step.enforce_policy(db, session, user, ip)
    await mark_used(db, session)
    return Actor(user, session, role.name, org.permissions_of(member, role), missing)


USE_INTERVAL = timedelta(minutes=1)


async def mark_used(db: AsyncSession, session: Session) -> None:
    """Notes when the session was last used (the idle sign-out reads it), at most once a minute and
    without waiting: if another request of the same session holds the row, that one notes it."""
    if session.last_used_at > now() - USE_INTERVAL:
        return
    free = select(Session.id).where(Session.id == session.id).with_for_update(skip_locked=True)
    await db.execute(
        update(Session)
        .where(Session.id.in_(free.scalar_subquery()))
        .values(last_used_at=now())
        .execution_options(synchronize_session=False)
    )


# A browser that sends two refreshes at once loses one to the other; the loser's token is retired
# by then, and within this window that is a race, not a copied token.
REUSE_GRACE = timedelta(seconds=30)
# Retired tokens the worker deletes per pass, every ten minutes: far more than ten minutes retire.
PRUNE_BATCH = 5000


async def _end_reused(db: AsyncSession, token_hash: str, ip: str) -> bool:
    """A token its session already rotated away from, presented again after the grace: someone
    holds a copy. The session ends for both holders. Says whether it was one."""
    reused = (
        await db.execute(text("SELECT * FROM refresh_reused(:hash)"), {"hash": token_hash})
    ).first()
    if reused is None or reused.retired_at > now() - REUSE_GRACE:
        return False
    await set_context(db, user_id=int(reused.user_id))
    session = await db.get(Session, int(reused.session_id), with_for_update=True)
    if session is None:
        return False
    await set_context(db, user_id=session.user_id, tenant_id=session.tenant_id)
    if session.revoked_at is None:
        session.revoked_at = now()
    record(
        db,
        "auth.refresh_reused",
        user_id=session.user_id,
        tenant_id=session.tenant_id,
        ip=ip,
        details={"session_id": session.id},
    )
    return True


async def refresh(db: AsyncSession, token: str, ip: str) -> schemas.TokenPair:
    token_hash = digest(token)
    user_id = await db.scalar(text("SELECT refresh_user(:hash)"), {"hash": token_hash})
    if user_id is None:
        if not await _end_reused(db, token_hash, ip):
            record(db, "auth.refresh_rejected", ip=ip)
        raise ApiError("unauthorized", "Invalid or expired refresh token.", 401, commit=True)
    await set_context(db, user_id=int(user_id))
    user = await active_user(db, int(user_id), lock=True)
    session = await db.scalar(
        select(Session)
        .where(
            Session.refresh_hash == token_hash,
            Session.revoked_at.is_(None),
            Session.expires_at > now(),
        )
        .with_for_update()
    )
    if session is None:
        raise ApiError("unauthorized", "Invalid or expired refresh token.", 401)
    await set_context(db, user_id=user.id, tenant_id=session.tenant_id)
    await org.membership(db, user.id, session.tenant_id)
    await two_step.enforce_policy(db, session, user, ip)
    new_refresh = random_token()
    db.add(RetiredRefresh(session_id=session.id, user_id=user.id, refresh_hash=token_hash))
    session.refresh_hash, session.last_used_at = digest(new_refresh), now()
    record(db, "auth.refresh", user_id=user.id, tenant_id=session.tenant_id, ip=ip)
    return schemas.TokenPair(
        access_token=access_token(user.id, session.tenant_id, session.id), refresh_token=new_refresh
    )


async def prune_retired_refreshes(factory: async_sessionmaker[AsyncSession]) -> int:
    """Deletes a batch of retired refresh tokens that can no longer be used: older than a session
    lasts, or of a session that expired or ended (migration 0563). Returns how many went."""
    async with factory() as db, db.begin():
        pruned = await db.scalar(
            text("SELECT public.prune_retired_refreshes(:batch)"), {"batch": PRUNE_BATCH}
        )
        return int(pruned or 0)


async def revoke_sessions(db: AsyncSession, user_id: int, *, except_id: int | None = None) -> int:
    """Ends the person's live sessions (all but `except_id`) and says how many were live."""
    statement = update(Session).where(
        Session.user_id == user_id, Session.revoked_at.is_(None), Session.expires_at > now()
    )
    if except_id is not None:
        statement = statement.where(Session.id != except_id)
    result = await db.execute(statement.values(revoked_at=now()))
    return int(getattr(result, "rowcount", 0) or 0)


async def logout(
    db: AsyncSession, actor: Actor, ip: str, *, all_sessions: bool = False
) -> schemas.Message:
    await active_user(db, actor.user.id, lock=True)
    if all_sessions:
        await revoke_sessions(db, actor.user.id)
    else:
        actor.session.revoked_at = now()
    record(
        db,
        "auth.logout_all" if all_sessions else "auth.logout",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
    )
    return schemas.Message(message="Logged out.")


async def sign_out_others(db: AsyncSession, actor: Actor, ip: str) -> schemas.Message:
    """Signs out every other device in one go, however many there are (the list shows only the
    most recent), and says how many it was."""
    await active_user(db, actor.user.id, lock=True)
    count = await revoke_sessions(db, actor.user.id, except_id=actor.session.id)
    record(
        db,
        "auth.logout_others",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={"count": count},
    )
    devices = "device" if count == 1 else "devices"
    return schemas.Message(message=f"Signed out of {count} other {devices}.")


SESSIONS_SHOWN = 50


async def list_sessions(db: AsyncSession, actor: Actor) -> schemas.Sessions:
    live = and_(
        Session.user_id == actor.user.id,
        Session.revoked_at.is_(None),
        Session.expires_at > now(),
    )
    total = await db.scalar(select(func.count(Session.id)).where(live))
    # The current session first, so it is shown however many others were used since.
    sessions = (
        await db.scalars(
            select(Session)
            .where(live)
            .order_by((Session.id == actor.session.id).desc(), Session.last_used_at.desc())
            .limit(SESSIONS_SHOWN)
        )
    ).all()
    items = [
        schemas.SessionOut(
            id=str(s.id),
            tenant_id=str(s.tenant_id),
            device=s.device,
            ip=s.ip,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            current=s.id == actor.session.id,
        )
        for s in sessions
    ]
    return schemas.Sessions(items=items, total=int(total or 0))


async def revoke_device(
    db: AsyncSession, actor: Actor, session_id: int, ip: str
) -> schemas.Message:
    await active_user(db, actor.user.id, lock=True)
    session = await db.scalar(
        select(Session).where(Session.id == session_id, Session.user_id == actor.user.id)
    )
    if not session:
        raise ApiError("not_found", "Session not found.", 404)
    session.revoked_at = now()
    record(
        db,
        "auth.session_revoked",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={"session_id": session_id},
    )
    return schemas.Message(message="Session revoked.")


async def forgot_password(db: AsyncSession, address: str, ip: str) -> schemas.Message:
    user = await db.scalar(
        select(User)
        .where(User.email == address.casefold(), User.deleted_at.is_(None))
        .with_for_update()
    )
    if user:
        await set_context(db, user_id=user.id)
        count = await db.scalar(
            select(func.count())
            .select_from(PasswordReset)
            .where(
                PasswordReset.user_id == user.id,
                PasswordReset.created_at > now() - timedelta(hours=1),
            )
        )
        if (count or 0) < 3:
            token = random_token()
            db.add(
                PasswordReset(
                    user_id=user.id,
                    token_hash=digest(token),
                    expires_at=now() + timedelta(minutes=30),
                )
            )
            await db.flush()
            try:
                await email.send_token(user.email, "reset-password", token)
            except ApiError:
                record(db, "auth.reset_email_failed", user_id=user.id, ip=ip)
        record(db, "auth.password_reset_requested", user_id=user.id, ip=ip)
    return schemas.Message(message="If the account exists, a reset link will be sent.")


async def invalidate_email_tokens(db: AsyncSession, user_id: int) -> None:
    for model in (PasswordReset, EmailVerification, EmailChange):
        await db.execute(
            update(model)
            .where(model.user_id == user_id, model.used_at.is_(None))
            .values(used_at=now())
        )


async def reset_password(db: AsyncSession, data: schemas.ResetPassword, ip: str) -> schemas.Message:
    row = await db.scalar(
        select(PasswordReset).where(PasswordReset.token_hash == digest(data.token))
    )
    if row is None:
        raise ApiError("invalid_token", "Invalid or expired reset link.")
    user = await active_user(db, row.user_id, lock=True)
    await db.refresh(row)
    if row.used_at is not None or row.expires_at <= now():
        raise ApiError("invalid_token", "Invalid or expired reset link.")
    await set_context(db, user_id=user.id)
    user.password_hash = await hash_password(data.new_password)
    await invalidate_email_tokens(db, user.id)
    await revoke_sessions(db, user.id)
    # Wrong guesses by others no longer keep the owner of the email out.
    await db.execute(delete(LoginAttempt).where(LoginAttempt.email_hash == digest(user.email)))
    user.failed_login_count, user.locked_until = 0, None
    record(db, "auth.password_reset", user_id=user.id, ip=ip)
    return schemas.Message(message="Password reset. Sign in again.")


# A verification email can be asked for again 30 seconds after the last one, five times an hour.
RESEND_GAP_SECONDS = 30
RESENDS_PER_HOUR = 5


async def resend_verification(db: AsyncSession, address: str, ip: str) -> schemas.Message:
    # Unknown addresses get the same receipt; only actual sends consume quota.
    user = await db.scalar(
        select(User)
        .where(User.email == address.casefold(), User.deleted_at.is_(None))
        .with_for_update()
    )
    if user and not user.email_verified_at:
        await set_context(db, user_id=user.id)
        last = await db.scalar(
            select(func.max(EmailVerification.created_at)).where(
                EmailVerification.user_id == user.id
            )
        )
        wait = RESEND_GAP_SECONDS - int((now() - last).total_seconds()) if last is not None else 0
        if wait > 0:
            raise ApiError(
                "resend_too_soon",
                f"An email went out moments ago. You can ask for another in {wait} seconds.",
                429,
            )
        count = await db.scalar(
            select(func.count())
            .select_from(EmailVerification)
            .where(
                EmailVerification.user_id == user.id,
                EmailVerification.is_resend.is_(True),
                EmailVerification.created_at > now() - timedelta(hours=1),
            )
        )
        if (count or 0) >= RESENDS_PER_HOUR:
            raise ApiError(
                "rate_limited",
                f"That is {RESENDS_PER_HOUR} emails in the last hour. Check your spam folder,"
                " or try again in an hour.",
                429,
            )
        await verification_email(db, user, resend=True)
        record(db, "auth.verification_resent", user_id=user.id, ip=ip)
    return schemas.Message(message="If verification is needed, an email will be sent.")


async def verify_email(db: AsyncSession, token: str, ip: str) -> schemas.Message:
    token_hash = digest(token)
    verification = await db.scalar(
        select(EmailVerification).where(EmailVerification.token_hash == token_hash)
    )
    change = (
        None
        if verification
        else await db.scalar(select(EmailChange).where(EmailChange.token_hash == token_hash))
    )
    row = verification or change
    if row is None:
        raise ApiError("invalid_token", "Invalid or expired verification link.")
    user = await active_user(db, row.user_id, lock=True)
    await db.refresh(row)
    if row.used_at is not None or row.expires_at <= now():
        raise ApiError("invalid_token", "Invalid or expired verification link.")
    await set_context(db, user_id=user.id)
    if change:
        await email_lock(db, change.new_email)
        if await db.scalar(
            select(User.id).where(User.email == change.new_email, User.id != user.id)
        ):
            raise ApiError("email_unavailable", "That email address cannot be used.", 409)
        user.email = change.new_email
        await invalidate_email_tokens(db, user.id)
        await revoke_sessions(db, user.id)
    else:
        await db.execute(
            update(EmailVerification)
            .where(EmailVerification.user_id == user.id, EmailVerification.used_at.is_(None))
            .values(used_at=now())
        )
    user.email_verified_at, row.used_at = now(), now()
    record(db, "auth.email_changed" if change else "auth.email_verified", user_id=user.id, ip=ip)
    return schemas.Message(message="Email verified.")


async def me(db: AsyncSession, actor: Actor) -> schemas.Me:
    tenants = await org.list_workspaces(db, actor.user.id, actor.session.tenant_id)
    current = next(tenant for tenant in tenants if tenant.id == str(actor.session.tenant_id))
    from janus_api.billing import service as billing
    from janus_api.crm.crm_workspace import list_crms_brief

    crm_rows = await list_crms_brief(db, actor.session.tenant_id)
    crms = [
        schemas.CrmBrief(id=c.id, name=c.name, slug=c.slug, isDefault=c.isDefault) for c in crm_rows
    ]
    return schemas.Me(
        user=user_out(actor.user),
        tenant=current,
        role=actor.role,
        permissions=actor.permissions,
        tenants=tenants,
        crms=crms,
        twoStep=schemas.TwoStepState(
            enabled=actor.user.totp_enabled_at is not None,
            required=await two_step.requires(db, actor.session.tenant_id),
        ),
        locked=await billing.locked(db, actor.session.tenant_id),
    )


async def update_profile(
    db: AsyncSession, actor: Actor, data: schemas.ProfileUpdate, ip: str
) -> schemas.UserOut:
    user = await active_user(db, actor.user.id, lock=True)
    for key, value in data.model_dump(exclude_unset=True).items():
        if value is None and key not in {"phone", "avatar_url", "bio", "title", "status_text"}:
            raise ApiError("validation_error", f"{key} cannot be null.", 422)
        setattr(user, key, str(value) if value is not None else None)
    record(db, "auth.profile_updated", user_id=user.id, tenant_id=actor.session.tenant_id, ip=ip)
    return user_out(user)


async def avatar(db: AsyncSession, actor: Actor, data: bytes, ip: str) -> schemas.UserOut:
    user = await active_user(db, actor.user.id, lock=True)
    user.avatar_url = await storage.upload_avatar(user.id, data)
    record(db, "auth.avatar_updated", user_id=user.id, tenant_id=actor.session.tenant_id, ip=ip)
    return user_out(user)


async def change_password(
    db: AsyncSession, actor: Actor, data: schemas.ChangePassword, ip: str
) -> schemas.Message:
    user = await active_user(db, actor.user.id, lock=True)
    if not await verify_password(user.password_hash, data.current_password):
        raise ApiError("invalid_password", "Current password is incorrect.", 400)
    user.password_hash = await hash_password(data.new_password)
    await invalidate_email_tokens(db, user.id)
    await revoke_sessions(db, user.id, except_id=actor.session.id)
    record(db, "auth.password_changed", user_id=user.id, tenant_id=actor.session.tenant_id, ip=ip)
    return schemas.Message(message="Password changed. Other sessions revoked.")


async def change_email(
    db: AsyncSession, actor: Actor, data: schemas.ChangeEmail, ip: str
) -> schemas.Message:
    user = await active_user(db, actor.user.id, lock=True)
    if not await verify_password(user.password_hash, data.password):
        raise ApiError("invalid_password", "Password is incorrect.", 400)
    address = str(data.new_email).casefold()
    await email_lock(db, address)
    if await db.scalar(select(User.id).where(User.email == address)):
        raise ApiError("email_unavailable", "That email address cannot be used.", 409)
    await db.execute(
        update(EmailChange)
        .where(EmailChange.user_id == user.id, EmailChange.used_at.is_(None))
        .values(used_at=now())
    )
    token = random_token()
    db.add(
        EmailChange(
            user_id=user.id,
            new_email=address,
            token_hash=digest(token),
            expires_at=now() + timedelta(minutes=30),
        )
    )
    await db.flush()
    await email.send_token(address, "change-email", token)
    record(
        db, "auth.email_change_requested", user_id=user.id, tenant_id=actor.session.tenant_id, ip=ip
    )
    return schemas.Message(message="Verification sent to your new email address.")


async def switch_tenant(
    db: AsyncSession, actor: Actor, tenant_id: int, ip: str, device: str
) -> schemas.TokenPair:
    if actor.session.via == "sso" and tenant_id != actor.session.tenant_id:
        # The identity provider vouches for this person in its own company only.
        raise reach.reauth_required()
    user = await active_user(db, actor.user.id, lock=True)
    await set_context(db, user_id=user.id, tenant_id=tenant_id)
    await org.membership(db, user.id, tenant_id)
    # A single sign-on is the company's own: another company that requires one asks for its own.
    same = actor.session.via == "sso" and tenant_id == actor.session.tenant_id
    pair = await issue_session(db, user, tenant_id, ip, device, via="sso" if same else "switch")
    # Only once the new company has let the person in: a refusal that is recorded (and so
    # committed) leaves them signed in where they were.
    actor.session.revoked_at = now()
    record(db, "auth.tenant_switched", user_id=user.id, tenant_id=tenant_id, ip=ip)
    return pair


async def delete_account(db: AsyncSession, actor: Actor, password: str, ip: str) -> schemas.Message:
    user = await active_user(db, actor.user.id, lock=True)
    if not await verify_password(user.password_hash, password):
        raise ApiError("invalid_password", "Password is incorrect.")
    await org.disable_memberships_for_deletion(db, user.id)
    await revoke_sessions(db, user.id)
    await invalidate_email_tokens(db, user.id)
    user.deleted_at = now()
    record(db, "auth.account_deleted", user_id=user.id, ip=ip)
    return schemas.Message(message="Account deleted.")


async def invitation_details(db: AsyncSession, token: str) -> InvitationOut:
    invite = await org.find_invitation(db, token)
    tenant_name, role_name = await org.invitation_labels(db, invite)
    inviter = await db.get(User, invite.inviter_id)
    return InvitationOut(
        tenant=tenant_name,
        role=role_name,
        inviter=inviter.name if inviter else "Workspace administrator",
    )


async def accept_invitation(
    db: AsyncSession,
    token: str,
    data: schemas.AcceptInvitation,
    access: str | None,
    ip: str,
    device: str,
) -> schemas.TokenPair:
    actor = await authenticate(db, access) if access else None
    invite = await org.find_invitation(db, token, lock=True)
    await email_lock(db, invite.email)
    existing = await db.scalar(select(User).where(User.email == invite.email))
    if existing:
        if not actor or actor.user.id != existing.id:
            raise ApiError("sign_in_required", "Sign in with the invited email to accept.", 401)
        user = await active_user(db, existing.id, lock=True)
    else:
        if actor:
            raise ApiError("email_mismatch", "Sign out to create the invited account.", 403)
        if not data.name or not data.password:
            raise ApiError(
                "validation_error", "Name and password are required for a new account.", 422
            )
        user = await create_user(db, data.name, invite.email, data.password, verified=True)
    user.email_verified_at = user.email_verified_at or now()
    await org.accept_membership(db, invite, user.id)
    # Invitations sent with this one, to the other companies of a Portfolio share, are accepted too.
    await org.accept_siblings(db, token, invite, user.id)
    pair = await issue_session(db, user, invite.tenant_id, ip, device, via="invitation")
    record(db, "auth.invitation_accepted", user_id=user.id, tenant_id=invite.tenant_id, ip=ip)
    return pair


async def user_directory(db: AsyncSession, user_ids: list[int]) -> dict[int, schemas.UserOut]:
    users = (await db.scalars(select(User).where(User.id.in_(user_ids)))).all()
    return {user.id: user_out(user) for user in users}


async def user_id_for_email(db: AsyncSession, address: str) -> int | None:
    user_id = await db.scalar(select(User.id).where(User.email == address))
    return int(user_id) if user_id is not None else None


async def account_is_active(db: AsyncSession, user_id: int) -> bool:
    return (
        await db.scalar(select(User.id).where(User.id == user_id, User.deleted_at.is_(None)))
        is not None
    )
