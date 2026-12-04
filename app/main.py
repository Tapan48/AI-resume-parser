"""Application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import health, matches, resumes
from app.core.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.limits import MULTIPART_OVERHEAD_BYTES, MaxBodySizeMiddleware
from app.core.logging import RequestContextMiddleware, configure_logging
from app.db.session import Database
from app.schemas.common import ErrorResponse
from app.services.llm_client import AnthropicLLMClient

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database(settings)
        app.state.llm = AnthropicLLMClient(settings)
        try:
            yield
        finally:
            await app.state.llm.close()
            await app.state.db.dispose()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Upload PDF resumes, extract structured data with an LLM, and match them "
        "against job descriptions.",
        lifespan=lifespan,
        responses={500: {"model": ErrorResponse, "description": "Unexpected server error"}},
    )
    app.state.settings = settings
    # Middleware added last runs first: request context wraps everything, then CORS, then
    # the body-size guard.
    app.add_middleware(
        MaxBodySizeMiddleware,
        max_body_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    )
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    api = APIRouter(prefix=API_PREFIX)
    api.include_router(health.router)
    api.include_router(resumes.router)
    api.include_router(matches.router)
    app.include_router(api)
    return app


app = create_app()
