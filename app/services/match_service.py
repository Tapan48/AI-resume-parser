"""Match use cases: create an analysis for a parsed resume, fetch and list analyses."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    InvalidJobDescriptionError,
    MatchNotFoundError,
    ResumeNotFoundError,
    ResumeNotParsedError,
)
from app.db.models import MatchAnalysis, ResumeStatus
from app.repositories.match_repo import MatchRepository
from app.repositories.resume_repo import ResumeRepository
from app.schemas.match import MatchCreate
from app.services.job_matcher import JobMatcher


class MatchService:
    def __init__(
        self, session: AsyncSession, matcher: JobMatcher, settings: Settings, owner_id: uuid.UUID
    ) -> None:
        self.session = session
        self.resumes = ResumeRepository(session, owner_id)
        self.matches = MatchRepository(session, owner_id)
        self.matcher = matcher
        self.settings = settings

    async def create(self, request: MatchCreate) -> MatchAnalysis:
        job_description = request.job_description.strip()
        self._validate_job_description(job_description)

        resume = await self.resumes.get(request.resume_id)
        if resume is None:
            raise ResumeNotFoundError(details={"resume_id": str(request.resume_id)})
        if resume.status != ResumeStatus.PARSED or resume.parsed_data is None:
            raise ResumeNotParsedError(details={"status": resume.status.value})
        # End the read transaction before the (slow) LLM call.
        await self.session.commit()

        result = await self.matcher.analyze(
            job_description=job_description,
            resume_text=resume.raw_text,
            parsed_resume=resume.parsed_data,
            job_title=request.job_title,
        )
        match = await self.matches.create(
            resume_id=resume.id,
            job_title=result.job_title,
            job_description=job_description,
            result=result.model_dump(mode="json"),
            match_score=result.score,
            llm_model=self.matcher.model,
            prompt_version=self.matcher.prompt_version,
        )
        await self.session.commit()
        return match

    async def get(self, match_id: uuid.UUID) -> MatchAnalysis:
        match = await self.matches.get(match_id)
        if match is None:
            raise MatchNotFoundError(details={"match_id": str(match_id)})
        return match

    async def list_for_resume(
        self, resume_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[MatchAnalysis], int]:
        if await self.resumes.get(resume_id) is None:
            raise ResumeNotFoundError(details={"resume_id": str(resume_id)})
        return await self.matches.list_for_resume(resume_id, limit=limit, offset=offset)

    def _validate_job_description(self, text: str) -> None:
        low, high = self.settings.jd_min_chars, self.settings.jd_max_chars
        if not low <= len(text) <= high:
            raise InvalidJobDescriptionError(
                details={"chars": len(text), "min_chars": low, "max_chars": high}
            )
