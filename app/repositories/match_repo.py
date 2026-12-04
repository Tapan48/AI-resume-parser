"""Data access for match analyses."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MatchAnalysis


class MatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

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
        return await self.session.get(MatchAnalysis, match_id)

    async def list_for_resume(
        self, resume_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[MatchAnalysis], int]:
        where = MatchAnalysis.resume_id == resume_id
        total = await self.session.scalar(select(func.count()).where(where)) or 0
        stmt = (
            select(MatchAnalysis)
            .where(where)
            .order_by(MatchAnalysis.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.scalars(stmt)).all()), total
