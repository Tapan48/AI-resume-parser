import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Resume, ResumeStatus
from app.repositories.match_repo import MatchRepository
from app.repositories.resume_repo import ResumeRepository


async def _make_resume(repo: ResumeRepository, sha: str = "a" * 64, name: str = "cv.pdf") -> Resume:
    return await repo.create(
        original_filename=name,
        file_sha256=sha,
        file_size_bytes=1234,
        page_count=1,
        raw_text="Jane Doe, Python developer",
    )


async def test_create_and_get_resume(session: AsyncSession) -> None:
    repo = ResumeRepository(session, None)
    resume = await _make_resume(repo)
    await session.commit()

    fetched = await repo.get(resume.id)
    assert fetched is not None
    assert fetched.status == ResumeStatus.PENDING
    assert fetched.created_at is not None
    assert await repo.get(uuid.uuid4()) is None


async def test_mark_parsed_and_failed(session: AsyncSession) -> None:
    repo = ResumeRepository(session, None)
    resume = await _make_resume(repo)

    await repo.mark_failed(resume, error_code="LLM_UNAVAILABLE", error_message="down")
    assert resume.status == ResumeStatus.FAILED
    assert resume.error_code == "LLM_UNAVAILABLE"

    await repo.mark_parsed(
        resume, parsed_data={"skills": []}, llm_model="m", prompt_version="resume-v1"
    )
    await session.commit()
    assert resume.status == ResumeStatus.PARSED
    assert resume.error_code is None
    assert resume.parsed_data == {"skills": []}


async def test_get_parsed_by_sha256_ignores_unparsed(session: AsyncSession) -> None:
    repo = ResumeRepository(session, None)
    pending = await _make_resume(repo, sha="b" * 64)
    assert await repo.get_parsed_by_sha256("b" * 64) is None

    await repo.mark_parsed(pending, parsed_data={}, llm_model="m", prompt_version="v")
    found = await repo.get_parsed_by_sha256("b" * 64)
    assert found is not None and found.id == pending.id


async def test_list_paginated(session: AsyncSession) -> None:
    repo = ResumeRepository(session, None)
    for i in range(3):
        await _make_resume(repo, sha=str(i) * 64, name=f"{i}.pdf")
    await session.commit()

    items, total = await repo.list_paginated(limit=2, offset=0)
    assert total == 3
    assert len(items) == 2
    items, _ = await repo.list_paginated(limit=2, offset=2)
    assert len(items) == 1


async def test_matches_cascade_on_resume_delete(session: AsyncSession) -> None:
    resumes = ResumeRepository(session, None)
    matches = MatchRepository(session, None)
    resume = await _make_resume(resumes)
    match = await matches.create(
        resume_id=resume.id,
        job_title="Backend Engineer",
        job_description="Python",
        result={"explanation": "ok"},
        match_score=80,
        llm_model="m",
        prompt_version="match-v1",
    )
    await session.commit()

    items, total = await matches.list_for_resume(resume.id, limit=10, offset=0)
    assert total == 1 and items[0].id == match.id

    await resumes.delete(resume)
    await session.commit()
    session.expunge_all()
    assert await matches.get(match.id) is None


async def test_match_score_constraint(session: AsyncSession) -> None:
    resume = await _make_resume(ResumeRepository(session, None))
    with pytest.raises(IntegrityError):
        await MatchRepository(session, None).create(
            resume_id=resume.id,
            job_title=None,
            job_description="x",
            result={},
            match_score=150,
            llm_model="m",
            prompt_version="v",
        )
