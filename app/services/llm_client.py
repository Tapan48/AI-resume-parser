"""LLM access behind a small interface, so services and tests don't depend on any SDK.

Two interchangeable implementations, chosen by `LLM_PROVIDER`:
- `OpenAILLMClient`: OpenAI Chat Completions with strict structured outputs (default).
- `AnthropicLLMClient`: Claude with structured outputs (`output_config.format`).

Both return a validated Pydantic object and translate every SDK failure into an `LLMError`
subclass, so the rest of the app never sees provider-specific exceptions.
"""

import logging
import time
from typing import Any, Protocol, TypeVar

import anthropic
import openai
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.errors import (
    LLMInvalidResponseError,
    LLMOutputTruncatedError,
    LLMRefusalError,
    LLMRequestError,
    LLMUnavailableError,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMClient(Protocol):
    model: str

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        """Return the model's answer, validated against `schema`."""
        ...

    async def close(self) -> None: ...


def create_llm_client(settings: Settings) -> "LLMClient":
    """Build the client for the configured provider."""
    if settings.llm_provider == "anthropic":
        return AnthropicLLMClient(settings)
    return OpenAILLMClient(settings)


class AnthropicLLMClient:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.model = settings.anthropic_model
        self.effort = settings.anthropic_effort
        self.max_tokens = settings.llm_max_tokens
        self.refusal_fallback = settings.anthropic_refusal_fallback
        self._client: Any | None = client
        self._init_error: Exception | None = None
        if self._client is None:
            api_key = settings.anthropic_api_key
            try:
                self._client = anthropic.AsyncAnthropic(
                    api_key=api_key.get_secret_value() if api_key else None,
                    timeout=settings.llm_timeout_seconds,
                    max_retries=settings.llm_max_retries,  # SDK retries 429/5xx with backoff
                )
            except anthropic.AnthropicError as exc:  # e.g. no credentials configured
                self._init_error = exc

    async def generate_structured(
        self, *, system: str, user: str, schema: type[T], validation_retries: int = 1
    ) -> T:
        """Call the model; if its JSON fails validation, retry up to `validation_retries` times."""
        for attempt in range(validation_retries + 1):
            text = await self._request(system=system, user=user, schema=schema)
            try:
                return schema.model_validate_json(text)
            except ValidationError as exc:
                logger.warning(
                    "llm_output_validation_failed",
                    extra={
                        "schema": schema.__name__,
                        "attempt": attempt + 1,
                        "errors": exc.error_count(),
                    },
                )
        raise LLMInvalidResponseError(details={"schema": schema.__name__})

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()

    async def _request(self, *, system: str, user: str, schema: type[BaseModel]) -> str:
        if self._client is None:
            logger.error("llm_not_configured", extra={"error": str(self._init_error)})
            raise LLMUnavailableError("The AI service is not configured.")

        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
            },
        }
        if self.refusal_fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"

        start = time.perf_counter()
        try:
            response = await self._client.beta.messages.create(**kwargs)
        except anthropic.APITimeoutError as exc:
            raise LLMUnavailableError("The AI service timed out.") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMUnavailableError() from exc
        except anthropic.RateLimitError as exc:
            raise LLMUnavailableError("The AI service is rate limited. Try again shortly.") from exc
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            logger.error("llm_auth_failed", extra={"status_code": exc.status_code})
            raise LLMUnavailableError("The AI service is not configured correctly.") from exc
        except anthropic.InternalServerError as exc:
            raise LLMUnavailableError() from exc
        except anthropic.APIStatusError as exc:
            logger.error("llm_request_rejected", extra={"status_code": exc.status_code})
            raise LLMRequestError(details={"status_code": exc.status_code}) from exc
        except TypeError as exc:
            # The SDK raises TypeError before sending when no credentials can be resolved.
            if "authentication" not in str(exc).lower():
                raise
            logger.error("llm_not_configured")
            raise LLMUnavailableError("The AI service is not configured.") from exc

        usage = getattr(response, "usage", None)
        logger.info(
            "llm_call",
            extra={
                "model": getattr(response, "model", self.model),
                "schema": schema.__name__,
                "stop_reason": response.stop_reason,
                "input_tokens": getattr(usage, "input_tokens", None),
                "output_tokens": getattr(usage, "output_tokens", None),
                "duration_ms": round((time.perf_counter() - start) * 1000),
            },
        )

        # Check why the model stopped before trusting the content.
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise LLMRefusalError(details={"category": getattr(details, "category", None)})
        if response.stop_reason == "max_tokens":
            raise LLMOutputTruncatedError()

        text = _final_text(response.content)
        if not text:
            raise LLMInvalidResponseError(details={"reason": "empty response"})
        return text


