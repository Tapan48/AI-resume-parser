"""Application error hierarchy and the handlers that turn errors into a consistent JSON envelope.

Every error response looks like:
    {"error": {"code": "...", "message": "...", "details": {...}}, "request_id": "..."}
"""

import logging
from typing import Any, ClassVar

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_request_id

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base class for all expected, client-facing errors."""

    code: ClassVar[str] = "INTERNAL_ERROR"
    status_code: ClassVar[int] = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_message: ClassVar[str] = "An unexpected error occurred."
    headers: ClassVar[dict[str, str] | None] = None

    def __init__(self, message: str | None = None, details: dict[str, Any] | None = None) -> None:
        self.message = message or self.default_message
        self.details = details or {}
        super().__init__(self.message)


# --- Upload / PDF errors -------------------------------------------------------------------


class EmptyFileError(AppError):
    code = "EMPTY_FILE"
    status_code = status.HTTP_400_BAD_REQUEST
    default_message = "The uploaded file is empty."


class UnsupportedFileTypeError(AppError):
    code = "UNSUPPORTED_FILE_TYPE"
    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    default_message = "Only PDF files are supported."


class FileTooLargeError(AppError):
    code = "FILE_TOO_LARGE"
    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    default_message = "The uploaded file is too large."


class InvalidPdfError(AppError):
    code = "INVALID_PDF"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "The file is not a readable PDF."


class EncryptedPdfError(AppError):
    code = "ENCRYPTED_PDF"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "Password-protected PDFs are not supported."


class TooManyPagesError(AppError):
    code = "TOO_MANY_PAGES"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "The PDF has too many pages."


class TextTooLongError(AppError):
    code = "TEXT_TOO_LONG"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "The PDF contains more text than a resume is expected to have."


class NoExtractableTextError(AppError):
    code = "NO_EXTRACTABLE_TEXT"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = (
        "Not enough text could be extracted from the PDF. Scanned (image-only) PDFs are not "
        "supported."
    )


class InvalidJobDescriptionError(AppError):
    code = "INVALID_JOB_DESCRIPTION"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "The job description is too short or too long."


# --- Resource errors -----------------------------------------------------------------------


class ResumeNotFoundError(AppError):
    code = "RESUME_NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    default_message = "Resume not found."


class MatchNotFoundError(AppError):
    code = "MATCH_NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    default_message = "Match analysis not found."


class ResumeNotParsedError(AppError):
    code = "RESUME_NOT_PARSED"
    status_code = status.HTTP_409_CONFLICT
    default_message = "The resume has not been parsed successfully yet."


# --- Accounts and access -------------------------------------------------------------------


class NotAuthenticatedError(AppError):
    code = "NOT_AUTHENTICATED"
    status_code = status.HTTP_401_UNAUTHORIZED
    default_message = "Sign in to continue."
    headers: ClassVar[dict[str, str] | None] = {"WWW-Authenticate": "Bearer"}


class InvalidCredentialsError(AppError):
    code = "INVALID_CREDENTIALS"
    status_code = status.HTTP_401_UNAUTHORIZED
    default_message = "Incorrect email or password."


class AdminRequiredError(AppError):
    code = "ADMIN_REQUIRED"
    status_code = status.HTTP_403_FORBIDDEN
    default_message = "Administrator access required."


class RegistrationClosedError(AppError):
    code = "REGISTRATION_CLOSED"
    status_code = status.HTTP_403_FORBIDDEN
    default_message = "New accounts can't be created right now."


class InvalidInvitationError(AppError):
    code = "INVALID_INVITATION"
    status_code = status.HTTP_400_BAD_REQUEST
    default_message = (
        "This invitation link is invalid, expired or already used. Please request access again."
    )


class EmailAlreadyRegisteredError(AppError):
    code = "EMAIL_ALREADY_REGISTERED"
    status_code = status.HTTP_409_CONFLICT
    default_message = "An account with this email already exists."


class AccessRequestNotFoundError(AppError):
    code = "ACCESS_REQUEST_NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    default_message = "Access request not found."


class EmailDeliveryNotFoundError(AppError):
    code = "EMAIL_DELIVERY_NOT_FOUND"
    status_code = status.HTTP_404_NOT_FOUND
    default_message = "Email delivery not found."


class AccessRequestConflictError(AppError):
    code = "ACCESS_REQUEST_CONFLICT"
    status_code = status.HTTP_409_CONFLICT
    default_message = "This access request can't be changed in its current state."


class RateLimitedError(AppError):
    code = "RATE_LIMITED"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    default_message = "Too many requests. Please try again later."


# --- LLM errors ----------------------------------------------------------------------------


class LLMError(AppError):
    """Base class for failures talking to, or understanding, the LLM."""


class LLMUnavailableError(LLMError):
    code = "LLM_UNAVAILABLE"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_message = "The AI service is temporarily unavailable. Please try again later."


class LLMInvalidResponseError(LLMError):
    code = "LLM_INVALID_RESPONSE"
    status_code = status.HTTP_502_BAD_GATEWAY
    default_message = "The AI service returned a response that could not be validated."


class LLMRequestError(LLMError):
    code = "LLM_REQUEST_FAILED"
    status_code = status.HTTP_502_BAD_GATEWAY
    default_message = "The AI service rejected the request."


class LLMRefusalError(LLMError):
    code = "LLM_REFUSAL"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message = "The AI service declined to process this content."


class LLMOutputTruncatedError(LLMError):
    code = "LLM_OUTPUT_TRUNCATED"
    status_code = status.HTTP_502_BAD_GATEWAY
    default_message = "The AI response was cut off before it was complete."


# --- Handlers ------------------------------------------------------------------------------


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "error": {"code": code, "message": message, "details": details or {}},
        "request_id": get_request_id(),
    }


async def app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    log = logger.error if exc.status_code >= 500 else logger.info
    log("app_error", extra={"error_code": exc.code, "status_code": exc.status_code})
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(exc.code, exc.message, exc.details),
        headers=exc.headers,
    )


async def validation_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=jsonable_encoder(
            error_body("VALIDATION_ERROR", "The request is invalid.", {"errors": errors})
        ),
    )


def is_page_navigation(request: Request) -> bool:
    """A browser opening a page (not an API call or a static asset)."""
    path = request.url.path
    return (
        request.method in ("GET", "HEAD")
        and not path.startswith(("/api/", "/static/"))
        and "text/html" in request.headers.get("accept", "")
    )


async def http_error_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    # Shared links often pick up a stray character (`/]`, `/)`) when copied from formatted
    # text; send browsers to the app instead of a JSON error. Browsers keep the URL fragment
    # (e.g. `#invite=...`) across the redirect.
    if exc.status_code == status.HTTP_404_NOT_FOUND and is_page_navigation(request):
        return RedirectResponse("/", status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(code, str(exc.detail)),
        headers=getattr(exc, "headers", None),
    )


async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled_error", exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=error_body(AppError.code, AppError.default_message),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
