"""Statement timeout (10 Dec 2026), on the real Postgres: a pooled connection carries the limit, and Postgres
cancels a query that runs past it. Uses its own short-limit engine, not the app's cached one.
Run: python -m pytest -m integration tests/integration/test_statement_timeout.py"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.repositories.session import connect_args, get_engine

pytestmark = pytest.mark.integration


async def test_postgres_cancels_a_query_past_the_limit_and_the_connection_still_works():
    engine = create_async_engine(get_settings().database_url, connect_args=connect_args(300))
    try:
        async with engine.connect() as conn:
            assert await conn.scalar(text("SHOW statement_timeout")) == "300ms"
            with pytest.raises(OperationalError, match="statement timeout"):
                await conn.execute(text("SELECT pg_sleep(2)"))
            await conn.rollback()                                     # the cancelled query ended its transaction
            assert await conn.scalar(text("SELECT 1")) == 1           # same connection, usable again
    finally:
        await engine.dispose()


async def test_the_app_engine_uses_the_configured_limit():
    engine = get_engine()
    try:
        async with engine.connect() as conn:                          # pg_settings gives the raw value in ms
            ms = await conn.scalar(text("SELECT setting FROM pg_settings WHERE name = 'statement_timeout'"))
        assert int(ms) == max(get_settings().db_statement_timeout_ms, 0)
    finally:
        await engine.dispose()
