"""Data access for resumes. Repositories flush; callers own commit boundaries."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Resume, ResumeStatus


class ResumeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        original_filename: str,
        file_sha256: str,
        file_size_bytes: int,
        page_count: int,
        raw_text: str,
    ) -> Resume:
        resume = Resume(
            original_filename=original_filename,
            file_sha256=file_sha256,
            file_size_bytes=file_size_bytes,
            page_count=page_count,
            raw_text=raw_text,
            status=ResumeStatus.PENDING,
        )
        self.session.add(resume)
        await self.session.flush()
        return resume

    async def get(self, resume_id: uuid.UUID) -> Resume | None:
        return await self.session.get(Resume, resume_id)

    async def get_parsed_by_sha256(self, file_sha256: str) -> Resume | None:
        """Most recent successfully parsed resume with this file hash (for dedupe)."""
        stmt = (
            select(Resume)
            .where(Resume.file_sha256 == file_sha256, Resume.status == ResumeStatus.PARSED)
            .order_by(Resume.created_at.desc())
            .limit(1)
        )
        return (await self.session.scalars(stmt)).first()

    async def list_paginated(self, *, limit: int, offset: int) -> tuple[list[Resume], int]:
        total = await self.session.scalar(select(func.count()).select_from(Resume)) or 0
        stmt = select(Resume).order_by(Resume.created_at.desc()).limit(limit).offset(offset)
        items = list((await self.session.scalars(stmt)).all())
        return items, total

    async def mark_parsed(
        self, resume: Resume, *, parsed_data: dict[str, Any], llm_model: str, prompt_version: str
    ) -> Resume:
        resume.parsed_data = parsed_data
        resume.status = ResumeStatus.PARSED
        resume.error_code = None
        resume.error_message = None
        resume.llm_model = llm_model
        resume.prompt_version = prompt_version
        await self.session.flush()
        return resume

    async def mark_failed(self, resume: Resume, *, error_code: str, error_message: str) -> Resume:
        resume.status = ResumeStatus.FAILED
        resume.error_code = error_code
        resume.error_message = error_message
        await self.session.flush()
        return resume

    async def delete(self, resume: Resume) -> None:
        await self.session.delete(resume)
        await self.session.flush()
