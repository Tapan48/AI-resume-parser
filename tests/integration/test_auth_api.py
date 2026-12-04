"""Sign in, tokens, registration modes, and which endpoints need a signed-in user."""

import uuid
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import User
from app.main import create_app
from tests.conftest import TEST_PASSWORD, auth_headers, make_client

PROTECTED = [
    ("GET", "/api/v1/resumes"),
    ("POST", "/api/v1/resumes"),
    ("GET", f"/api/v1/resumes/{uuid.uuid4()}"),
    ("DELETE", f"/api/v1/resumes/{uuid.uuid4()}"),
    ("POST", f"/api/v1/resumes/{uuid.uuid4()}/reparse"),
    ("GET", f"/api/v1/resumes/{uuid.uuid4()}/matches"),
    ("POST", "/api/v1/matches"),
    ("GET", f"/api/v1/matches/{uuid.uuid4()}"),
    ("GET", "/api/v1/auth/me"),
    ("GET", "/api/v1/admin/access-requests"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
async def test_endpoints_need_a_signed_in_user(
    anon_client: AsyncClient, method: str, path: str
) -> None:
    response = await anon_client.request(method, path)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "NOT_AUTHENTICATED"
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/auth/config", "/"])
async def test_public_endpoints(anon_client: AsyncClient, path: str) -> None:
    assert (await anon_client.get(path)).status_code == 200


@pytest.mark.parametrize(
    "header", ["Bearer not-a-token", "Basic dXNlcjpwYXNz", "Bearer ", "bearer"]
)
async def test_bad_authorization_header_is_401(anon_client: AsyncClient, header: str) -> None:
    response = await anon_client.get("/api/v1/resumes", headers={"Authorization": header})
    assert response.status_code == 401


async def test_token_for_a_deleted_user_is_401(
    anon_client: AsyncClient, session: AsyncSession, user: User, settings: Settings
) -> None:
    headers = auth_headers(user, settings)
    await session.delete(user)
    await session.commit()
    response = await anon_client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401


async def test_login_then_use_the_token(anon_client: AsyncClient, user: User) -> None:
    response = await anon_client.post(
        "/api/v1/auth/login", json={"email": "  USER@Example.com", "password": TEST_PASSWORD}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 12 * 60 * 60

    me = await anon_client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["email"] == "user@example.com"
    assert me.json()["is_admin"] is False
    assert "password_hash" not in me.json()


@pytest.mark.parametrize(
    ("email", "password"),
    [("user@example.com", "wrong-password"), ("nobody@example.com", TEST_PASSWORD)],
    ids=["wrong-password", "unknown-email"],
)
async def test_failed_login_does_not_say_which_part_was_wrong(
    anon_client: AsyncClient, user: User, email: str, password: str
) -> None:
    response = await anon_client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 401
    assert response.json()["error"] == {
        "code": "INVALID_CREDENTIALS",
        "message": "Incorrect email or password.",
        "details": {},
    }


async def test_non_admin_cannot_use_admin_endpoints(client: AsyncClient) -> None:
    response = await client.get("/api/v1/admin/access-requests")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ADMIN_REQUIRED"


async def test_config_reports_registration_mode(anon_client: AsyncClient) -> None:
    response = await anon_client.get("/api/v1/auth/config")
    assert response.json() == {"registration_mode": "approval"}


async def test_approval_mode_needs_an_invitation_to_register(anon_client: AsyncClient) -> None:
    response = await anon_client.post(
        "/api/v1/auth/register", json={"email": "new@example.com", "password": "long-enough-pw"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REGISTRATION_CLOSED"


@pytest.fixture
async def app_in_mode(request: pytest.FixtureRequest, settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(settings.model_copy(update={"registration_mode": request.param}))
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.parametrize("app_in_mode", ["open"], indirect=True)
async def test_open_mode_lets_anyone_register(app_in_mode: FastAPI) -> None:
    async with make_client(app_in_mode) as ac:
        body = {"email": "New@Example.com", "password": "long-enough-pw"}
        response = await ac.post("/api/v1/auth/register", json=body)
        assert response.status_code == 201
        token = response.json()["access_token"]
        me = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.json()["email"] == "new@example.com"

        again = await ac.post("/api/v1/auth/register", json=body)
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"

        # Access requests only make sense in approval mode.
        asked = await ac.post("/api/v1/auth/access-requests", json={"email": "x@example.com"})
        assert asked.status_code == 403


@pytest.mark.parametrize("app_in_mode", ["closed"], indirect=True)
async def test_closed_mode_refuses_new_accounts(app_in_mode: FastAPI) -> None:
    async with make_client(app_in_mode) as ac:
        response = await ac.post(
            "/api/v1/auth/register",
            json={"email": "new@example.com", "password": "long-enough-pw", "token": "a" * 64},
        )
        assert response.status_code == 403
        asked = await ac.post("/api/v1/auth/access-requests", json={"email": "x@example.com"})
        assert asked.status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-email", "password": "long-enough-pw"},
        {"email": "a@example.com", "password": "short"},
        {"email": "a@example.com", "password": "x" * 129},
        {"email": "a@example.com", "password": "long-enough-pw", "token": "not-hex"},
    ],
    ids=["bad-email", "short-password", "long-password", "bad-token"],
)
async def test_register_validates_input(anon_client: AsyncClient, body: dict[str, str]) -> None:
    response = await anon_client.post("/api/v1/auth/register", json=body)
    assert response.status_code == 422
