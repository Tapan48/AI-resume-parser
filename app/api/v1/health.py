"""Liveness and readiness endpoints."""

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db.session import Database

router = APIRouter(prefix="/health", tags=["health"])


class HealthResponse(BaseModel):
    status: str


class ReadinessResponse(BaseModel):
    status: str
    database: str


@router.get("", response_model=HealthResponse, summary="Liveness check")
async def health() -> HealthResponse:
    """Returns 200 while the process is up. Does not check dependencies."""
    return HealthResponse(status="ok")


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness check",
    responses={503: {"model": ReadinessResponse, "description": "Database unreachable"}},
)
async def ready(request: Request) -> JSONResponse:
    """Returns 200 when the database is reachable, 503 otherwise."""
    database: Database = request.app.state.db
    ok = await database.ping()
    body = ReadinessResponse(status="ok" if ok else "unavailable", database="ok" if ok else "down")
    return JSONResponse(
        status_code=status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=body.model_dump(),
    )
