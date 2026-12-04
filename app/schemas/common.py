"""Schemas shared across the API."""

from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str = Field(examples=["INVALID_PDF"])
    message: str = Field(examples=["The file is not a readable PDF."])
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """The envelope every error response uses."""

    error: ErrorDetail
    request_id: str | None = None
