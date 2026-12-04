"""Password hashing, login tokens and invitation tokens."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import Settings
from app.core.errors import NotAuthenticatedError
from app.core.security import (
    JWT_ALGORITHM,
    create_access_token,
    decode_access_token,
    hash_password,
    invitation_token,
    normalize_email,
    token_hash,
    verify_password,
)


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, jwt_secret="s" * 40, access_token_expire_minutes=30)


def test_password_hash_round_trip() -> None:
    hashed = hash_password("correct-horse")
    assert hashed.startswith("$argon2id$")
    assert "correct-horse" not in hashed
    assert verify_password("correct-horse", hashed)
    assert not verify_password("wrong-horse", hashed)
    assert hash_password("correct-horse") != hashed  # salted


def test_verify_without_a_user_or_with_a_broken_hash_is_false() -> None:
    assert not verify_password("anything", None)
    assert not verify_password("anything", "not-an-argon2-hash")


def test_access_token_round_trip(settings: Settings) -> None:
    user_id = uuid.uuid4()
    token, expires_in = create_access_token(user_id, settings)
    assert expires_in == 30 * 60
    assert decode_access_token(token, settings) == user_id


def test_access_token_holds_only_the_user_id(settings: Settings) -> None:
    token, _ = create_access_token(uuid.uuid4(), settings)
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == {"sub", "iat", "exp"}


@pytest.mark.parametrize(
    "make_token",
    [
        lambda s: "not-a-jwt",
        lambda s: jwt.encode(
            {"sub": str(uuid.uuid4()), "exp": datetime.now(UTC) - timedelta(seconds=1)},
            s.jwt_secret.get_secret_value(),
            algorithm=JWT_ALGORITHM,
        ),
        lambda s: jwt.encode(
            {"sub": str(uuid.uuid4()), "exp": datetime.now(UTC) + timedelta(hours=1)},
            "a-different-secret-of-sufficient-length",
            algorithm=JWT_ALGORITHM,
        ),
        lambda s: jwt.encode(  # no expiry
            {"sub": str(uuid.uuid4())}, s.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM
        ),
        lambda s: jwt.encode(  # not a user id
            {"sub": "admin", "exp": datetime.now(UTC) + timedelta(hours=1)},
            s.jwt_secret.get_secret_value(),
            algorithm=JWT_ALGORITHM,
        ),
    ],
    ids=["garbage", "expired", "wrong-secret", "no-exp", "bad-sub"],
)
def test_bad_access_tokens_are_rejected(settings: Settings, make_token) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(NotAuthenticatedError):
        decode_access_token(make_token(settings), settings)


def test_unsigned_token_is_rejected(settings: Settings) -> None:
    token = jwt.encode(
        {"sub": str(uuid.uuid4()), "exp": datetime.now(UTC) + timedelta(hours=1)},
        key=None,
        algorithm="none",
    )
    with pytest.raises(NotAuthenticatedError):
        decode_access_token(token, settings)


def test_invitation_token_depends_on_request_version_and_secret(settings: Settings) -> None:
    request_id, version = uuid.uuid4(), uuid.uuid4()
    token = invitation_token(request_id, version, settings)
    assert len(token) == 64
    assert token == invitation_token(request_id, version, settings)
    assert token != invitation_token(request_id, uuid.uuid4(), settings)
    assert token != invitation_token(uuid.uuid4(), version, settings)
    other = Settings(_env_file=None, jwt_secret="t" * 40)
    assert token != invitation_token(request_id, version, other)


def test_token_hash_is_sha256_hex() -> None:
    assert len(token_hash("abc")) == 64
    assert token_hash("abc") != token_hash("abd")


def test_normalize_email() -> None:
    assert normalize_email("  Jane.Doe@Example.COM ") == "jane.doe@example.com"
