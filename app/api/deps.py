"""FastAPI dependencies. Tests override `get_llm_client` and `get_mailer` with fakes."""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AdminRequiredError, NotAuthenticatedError
from app.core.security import decode_access_token
from app.db.models import User
from app.db.session import get_session
from app.services.job_matcher import JobMatcher
from app.services.llm_client import LLMClient
from app.services.mailer import Mailer
from app.services.match_service import MatchService
from app.services.resume_parser import ResumeParser
from app.services.resume_service import ResumeService


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_llm_client(request: Request) -> LLMClient:
    llm: LLMClient = request.app.state.llm
    return llm


def get_mailer(request: Request) -> Mailer:
    mailer: Mailer = request.app.state.mailer
    return mailer


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
LLMDep = Annotated[LLMClient, Depends(get_llm_client)]
MailerDep = Annotated[Mailer, Depends(get_mailer)]

# auto_error=False so a missing token gets our JSON error envelope, not FastAPI's default.
bearer_scheme = HTTPBearer(auto_error=False, description="The `access_token` from /auth/login.")


async def get_current_user(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    if credentials is None:
        raise NotAuthenticatedError()
    user = await session.get(User, decode_access_token(credentials.credentials, settings))
    if user is None:  # deleted since the token was issued
        raise NotAuthenticatedError("Your session has expired. Please sign in again.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_admin(user: CurrentUser) -> User:
    if not user.is_admin:
        raise AdminRequiredError()
    return user


AdminUser = Annotated[User, Depends(get_admin)]


def get_resume_service(
    session: SessionDep, llm: LLMDep, settings: SettingsDep, user: CurrentUser
) -> ResumeService:
    return ResumeService(session, ResumeParser(llm), settings, owner_id=user.id)


ResumeServiceDep = Annotated[ResumeService, Depends(get_resume_service)]


def get_match_service(
    session: SessionDep, llm: LLMDep, settings: SettingsDep, user: CurrentUser
) -> MatchService:
    return MatchService(session, JobMatcher(llm), settings, owner_id=user.id)


MatchServiceDep = Annotated[MatchService, Depends(get_match_service)]
