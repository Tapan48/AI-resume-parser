"""Application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1 import admin, auth, health, matches, resumes
from app.core.config import Settings, get_settings
from app.core.errors import register_error_handlers
from app.core.limits import MULTIPART_OVERHEAD_BYTES, MaxBodySizeMiddleware
from app.core.logging import RequestContextMiddleware, configure_logging
from app.db.session import Database
from app.schemas.common import ErrorResponse
from app.services.llm_client import create_llm_client
from app.services.mailer import SmtpMailer

API_PREFIX = "/api/v1"
WEB_DIR = Path(__file__).parent / "web"

# The UI renders untrusted text (resumes, AI output), so lock the page down: only our own
# scripts, styles and API; no framing; no inline code.
WEB_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database(settings)
        app.state.llm = create_llm_client(settings)
        app.state.mailer = SmtpMailer(settings)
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
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    api = APIRouter(prefix=API_PREFIX)
    api.include_router(health.router)
    api.include_router(auth.router)
    api.include_router(admin.router)
    api.include_router(resumes.router)
    api.include_router(matches.router)
    app.include_router(api)

    # Web UI: one static page that calls the API above from the same origin.
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def web_ui() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers=WEB_PAGE_HEADERS)

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> RedirectResponse:
        # Browsers ask for /favicon.ico regardless of the page's <link rel="icon">.
        return RedirectResponse("/static/favicon.svg", status_code=308)

    return app


app = create_app()
