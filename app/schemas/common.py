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


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses=` entries documenting the error envelope for the given status codes."""
    descriptions = {
        400: "Bad request",
        401: "Not signed in, or the session expired",
        403: "Not allowed",
        404: "Not found",
        409: "Conflict",
        413: "File too large",
        415: "Unsupported file type",
        422: "Validation or processing error",
        429: "Too many requests",
        502: "Invalid response from the AI service",
        503: "AI service unavailable",
    }
    return {
        code: {"model": ErrorResponse, "description": descriptions.get(code, "Error")}
        for code in status_codes
    }
