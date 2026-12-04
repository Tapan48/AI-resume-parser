"""FastAPI dependencies. Tests override `get_llm_client` with a fake."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.session import get_session
from app.services.job_matcher import JobMatcher
from app.services.llm_client import LLMClient
from app.services.match_service import MatchService
from app.services.resume_parser import ResumeParser
from app.services.resume_service import ResumeService


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_llm_client(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
LLMDep = Annotated[LLMClient, Depends(get_llm_client)]


def get_resume_service(session: SessionDep, llm: LLMDep, settings: SettingsDep) -> ResumeService:
    return ResumeService(session, ResumeParser(llm), settings)


ResumeServiceDep = Annotated[ResumeService, Depends(get_resume_service)]


def get_match_service(session: SessionDep, llm: LLMDep, settings: SettingsDep) -> MatchService:
    return MatchService(session, JobMatcher(llm), settings)


MatchServiceDep = Annotated[MatchService, Depends(get_match_service)]
