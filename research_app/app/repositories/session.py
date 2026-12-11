"""
Async database engine and sessions.

psycopg 3 supports async itself, so DATABASE_URL (postgresql+psycopg://...) is unchanged.
Every database call is awaited, so the event loop stays free while Postgres works.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings

# What services get instead of a session: call it to open one unit of work (e.g. session_scope).
UnitOfWork = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def connect_args(statement_timeout_ms: int) -> dict:
    """Postgres startup options, sent once as each pooled connection opens, so every query on it gets them.
    statement_timeout: Postgres cancels one query running longer (0 = no limit, so nothing is sent)."""
    if statement_timeout_ms <= 0:
        return {}
    return {"options": f"-c statement_timeout={statement_timeout_ms}"}


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    # pool_pre_ping: checks a pooled connection still works before using it
    return create_async_engine(settings.database_url, pool_pre_ping=True,
                               connect_args=connect_args(settings.db_statement_timeout_ms))


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=get_engine(), expire_on_commit=False)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """
    A unit of work: commit if everything succeeds, roll back if anything fails.

        async with session_scope() as session:
            await PaperRepository(session).add(...)
    """
    session = get_session_factory()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()
