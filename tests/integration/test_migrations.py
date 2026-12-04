"""Migrations apply cleanly to an empty database and match the ORM models exactly."""

import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from tests.conftest import TEST_DATABASE_URL

ROOT = Path(__file__).resolve().parents[2]


def _asyncpg_dsn(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def _admin(sql: str) -> None:
    admin_url = make_url(TEST_DATABASE_URL).set(database="postgres")
    conn = await asyncpg.connect(_asyncpg_dsn(admin_url.render_as_string(hide_password=False)))
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


@pytest.fixture
def fresh_db_url() -> Iterator[str]:
    name = f"resume_parser_migrations_{uuid.uuid4().hex[:8]}"
    asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(TEST_DATABASE_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_upgrade_downgrade_and_no_model_drift(fresh_db_url: str) -> None:
    cfg = _config(fresh_db_url)
    command.upgrade(cfg, "head")
    command.check(cfg)  # raises if the models differ from the migrated schema
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
