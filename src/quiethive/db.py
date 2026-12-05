"""Accès base : chaque transaction pose app.tenant_id, la RLS fait le reste."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from .config import settings

_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


@event.listens_for(Session, "after_begin")
def _set_tenant(session: Session, transaction, connection) -> None:
    tid = session.info.get("tenant_id")
    connection.exec_driver_sql(
        "SELECT set_config('app.tenant_id', %(t)s, true), set_config('app.platform', %(p)s, true)",
        {"t": str(tid) if tid else "", "p": "on" if session.info.get("platform") else "off"},
    )


def engine() -> AsyncEngine:
    global _engine, _factory
    if _engine is None:
        _engine = create_async_engine(settings().app_database_url, pool_size=10, max_overflow=10,
                                      pool_pre_ping=True)
        _factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def set_engine(e: AsyncEngine) -> None:
    """Tests : remplacer le moteur."""
    global _engine, _factory
    _engine = e
    _factory = async_sessionmaker(e, expire_on_commit=False)


@asynccontextmanager
async def session(tenant_id: uuid.UUID | None = None, platform: bool = False) -> AsyncIterator[AsyncSession]:
    engine()
    assert _factory is not None
    s = _factory()
    s.info["tenant_id"] = tenant_id
    s.info["platform"] = platform
    try:
        yield s
    except BaseException:
        # Détacher d'abord : le rollback expirerait les objets que la page d'erreur affiche encore (utilisateur…).
        s.expunge_all()
        await s.rollback()
        raise
    finally:
        await s.close()


async def notify(s: AsyncSession, channel: str, payload: str) -> None:
    await s.execute(text("SELECT pg_notify(:c, :p)"), {"c": channel, "p": payload})


def raw_dsn(url: str | None = None) -> str:
    """DSN libpq (pour LISTEN avec psycopg)."""
    u = url or settings().app_database_url
    return u.replace("postgresql+psycopg://", "postgresql://").replace("postgresql+asyncpg://", "postgresql://")
