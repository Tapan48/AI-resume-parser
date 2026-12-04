"""Liveness endpoint."""

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])


class HealthResponse(BaseModel):
    status: str


@router.get("", response_model=HealthResponse, summary="Liveness check")
async def health() -> HealthResponse:
    """Returns 200 while the process is up. Does not check dependencies."""
    return HealthResponse(status="ok")
