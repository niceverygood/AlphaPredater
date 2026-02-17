"""
SQLAlchemy 2.0 async engine and session setup.
Supabase 및 로컬 PostgreSQL 모두 지원.
"""

from __future__ import annotations

import ssl
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from config.settings import get_settings

# Global engine and session maker
_engine = None
_async_session_factory = None


class Base(DeclarativeBase):
    """Base class for all ORM models."""
    pass


def _get_engine_kwargs(database_url: str) -> dict:
    """Supabase 등 원격 DB는 SSL 필수."""
    kwargs = dict(
        echo=False,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
    )
    if "supabase.co" in database_url or "pooler.supabase.com" in database_url:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        connect_args = {"ssl": ssl_ctx}
        if ":6543" in database_url:
            connect_args["statement_cache_size"] = 0
        kwargs["connect_args"] = connect_args
    return kwargs


async def init_db() -> bool:
    """Initialize database: create engine, session factory, and tables."""
    global _engine, _async_session_factory

    import logging
    _log = logging.getLogger("db.base")

    settings = get_settings()
    database_url = settings.database.database_url

    if "YOUR_PASSWORD" in (database_url or ""):
        _log.warning(
            "DATABASE_URL에 YOUR_PASSWORD가 있습니다. "
            "Supabase Dashboard → Settings → Database에서 비밀번호를 확인하고 .env를 수정하세요."
        )
        return False

    try:
        _engine = create_async_engine(
            database_url,
            **_get_engine_kwargs(database_url),
        )

        _async_session_factory = async_sessionmaker(
            bind=_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

        # Create all tables (import models to register with Base.metadata)
        from db import models  # noqa: F401
        async with _engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception as e:
        _engine = None
        _async_session_factory = None
        _log.warning(
            "PostgreSQL 초기화 실패 (DB 없이 계속 실행): %s. "
            "포지션/거래 이력 저장이 비활성화됩니다. "
            "PostgreSQL 실행 후: CREATE USER alpha WITH PASSWORD 'alpha_secret'; "
            "CREATE DATABASE alpha_predator OWNER alpha;",
            e,
        )
        return False
    return True


async def close_db() -> None:
    """Dispose of the database engine."""
    global _engine
    if _engine:
        await _engine.dispose()
        _engine = None


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Async generator that yields a database session."""
    if not _async_session_factory:
        raise RuntimeError("Database not initialized. Call init_db() first.")

    async with _async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
