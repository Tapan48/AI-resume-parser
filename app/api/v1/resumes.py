"""Resume endpoints."""

import uuid

from fastapi import APIRouter, File, Query, Response, UploadFile, status

from app.api.deps import ResumeServiceDep
from app.schemas.common import error_responses
from app.schemas.resume import ResumeDetail, ResumeList, ResumeSummary

router = APIRouter(prefix="/resumes", tags=["resumes"])


@router.post(
    "",
    response_model=ResumeDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and parse a PDF resume",
    responses={
        200: {"model": ResumeDetail, "description": "Identical file already parsed; returned"},
        **error_responses(400, 413, 415, 422, 502, 503),
    },
)
async def upload_resume(
    service: ResumeServiceDep,
    response: Response,
    file: UploadFile = File(description="Resume as a PDF (text-based, not scanned)."),
) -> ResumeDetail:
    """Validates the PDF, extracts its text, and uses the LLM to turn it into structured data.

    If the AI step fails, the resume is saved with status `failed`; the error's
    `details.resume_id` can be passed to `POST /resumes/{id}/reparse` to retry.
    """
    resume, created = await service.upload(file)
    if not created:
        response.status_code = status.HTTP_200_OK
    return ResumeDetail.model_validate(resume)


@router.get("", response_model=ResumeList, summary="List resumes")
async def list_resumes(
    service: ResumeServiceDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ResumeList:
    items, total = await service.list(limit=limit, offset=offset)
    return ResumeList(
        items=[ResumeSummary.model_validate(r) for r in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{resume_id}",
    response_model=ResumeDetail,
    summary="Get a resume with its parsed data",
    responses=error_responses(404),
)
async def get_resume(resume_id: uuid.UUID, service: ResumeServiceDep) -> ResumeDetail:
    return ResumeDetail.model_validate(await service.get(resume_id))


@router.post(
    "/{resume_id}/reparse",
    response_model=ResumeDetail,
    summary="Run AI parsing again on a stored resume",
    responses=error_responses(404, 422, 502, 503),
)
async def reparse_resume(resume_id: uuid.UUID, service: ResumeServiceDep) -> ResumeDetail:
    """Useful after an AI failure, or to re-parse with a newer prompt version."""
    return ResumeDetail.model_validate(await service.reparse(resume_id))


@router.delete(
    "/{resume_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a resume and its match analyses",
    responses=error_responses(404),
)
async def delete_resume(resume_id: uuid.UUID, service: ResumeServiceDep) -> Response:
    await service.delete(resume_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
