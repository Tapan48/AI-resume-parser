import pytest

from app.core.config import Settings, to_asyncpg_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "postgres://u:p@ep-x.neon.tech/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@ep-x.neon.tech/db?ssl=require",
        ),
        (
            "postgresql://u:p@host:5432/db",
            "postgresql+asyncpg://u:p@host:5432/db",
        ),
        (
            "postgresql+asyncpg://u:p@host/db?sslmode=verify-full",
            "postgresql+asyncpg://u:p@host/db?ssl=verify-full",
        ),
        # Already asyncpg-ready: returned untouched, encoding and all.
        (
            "postgresql+asyncpg://u:p%40ss@localhost:5432/db?ssl=require",
            "postgresql+asyncpg://u:p%40ss@localhost:5432/db?ssl=require",
        ),
        ("sqlite+aiosqlite:///test.db", "sqlite+aiosqlite:///test.db"),
    ],
)
def test_to_asyncpg_url(url: str, expected: str) -> None:
    assert to_asyncpg_url(url) == expected


def test_settings_normalize_database_url() -> None:
    settings = Settings(_env_file=None, database_url="postgres://u:p@h/db?sslmode=require")
    assert settings.database_url == "postgresql+asyncpg://u:p@h/db?ssl=require"


def test_unpooled_url_wins_over_pooled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@ep-x-pooler.neon.tech/db")
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", "postgres://u:p@ep-x.neon.tech/db")
    assert Settings(_env_file=None).database_url == "postgresql+asyncpg://u:p@ep-x.neon.tech/db"


def test_database_url_env_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL_UNPOOLED", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    assert Settings(_env_file=None).database_url == "postgresql+asyncpg://u:p@h/db"
