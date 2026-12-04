"""Job match endpoints."""

import uuid

from fastapi import APIRouter, Query, status

from app.api.deps import MatchServiceDep
from app.schemas.common import error_responses
from app.schemas.match import MatchCreate, MatchDetail, MatchList, MatchSummary

router = APIRouter(tags=["matches"])


@router.post(
    "/matches",
    response_model=MatchDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Match a parsed resume against a job description",
    responses=error_responses(404, 409, 422, 502, 503),
)
async def create_match(body: MatchCreate, service: MatchServiceDep) -> MatchDetail:
    """Returns matching and missing skills (each backed by verified quotes), relevant
    experience, a short explanation, and a 0-100 score computed from the requirements.
    Qualifications (what the job requires up front) split 80% required / 20% preferred; job
    duties ("what you'll do"), when listed, count for 10% of the score."""
    return MatchDetail.model_validate(await service.create(body))


@router.get(
    "/matches/{match_id}",
    response_model=MatchDetail,
    summary="Get a match analysis",
    responses=error_responses(404),
)
async def get_match(match_id: uuid.UUID, service: MatchServiceDep) -> MatchDetail:
    return MatchDetail.model_validate(await service.get(match_id))


@router.get(
    "/resumes/{resume_id}/matches",
    response_model=MatchList,
    summary="List match analyses for a resume",
    responses=error_responses(404),
)
async def list_matches_for_resume(
    resume_id: uuid.UUID,
    service: MatchServiceDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> MatchList:
    items, total = await service.list_for_resume(resume_id, limit=limit, offset=offset)
    return MatchList(
        items=[MatchSummary.model_validate(m) for m in items],
        total=total,
        limit=limit,
        offset=offset,
    )
