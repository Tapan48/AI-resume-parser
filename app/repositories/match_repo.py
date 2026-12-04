"""Data access for match analyses. Scoped like `ResumeRepository`: through the resume's owner."""

import uuid
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MatchAnalysis, Resume


class MatchRepository:
    def __init__(self, session: AsyncSession, owner_id: uuid.UUID | None) -> None:
        self.session = session
        self.owner_id = owner_id

    def _scoped[T: Any](self, stmt: Select[T]) -> Select[T]:
        if self.owner_id is None:
            return stmt
        return stmt.join(Resume, Resume.id == MatchAnalysis.resume_id).where(
            Resume.owner_id == self.owner_id
        )

    async def create(
        self,
        *,
        resume_id: uuid.UUID,
        job_title: str | None,
        job_description: str,
        result: dict[str, Any],
        match_score: int,
        llm_model: str,
        prompt_version: str,
    ) -> MatchAnalysis:
        match = MatchAnalysis(
            resume_id=resume_id,
            job_title=job_title,
            job_description=job_description,
            result=result,
            match_score=match_score,
            llm_model=llm_model,
            prompt_version=prompt_version,
        )
        self.session.add(match)
        await self.session.flush()
        return match

    async def get(self, match_id: uuid.UUID) -> MatchAnalysis | None:
        stmt = self._scoped(select(MatchAnalysis).where(MatchAnalysis.id == match_id))
        return (await self.session.scalars(stmt)).first()

    async def list_for_resume(
        self, resume_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[MatchAnalysis], int]:
        where = MatchAnalysis.resume_id == resume_id
        total = (
            await self.session.scalar(
                self._scoped(select(func.count(MatchAnalysis.id))).where(where)
            )
            or 0
        )
        stmt = (
            self._scoped(select(MatchAnalysis))
            .where(where)
            .order_by(MatchAnalysis.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.scalars(stmt)).all()), total
