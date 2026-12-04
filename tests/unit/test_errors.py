"""The error envelope is applied to every kind of failure."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.errors import AppError, InvalidPdfError, LLMUnavailableError


class Body(BaseModel):
    name: str


@pytest.fixture
async def error_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    @app.get("/raise/app-error")
    async def raise_app_error() -> None:
        raise InvalidPdfError(details={"reason": "bad xref"})

    @app.get("/raise/llm")
    async def raise_llm() -> None:
        raise LLMUnavailableError()

    @app.get("/raise/crash")
    async def raise_crash() -> None:
        raise RuntimeError("secret internal detail")

    @app.post("/validate")
    async def validate(body: Body) -> Body:
        return body

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_app_error_uses_envelope(error_client: AsyncClient) -> None:
    response = await error_client.get("/raise/app-error")
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == {
        "code": "INVALID_PDF",
        "message": "The file is not a readable PDF.",
        "details": {"reason": "bad xref"},
    }
    assert body["request_id"] == response.headers["X-Request-ID"]


async def test_llm_error_maps_to_503(error_client: AsyncClient) -> None:
    response = await error_client.get("/raise/llm")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "LLM_UNAVAILABLE"


async def test_unhandled_error_hides_internals(error_client: AsyncClient) -> None:
    response = await error_client.get("/raise/crash")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "secret" not in response.text


async def test_validation_error_uses_envelope(error_client: AsyncClient) -> None:
    response = await error_client.post("/validate", json={})
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"]["errors"][0]["loc"] == ["body", "name"]


async def test_unknown_route_uses_envelope(error_client: AsyncClient) -> None:
    response = await error_client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_app_error_default_and_custom_message() -> None:
    assert AppError().message == "An unexpected error occurred."
    assert InvalidPdfError("custom").message == "custom"