def _final_text(content: list[Any]) -> str:
    """Join the text blocks written by the model that finished the turn.

    If a fallback happened, text written before the fallback block belongs to the model that
    declined, so it is discarded.
    """
    parts: list[str] = []
    for block in content:
        if block.type == "fallback":
            parts = []
        elif block.type == "text":
            parts.append(block.text)
    return "".join(parts).strip()


class OpenAILLMClient:
    """OpenAI Chat Completions with strict structured outputs (`response_format=<Pydantic>`).

    `chat.completions.parse` raises on `finish_reason` "length"/"content_filter" before parsing,
    so truncation and filtering are mapped to precise errors; a model refusal comes back as
    `message.refusal` instead of content.
    """

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.model = settings.openai_model
        self.max_tokens = settings.llm_max_tokens
        self._client: Any | None = client
        self._init_error: Exception | None = None
        if self._client is None:
            api_key = settings.openai_api_key
            try:
                self._client = openai.AsyncOpenAI(
                    api_key=api_key.get_secret_value() if api_key else None,
                    timeout=settings.llm_timeout_seconds,
                    max_retries=settings.llm_max_retries,
                )
            except openai.OpenAIError as exc:  # no API key configured
                self._init_error = exc

    async def generate_structured(
        self, *, system: str, user: str, schema: type[T], validation_retries: int = 1
    ) -> T:
        for attempt in range(validation_retries + 1):
            try:
                return await self._request(system=system, user=user, schema=schema)
            except ValidationError as exc:
                logger.warning(
                    "llm_output_validation_failed",
                    extra={
                        "schema": schema.__name__,
                        "attempt": attempt + 1,
                        "errors": exc.error_count(),
                    },
                )
        raise LLMInvalidResponseError(details={"schema": schema.__name__})

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()

    async def _request(self, *, system: str, user: str, schema: type[T]) -> T:
        if self._client is None:
            logger.error("llm_not_configured", extra={"error": str(self._init_error)})
            raise LLMUnavailableError("The AI service is not configured.")

        start = time.perf_counter()
        try:
            completion = await self._client.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format=schema,
                max_completion_tokens=self.max_tokens,
            )
        except openai.LengthFinishReasonError as exc:
            raise LLMOutputTruncatedError() from exc
        except openai.ContentFilterFinishReasonError as exc:
            raise LLMRefusalError(details={"category": "content_filter"}) from exc
        except openai.APITimeoutError as exc:
            raise LLMUnavailableError("The AI service timed out.") from exc
        except openai.APIConnectionError as exc:
            raise LLMUnavailableError() from exc
        except openai.RateLimitError as exc:
            raise LLMUnavailableError("The AI service is rate limited. Try again shortly.") from exc
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            logger.error("llm_auth_failed", extra={"status_code": exc.status_code})
            raise LLMUnavailableError("The AI service is not configured correctly.") from exc
        except openai.InternalServerError as exc:
            raise LLMUnavailableError() from exc
        except openai.APIStatusError as exc:
            logger.error("llm_request_rejected", extra={"status_code": exc.status_code})
            raise LLMRequestError(details={"status_code": exc.status_code}) from exc

        choice = completion.choices[0]
        usage = getattr(completion, "usage", None)
        logger.info(
            "llm_call",
            extra={
                "model": getattr(completion, "model", self.model),
                "schema": schema.__name__,
                "stop_reason": choice.finish_reason,
                "input_tokens": getattr(usage, "prompt_tokens", None),
                "output_tokens": getattr(usage, "completion_tokens", None),
                "duration_ms": round((time.perf_counter() - start) * 1000),
            },
        )

        message = choice.message
        if getattr(message, "refusal", None):
            raise LLMRefusalError(details={"category": "model_refusal"})
        parsed = message.parsed
        if parsed is None:
            raise LLMInvalidResponseError(details={"reason": "empty response"})
        if not isinstance(parsed, schema):  # defensive: always validate against our schema
            parsed = schema.model_validate(parsed)
        return parsed
