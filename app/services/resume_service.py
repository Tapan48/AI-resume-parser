"""Resume use cases: upload → validate → extract → parse → store, plus read/delete/reparse.

Transactions are committed before the LLM call, so no database transaction stays open while
waiting on the AI service.
"""

import logging
import uuid

from fastapi import UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import LLMError, ResumeNotFoundError
from app.db.models import Resume
from app.repositories.resume_repo import ResumeRepository
from app.services.pdf_extractor import PdfExtractor, read_upload, safe_filename, validate_pdf_type
from app.services.resume_parser import ResumeParser

logger = logging.getLogger(__name__)


class ResumeService:
    def __init__(
        self, session: AsyncSession, parser: ResumeParser, settings: Settings, owner_id: uuid.UUID
    ) -> None:
        self.session = session
        self.repo = ResumeRepository(session, owner_id)
        self.parser = parser
        self.settings = settings
        self.extractor = PdfExtractor(
            max_pages=settings.max_pdf_pages,
            min_text_chars=settings.min_text_chars,
            max_text_chars=settings.max_text_chars,
        )

    async def upload(self, file: UploadFile) -> tuple[Resume, bool]:
        """Returns (resume, created). The same user's identical, already-parsed file is returned."""
        data = await read_upload(file, self.settings.max_upload_bytes)
        validate_pdf_type(file.content_type, data)
        document = await run_in_threadpool(self.extractor.extract, data)

        existing = await self.repo.get_parsed_by_sha256(document.sha256)
        if existing is not None:
            logger.info("resume_dedupe_hit", extra={"resume_id": str(existing.id)})
            return existing, False

        resume = await self.repo.create(
            original_filename=safe_filename(file.filename),
            file_sha256=document.sha256,
            file_size_bytes=document.size_bytes,
            page_count=document.page_count,
            raw_text=document.text,
        )
        await self.session.commit()
        await self._parse(resume)
        return resume, True

    async def reparse(self, resume_id: uuid.UUID) -> Resume:
        resume = await self.get(resume_id)
        await self._parse(resume)
        return resume

    async def get(self, resume_id: uuid.UUID) -> Resume:
        resume = await self.repo.get(resume_id)
        if resume is None:
            raise ResumeNotFoundError(details={"resume_id": str(resume_id)})
        return resume

    async def list(self, *, limit: int, offset: int) -> tuple[list[Resume], int]:
        return await self.repo.list_paginated(limit=limit, offset=offset)

    async def delete(self, resume_id: uuid.UUID) -> None:
        await self.repo.delete(await self.get(resume_id))
        await self.session.commit()

    async def _parse(self, resume: Resume) -> None:
        """Run the LLM; record success or failure on the resume. LLM errors are re-raised."""
        try:
            parsed = await self.parser.parse(resume.raw_text)
        except LLMError as exc:
            await self.repo.mark_failed(resume, error_code=exc.code, error_message=exc.message)
            await self.session.commit()
            exc.details["resume_id"] = str(resume.id)  # so the client can retry via /reparse
            raise
        await self.repo.mark_parsed(
            resume,
            parsed_data=parsed.model_dump(mode="json"),
            llm_model=self.parser.model,
            prompt_version=self.parser.prompt_version,
        )
        await self.session.commit()
