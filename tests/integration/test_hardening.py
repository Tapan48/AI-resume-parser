"""Startup validation, CORS and early body-size rejection."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from tests.conftest import TEST_DATABASE_URL


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_production_requires_key_for_selected_provider(provider: str) -> None:
    with pytest.raises(ValidationError, match=f"{provider.upper()}_API_KEY"):
        Settings(
            environment="production",
            llm_provider=provider,  # type: ignore[arg-type]
            openai_api_key=None,
            anthropic_api_key=None,
        )
    Settings(  # the other provider's key is not required
        environment="production",
        jwt_secret="x" * 32,
        llm_provider=provider,  # type: ignore[arg-type]
        openai_api_key="sk-test-dummy" if provider == "openai" else None,
        anthropic_api_key="sk-test-dummy" if provider == "anthropic" else None,
    )


@pytest.mark.parametrize("secret", [None, "too-short"])
def test_production_requires_a_real_jwt_secret(secret: str | None) -> None:
    extra = {} if secret is None else {"jwt_secret": secret}
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(
            _env_file=None,
            environment="production",
            openai_api_key="sk-test-dummy",
            **extra,  # type: ignore[arg-type]
        )


async def test_declared_oversized_body_is_rejected_early(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/resumes",
        content=b"x",
        headers={"Content-Length": str(50 * 1024 * 1024), "Content-Type": "application/pdf"},
    )
    assert response.status_code == 413
    body = response.json()
    assert body["error"]["code"] == "FILE_TOO_LARGE"
    assert body["request_id"] == response.headers["X-Request-ID"]


async def test_cors_disabled_by_default(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


@pytest.fixture
async def cors_client() -> AsyncIterator[AsyncClient]:
    settings = Settings(
        environment="test",
        log_level="WARNING",
        database_url=TEST_DATABASE_URL,
        anthropic_api_key=None,
        openai_api_key=None,
        cors_origins=["https://app.example.com"],
    )
    app: FastAPI = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac


async def test_cors_allows_configured_origin_only(cors_client: AsyncClient) -> None:
    ok = await cors_client.get("/api/v1/health", headers={"Origin": "https://app.example.com"})
    assert ok.headers["access-control-allow-origin"] == "https://app.example.com"

    other = await cors_client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers
