"""Application settings, loaded from environment variables and an optional .env file."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # General
    app_name: str = "Resume Parser AI"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    # Browser origins allowed to call the API, e.g. CORS_ORIGINS='["https://app.example.com"]'.
    # Empty (the default) disables CORS entirely.
    cors_origins: list[str] = Field(default_factory=list)

    # Database
    database_url: str = "postgresql+asyncpg://localhost:5432/resume_parser"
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

    # Upload / PDF limits
    max_upload_mb: int = Field(default=5, ge=1)
    max_pdf_pages: int = Field(default=10, ge=1)
    min_text_chars: int = Field(default=100, ge=1)
    max_text_chars: int = Field(default=50_000, ge=1_000)

    # Job description limits
    jd_min_chars: int = Field(default=50, ge=1)
    jd_max_chars: int = Field(default=20_000, ge=100)

    @model_validator(mode="after")
    def _check_production_settings(self) -> "Settings":
        """Fail at startup, not on the first request, when production config is incomplete."""
        if self.environment == "production" and not self.active_api_key:
            raise ValueError(
                f"{self.llm_provider.upper()}_API_KEY must be set when ENVIRONMENT=production "
                f"and LLM_PROVIDER={self.llm_provider}"
            )
        return self

    @property
    def active_api_key(self) -> SecretStr | None:
        return self.openai_api_key if self.llm_provider == "openai" else self.anthropic_api_key

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
