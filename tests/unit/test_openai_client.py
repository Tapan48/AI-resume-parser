"""OpenAILLMClient with a stubbed SDK: request shape, refusals, truncation, error mapping."""

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.errors import (
    LLMInvalidResponseError,
    LLMOutputTruncatedError,
    LLMRefusalError,
    LLMRequestError,
    LLMUnavailableError,
)
from app.services.llm_client import (
    AnthropicLLMClient,
    OpenAILLMClient,
    create_llm_client,
)

REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


class Answer(BaseModel):
    value: int


def _completion(
    parsed: Any = None, refusal: str | None = None, finish_reason: str = "stop"
) -> SimpleNamespace:
    message = SimpleNamespace(parsed=parsed, refusal=refusal, content=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
        model="gpt-6.1-terra",
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


class StubSDK:
    """Mimics `AsyncOpenAI`: `.chat.completions.parse()` returns/raises queued results."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(parse=self._parse))
        self.closed = False

    async def _parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def close(self) -> None:
        self.closed = True


def _client(*results: Any) -> tuple[OpenAILLMClient, StubSDK]:
    sdk = StubSDK(*results)
    return OpenAILLMClient(Settings(environment="test"), client=sdk), sdk


async def _generate(client: OpenAILLMClient) -> Answer:
    return await client.generate_structured(system="sys", user="usr", schema=Answer)


def _validation_error() -> ValidationError:
    try:
        Answer.model_validate({"value": "not a number"})
    except ValidationError as exc:
        return exc
    raise AssertionError("expected a ValidationError")


async def test_returns_parsed_output_and_sends_expected_request() -> None:
    client, sdk = _client(_completion(parsed=Answer(value=42)))
    assert await _generate(client) == Answer(value=42)

    call = sdk.calls[0]
    assert call["model"] == "gpt-6.1-terra"
    assert call["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "usr"},
    ]
    assert call["response_format"] is Answer
    assert call["max_completion_tokens"] == 16_000


async def test_dict_output_is_validated_against_schema() -> None:
    client, _ = _client(_completion(parsed={"value": 5}))
    assert await _generate(client) == Answer(value=5)


async def test_retries_once_when_output_fails_validation() -> None:
    client, sdk = _client(_validation_error(), _completion(parsed=Answer(value=3)))
    assert await _generate(client) == Answer(value=3)
    assert len(sdk.calls) == 2


async def test_validation_failure_twice_raises() -> None:
    client, _ = _client(_validation_error(), _validation_error())
    with pytest.raises(LLMInvalidResponseError):
        await _generate(client)


async def test_model_refusal() -> None:
    client, _ = _client(_completion(refusal="I can't help with that."))
    with pytest.raises(LLMRefusalError):
        await _generate(client)


async def test_empty_parsed_output() -> None:
    client, _ = _client(_completion(parsed=None))
    with pytest.raises(LLMInvalidResponseError):
        await _generate(client)


def _finish_error(cls: type[Exception]) -> Exception:
    return cls(completion=_completion(finish_reason="length"))  # type: ignore[call-arg]


def _status_error(cls: type[openai.APIStatusError], code: int) -> openai.APIStatusError:
    return cls("error", response=httpx.Response(code, request=REQUEST), body=None)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_finish_error(openai.LengthFinishReasonError), LLMOutputTruncatedError),
        (_finish_error(openai.ContentFilterFinishReasonError), LLMRefusalError),
        (openai.APITimeoutError(request=REQUEST), LLMUnavailableError),
        (openai.APIConnectionError(request=REQUEST), LLMUnavailableError),
        (_status_error(openai.RateLimitError, 429), LLMUnavailableError),
        (_status_error(openai.InternalServerError, 500), LLMUnavailableError),
        (_status_error(openai.AuthenticationError, 401), LLMUnavailableError),
        (_status_error(openai.PermissionDeniedError, 403), LLMUnavailableError),
        (_status_error(openai.BadRequestError, 400), LLMRequestError),
    ],
)
async def test_sdk_errors_are_mapped(error: Exception, expected: type[Exception]) -> None:
    client, _ = _client(error)
    with pytest.raises(expected):
        await _generate(client)


async def test_missing_api_key_becomes_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = OpenAILLMClient(Settings(environment="test", openai_api_key=None))
    with pytest.raises(LLMUnavailableError, match="not configured"):
        await _generate(client)
    await client.close()


async def test_close_closes_sdk_client() -> None:
    client, sdk = _client()
    await client.close()
    assert sdk.closed


def test_factory_picks_configured_provider() -> None:
    openai_client = create_llm_client(
        Settings(environment="test", llm_provider="openai", openai_api_key="sk-test-dummy")
    )
    anthropic_client = create_llm_client(
        Settings(environment="test", llm_provider="anthropic", anthropic_api_key="sk-test-dummy")
    )
    assert isinstance(openai_client, OpenAILLMClient)
    assert openai_client.model == "gpt-6.1-terra"
    assert isinstance(anthropic_client, AnthropicLLMClient)
    assert anthropic_client.model == "claude-opus-5-5"
