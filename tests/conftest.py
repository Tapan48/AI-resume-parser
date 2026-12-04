"""Shared test fixtures.

Tests run against a real PostgreSQL database (TEST_DATABASE_URL, default: local
`resume_parser_test`). Tables are created once per session and truncated after every test.

`client` is signed in as `user`; `anon_client` is not signed in; `admin_client` is the owner.
Emails go to `fake_mailer`, and retries don't wait.
"""

import os
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.deps import get_llm_client, get_mailer
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.db import models  # noqa: F401  (registers models)
from app.db.base import Base
from app.db.models import User
from app.main import create_app
from app.services import access_emails
from tests.fakes import FakeLLMClient, FakeMailer

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql+asyncpg://localhost:5432/resume_parser_test"
)
TEST_PASSWORD = "correct-horse-battery"
_TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)  # hashing is slow; do it once
OWNER_EMAIL = "owner@example.com"


@pytest.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean_tables(engine: AsyncEngine) -> AsyncIterator[None]:
    yield
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE match_analyses, resumes, access_emails, access_requests, users CASCADE")
        )


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # never pick up real SMTP or API credentials from .env
        environment="test",
        log_level="WARNING",
        database_url=TEST_DATABASE_URL,
        anthropic_api_key=None,
        openai_api_key=None,
        registration_mode="approval",
        smtp_username="sender@example.com",
        smtp_password="not-a-real-password",
        access_notification_email=OWNER_EMAIL,
        public_app_url="https://resume.example.com",
    )


@pytest.fixture
def fake_llm() -> FakeLLMClient:
    return FakeLLMClient()


@pytest.fixture
def fake_mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture(autouse=True)
def _no_email_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(access_emails, "RETRY_DELAYS_SECONDS", (0, 0))


@pytest.fixture
async def app(
    settings: Settings, fake_llm: FakeLLMClient, fake_mailer: FakeMailer
) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    app.dependency_overrides[get_mailer] = lambda: fake_mailer
    async with app.router.lifespan_context(app):
        yield app


async def make_user(session: AsyncSession, email: str, *, is_admin: bool = False) -> User:
    """A user whose password is TEST_PASSWORD."""
    user = User(email=email, password_hash=_TEST_PASSWORD_HASH, is_admin=is_admin)
    session.add(user)
    await session.commit()
    return user


def auth_headers(user: User, settings: Settings) -> dict[str, str]:
    token, _ = create_access_token(user.id, settings)
    return {"Authorization": f"Bearer {token}"}


def make_client(app: FastAPI, headers: dict[str, str] | None = None) -> AsyncClient:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    return AsyncClient(transport=transport, base_url="http://test", headers=headers)


@pytest.fixture
async def user(session: AsyncSession) -> User:
    return await make_user(session, "user@example.com")


@pytest.fixture
async def admin(session: AsyncSession) -> User:
    return await make_user(session, OWNER_EMAIL, is_admin=True)


@pytest.fixture
async def client(app: FastAPI, user: User, settings: Settings) -> AsyncIterator[AsyncClient]:
    async with make_client(app, auth_headers(user, settings)) as ac:
        yield ac


@pytest.fixture
async def anon_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with make_client(app) as ac:
        yield ac


@pytest.fixture
async def admin_client(app: FastAPI, admin: User, settings: Settings) -> AsyncIterator[AsyncClient]:
    async with make_client(app, auth_headers(admin, settings)) as ac:
        yield ac
