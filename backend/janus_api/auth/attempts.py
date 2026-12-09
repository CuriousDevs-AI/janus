"""Wrong passwords and two-step codes, counted per account and address.

From one address, five wrong tries within 15 minutes lock that address out of the account for 15
minutes. Across every address, an account that has had many wrong tries in the last 15 minutes
takes one try every 30 seconds after the last wrong one, so guesses spread over many addresses stay
slow. Its owner still gets in: an address the account has signed in from before is not spaced, and
Forgot password clears every count (auth/service.py). Both limits apply to addresses with no
account too, so neither tells anyone whether an account exists.
"""

from datetime import timedelta

from sqlalchemy import func, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import LoginAttempt, Session, User
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now

PER_ADDRESS = 5
LOCKED_FOR = timedelta(minutes=15)
PER_ACCOUNT = 20
SPACING = timedelta(seconds=30)


async def for_address(db: AsyncSession, address: str, ip: str) -> LoginAttempt:
    """This address's count for the account, taken under a lock for the pair."""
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
        attempt = LoginAttempt(email_hash=digest(address), ip=ip, failed_count=0, failed_at=[])
        db.add(attempt)
    return attempt


async def check(db: AsyncSession, address: str, attempt: LoginAttempt, what: str) -> None:
    """Refuses (429) before the password or code is even checked while this address is locked
    out of the account, or the account is taking one try at a time. `what`: "passwords" or
    "codes", for the message."""
    if attempt.locked_until is not None and attempt.locked_until > now():
        raise ApiError(
            "too_many_attempts",
            f"Too many wrong {what} from here. Wait 15 minutes, or reset your password with"
            " Forgot password.",
            429,
        )
    since = now() - LOCKED_FOR
    tried = func.unnest(LoginAttempt.failed_at).table_valued("at").render_derived().lateral()
    total, last = (
        await db.execute(
            # Only the wrong tries of the window; an address's new or just-cleared row has none.
            select(func.count(), func.max(LoginAttempt.updated_at))
            .select_from(LoginAttempt)
            .join(tried, true())
            .where(
                LoginAttempt.email_hash == digest(address),
                LoginAttempt.updated_at > since,
                tried.c.at > since,
            )
        )
    ).one()
    if total < PER_ACCOUNT or last is None or last <= now() - SPACING:
        return
    if await _signed_in_from(db, address, attempt.ip):
        return
    raise ApiError(
        "too_many_attempts",
        f"This account has had many wrong {what} lately, so it takes one try every 30"
        " seconds. Wait a moment and try again, or reset your password with Forgot password.",
        429,
    )


async def _signed_in_from(db: AsyncSession, address: str, ip: str) -> bool:
    """Whether the account has signed in from this address before (sessions are the person's
    own rows: the caller has set them as the user)."""
    return (
        await db.scalar(
            select(Session.id)
            .join(User, User.id == Session.user_id)
            .where(User.email == address, Session.ip == ip)
            .limit(1)
        )
    ) is not None


def failed(attempt: LoginAttempt) -> None:
    """One more wrong try from this address; the fifth within 15 minutes locks it out for 15
    minutes. Tries from before the window are dropped, so the row holds at most a few."""
    at = now()
    since = at - LOCKED_FOR
    # `updated_at` is the last wrong try: when it is older than the window, so is every try.
    last = attempt.updated_at
    recent = [t for t in attempt.failed_at or [] if t > since] if last and last > since else []
    attempt.failed_at = [*recent, at]
    attempt.failed_count = len(attempt.failed_at)
    attempt.locked_until = at + LOCKED_FOR if attempt.failed_count >= PER_ADDRESS else None
    attempt.updated_at = at


def cleared(attempt: LoginAttempt) -> None:
    """The right password or code from this address: its wrong tries no longer count."""
    attempt.failed_count, attempt.failed_at, attempt.locked_until = 0, [], None
