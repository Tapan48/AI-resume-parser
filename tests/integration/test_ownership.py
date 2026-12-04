"""Each user sees only their own resumes and matches."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import create_admin
from app.core.config import Settings
from app.core.security import verify_password
from app.db.models import Resume, User
from app.repositories.resume_repo import ResumeRepository
from tests.conftest import auth_headers, make_client, make_user
from tests.fakes import FakeLLMClient, sample_match_output, sample_parsed_resume
from tests.integration.test_matches_api import create_match, parsed_resume_id
from tests.pdf_factory import make_text_pdf


@pytest.fixture
async def other_client(
    app: FastAPI, session: AsyncSession, settings: Settings
) -> AsyncIterator[AsyncClient]:
    other = await make_user(session, "other@example.com")
    async with make_client(app, auth_headers(other, settings)) as ac:
        yield ac


async def test_other_users_cannot_see_or_touch_a_resume(
    client: AsyncClient, other_client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    fake_llm.push(sample_match_output())
    match_id = (await create_match(client, resume_id=resume_id)).json()["id"]

    listing = (await other_client.get("/api/v1/resumes")).json()
    assert (listing["total"], listing["items"]) == (0, [])
    for method, path in [
        ("GET", f"/api/v1/resumes/{resume_id}"),
        ("POST", f"/api/v1/resumes/{resume_id}/reparse"),
        ("DELETE", f"/api/v1/resumes/{resume_id}"),
        ("GET", f"/api/v1/resumes/{resume_id}/matches"),
        ("GET", f"/api/v1/matches/{match_id}"),
    ]:
        # 404, not 403: don't even confirm the id exists.
        assert (await other_client.request(method, path)).status_code == 404, path
    response = await create_match(other_client, resume_id=resume_id)
    assert response.status_code == 404
    assert fake_llm.queue == type(fake_llm.queue)()  # no AI call was made for them

    # The owner still has everything.
    assert (await client.get(f"/api/v1/resumes/{resume_id}")).status_code == 200
    assert (await client.get(f"/api/v1/matches/{match_id}")).status_code == 200


async def test_same_file_is_deduplicated_per_user(
    client: AsyncClient, other_client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    files = {"file": ("jane.pdf", make_text_pdf(), "application/pdf")}
    fake_llm.push(sample_parsed_resume(), sample_parsed_resume())

    mine = await client.post("/api/v1/resumes", files=files)
    again = await client.post("/api/v1/resumes", files=files)
    theirs = await other_client.post("/api/v1/resumes", files=files)

    assert (mine.status_code, again.status_code, theirs.status_code) == (201, 200, 201)
    assert again.json()["id"] == mine.json()["id"]
    assert theirs.json()["id"] != mine.json()["id"]


async def test_create_admin_cli_creates_admin_and_claims_old_resumes(
    session: AsyncSession, settings: Settings
) -> None:
    orphan = await ResumeRepository(session, None).create(
        original_filename="old.pdf",
        file_sha256="c" * 64,
        file_size_bytes=10,
        page_count=1,
        raw_text="uploaded before accounts existed",
    )
    await session.commit()

    await create_admin("Owner@Example.com", "first-password", settings)
    admin = await session.scalar(select(User).where(User.email == "owner@example.com"))
    assert admin is not None and admin.is_admin
    assert verify_password("first-password", admin.password_hash)
    await session.refresh(orphan)
    assert orphan.owner_id == admin.id

    # Running it again promotes and resets the password, without a second account.
    await create_admin("owner@example.com", "second-password", settings)
    session.expire_all()
    users = list((await session.scalars(select(User))).all())
    assert len(users) == 1
    assert verify_password("second-password", users[0].password_hash)


async def test_deleting_a_user_deletes_their_resumes(
    client: AsyncClient, session: AsyncSession, user: User, fake_llm: FakeLLMClient
) -> None:
    await parsed_resume_id(client, fake_llm)
    await session.delete(user)
    await session.commit()
    assert (await session.scalars(select(Resume))).all() == []
