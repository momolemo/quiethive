"""Base de test dédiée (créée et migrée à chaque session), coffre en mémoire, données de la démo.

Variables : QH_TEST_ADMIN_URL (rôle propriétaire, base « postgres »), QH_TEST_APP_PASSWORD.
Par défaut : PostgreSQL de développement sur 127.0.0.1:15432 (voir docs/developpement.md).
"""
from __future__ import annotations

import asyncio
import os
import uuid

import psycopg
import pytest

ADMIN = os.environ.get("QH_TEST_ADMIN_URL", "postgresql://quiethive:quiethive@127.0.0.1:15432/postgres")
APP_PW = os.environ.get("QH_TEST_APP_PASSWORD", "quiethive_app")
DB = "quiethive_test"
_host = ADMIN.split("@", 1)[1].rsplit("/", 1)[0]
_owner = ADMIN.split("//", 1)[1].split("@", 1)[0]

os.environ["DATABASE_URL"] = f"postgresql+psycopg://{_owner}@{_host}/{DB}"
os.environ["APP_DATABASE_URL"] = f"postgresql+psycopg://quiethive_app:{APP_PW}@{_host}/{DB}"
os.environ["BAO_FAKE"] = "true"
os.environ["QH_COOKIE_SECURE"] = "false"
os.environ["QH_PUBLIC_URL"] = "http://quiethive.test"     # <collectivité>.quiethive.test, admin.quiethive.test


def _recreer_base() -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {DB}")
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'quiethive_app'").fetchone():
            c.execute(f"CREATE ROLE quiethive_app LOGIN PASSWORD '{APP_PW}' NOSUPERUSER NOBYPASSRLS")


@pytest.fixture(scope="session", autouse=True)
def base():
    _recreer_base()
    from alembic import command
    from alembic.config import Config
    from importlib.resources import files
    cfg = Config()
    cfg.set_main_option("script_location", str(files("quiethive") / "migrations"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(scope="session")
async def demo(base):
    """Les deux collectivités de démonstration, chargées par les services (comme l'interface)."""
    from quiethive import demo as d
    from quiethive.secrets import FakeVault, set_vault
    set_vault(FakeVault("web"))
    await d.charger()
    from quiethive import db as dbm
    from quiethive.models import Tenant
    from sqlalchemy import select
    async with dbm.session() as s:
        return {t.slug: t for t in (await s.scalars(select(Tenant))).all()}


@pytest.fixture
async def ctx_de(demo):
    """Fabrique de contexte : ctx_de("beaulieu", "mme.martin")."""
    from quiethive import db as dbm
    from quiethive.models import Utilisateur
    from quiethive.services.ctx import Ctx
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload
    ouverts = []

    async def fab(slug: str, login: str, **kw) -> Ctx:
        t = demo[slug]
        cm = dbm.session(t.id)
        s = await cm.__aenter__()
        ouverts.append(cm)
        u = await s.scalar(select(Utilisateur).where(Utilisateur.login == login)
                           .options(selectinload(Utilisateur.etablissement), selectinload(Utilisateur.provider)))
        return Ctx(db=s, tenant=t, user=u, **kw)

    yield fab
    for cm in ouverts:
        await cm.__aexit__(None, None, None)
