"""Application settings, loaded from environment variables and an optional .env file."""

from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me"
ASYNCPG_SCHEME = "postgresql+asyncpg"


def to_asyncpg_url(url: str) -> str:
    """Rewrite a libpq-style Postgres URL for SQLAlchemy's asyncpg driver.

    Hosted Postgres (e.g. Neon on Vercel) hands out `postgres://...?sslmode=require&
    channel_binding=require`. asyncpg takes `ssl` instead of `sslmode` and has no
    `channel_binding` option, so both would fail at connect time. Other URLs pass through.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql", ASYNCPG_SCHEME):
        return url
    params = parse_qsl(parts.query, keep_blank_values=True)
    if parts.scheme == ASYNCPG_SCHEME and not any(
        key in ("sslmode", "channel_binding") for key, _ in params
    ):
        return url
    query = [
        ("ssl" if key == "sslmode" else key, value)
        for key, value in params
        if key != "channel_binding"
    ]
    return urlunsplit(parts._replace(scheme=ASYNCPG_SCHEME, query=urlencode(query)))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # General
    app_name: str = "AI Resume Parser"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    # Browser origins allowed to call the API, e.g. CORS_ORIGINS='["https://app.example.com"]'.
    # Empty (the default) disables CORS entirely.
    cors_origins: list[str] = Field(default_factory=list)

    # Database. DATABASE_URL_UNPOOLED (set by the Neon integration on Vercel) wins when present:
    # Neon's pooled URL goes through PgBouncer in transaction mode, which breaks asyncpg's
    # prepared statements and per-connection settings such as statement_timeout.
    database_url: str = Field(
        default="postgresql+asyncpg://localhost:5432/resume_parser",
        validation_alias=AliasChoices("DATABASE_URL_UNPOOLED", "DATABASE_URL", "database_url"),
    )
    db_pool_size: int = Field(default=5, ge=1)
    db_statement_timeout_ms: int = Field(default=30_000, ge=1_000)

    # LLM: shared
    llm_provider: Literal["openai", "anthropic"] = "openai"
    llm_max_tokens: int = Field(default=16_000, ge=1_024)
    llm_timeout_seconds: float = Field(default=120.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0)  # SDK retries on 429 / 5xx with backoff

    # LLM: OpenAI
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-6.1-terra"

    # LLM: Anthropic
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # If Claude declines a request, let the API retry it on a fallback model it picks.
    anthropic_refusal_fallback: bool = True

    # Accounts and access. REGISTRATION_MODE: "approval" (request access, owner approves by
    # email; default), "open" (anyone can register) or "closed" (no new accounts).
    jwt_secret: SecretStr = SecretStr(DEFAULT_JWT_SECRET)
    access_token_expire_minutes: int = Field(default=12 * 60, ge=5)
    registration_mode: Literal["approval", "open", "closed"] = "approval"
    invitation_expire_days: int = Field(default=7, ge=1)
    access_requests_per_hour: int = Field(default=10, ge=1)  # across all visitors

    # Email (SMTP with STARTTLS, e.g. Gmail with an app password)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    # Who is told about new access requests; defaults to SMTP_USERNAME.
    access_notification_email: str = ""
    # Public address of this app, used in links inside emails.
    public_app_url: str = "http://localhost:8000"

    # Upload / PDF limits
    max_upload_mb: int = Field(default=5, ge=1)
    max_pdf_pages: int = Field(default=10, ge=1)
    min_text_chars: int = Field(default=100, ge=1)
    max_text_chars: int = Field(default=50_000, ge=1_000)

    # Job description limits
    jd_min_chars: int = Field(default=50, ge=1)
    jd_max_chars: int = Field(default=20_000, ge=100)

    @field_validator("database_url")
    @classmethod
    def _use_asyncpg(cls, url: str) -> str:
        return to_asyncpg_url(url)

    @model_validator(mode="after")
    def _check_production_settings(self) -> "Settings":
        """Fail at startup, not on the first request, when production config is incomplete."""
        if self.environment != "production":
            return self
        if not self.active_api_key:
            raise ValueError(
                f"{self.llm_provider.upper()}_API_KEY must be set when ENVIRONMENT=production "
                f"and LLM_PROVIDER={self.llm_provider}"
            )
        secret = self.jwt_secret.get_secret_value()
        if secret == DEFAULT_JWT_SECRET or len(secret) < 32:
            raise ValueError("JWT_SECRET must be set to a random value of 32+ characters")
        return self

    @property
    def active_api_key(self) -> SecretStr | None:
        return self.openai_api_key if self.llm_provider == "openai" else self.anthropic_api_key

    @property
    def owner_email(self) -> str:
        return self.access_notification_email or self.smtp_username

    @property
    def email_configured(self) -> bool:
        return bool(self.smtp_username and self.smtp_password.get_secret_value())

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
