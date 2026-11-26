"""Postgres connection pool (psycopg 3) with pgvector registered on every connection."""

from __future__ import annotations

import logging
from typing import LiteralString, cast

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection, ProgrammingError
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import SERVICE_DIR, get_settings

log = logging.getLogger(__name__)
_pool: AsyncConnectionPool | None = None


async def _configure(conn: AsyncConnection) -> None:
    """Register pgvector's type on every pooled connection.

    A fresh database (Neon has no init scripts) has no `vector` type yet, and the pool needs a working connection
    before ensure_schema can create it, so the first connection creates the extension itself.
    """
    try:
        await register_vector_async(conn)
    except ProgrammingError:  # "vector type not found in the database"
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await register_vector_async(conn)


async def open_pool() -> AsyncConnectionPool | None:
    """Open the shared pool; returns None (and logs) when the database is unreachable."""
    global _pool
    if _pool is not None:
        return _pool
    pool = AsyncConnectionPool(
        get_settings().database_url,
        min_size=1,
        max_size=10,
        open=False,
        configure=_configure,
        # autocommit + no prepared statements: required by the LangGraph checkpointer and
        # safe behind PgBouncer (Neon's pooled endpoint).
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None},
    )
    try:
        await pool.open(wait=True, timeout=10)
    except Exception:
        log.exception("database unreachable; running without Postgres")
        await pool.close()
        return None
    _pool = pool
    return _pool


def get_pool() -> AsyncConnectionPool | None:
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def ensure_schema(pool: AsyncConnectionPool) -> None:
    """Apply services/api/sql/*.sql (idempotent). Neon has no init scripts, so the API does it."""
    async with pool.connection() as conn:
        for path in sorted((SERVICE_DIR / "sql").glob("*.sql")):
            await conn.execute(cast(LiteralString, path.read_text()))  # trusted, version-controlled SQL files
