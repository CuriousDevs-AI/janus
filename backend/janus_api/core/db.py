from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy import BigInteger, Identity, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError


class Base(DeclarativeBase):
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)


def _sessions(pool: int, overflow: int) -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(
        get_settings().database_url,
        pool_pre_ping=True,
        pool_size=pool,
        max_overflow=overflow,
    )
    return async_sessionmaker(engine, expire_on_commit=False)


@lru_cache
def session_factory() -> async_sessionmaker[AsyncSession]:
    development = get_settings().environment == "development"
    return _sessions(5, 5) if development else _sessions(20, 10)


@lru_cache
def side_session_factory() -> async_sessionmaker[AsyncSession]:
    """Read-only sessions a request opens beside its own (the Portfolio reads companies in
    parallel). They come from a pool of their own: a request already holds a connection from the
    main pool, and if it waited for a second one there, a burst of requests that each hold one
    would leave none for any of them, and everyone would wait for the pool timeout."""
    development = get_settings().environment == "development"
    return _sessions(5, 5) if development else _sessions(10, 10)


async def transaction() -> AsyncIterator[AsyncSession]:
    async with session_factory()() as db:
        try:
            yield db
            await db.commit()
        except ApiError as error:
            # Failed logins must keep their lockout counter and audit event.
            if error.commit:
                await db.commit()
            else:
                await db.rollback()
            raise
        except BaseException:
            await db.rollback()
            raise


async def check_database_role() -> None:
    if get_settings().environment == "development":
        return
    async with session_factory()() as db:
        elevated = await db.scalar(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        if elevated:
            raise RuntimeError("The API database role must not be superuser or BYPASSRLS")
