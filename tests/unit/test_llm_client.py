"""AnthropicLLMClient with a stubbed SDK: request shape, output handling, error mapping."""

import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import (
    LLMInvalidResponseError,
    LLMOutputTruncatedError,
    LLMRefusalError,
    LLMRequestError,
    LLMUnavailableError,
)
from app.services.llm_client import FALLBACK_BETA, AnthropicLLMClient

REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


class Answer(BaseModel):
    value: int


def _response(
    *blocks: Any, stop_reason: str = "end_turn", stop_details: Any = None
) -> SimpleNamespace:
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        stop_details=stop_details,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


class StubSDK:
    """Mimics `AsyncAnthropic` just enough: `.beta.messages.create()` returns/raises in order."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.closed = False

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def close(self) -> None:
        self.closed = True


def _client(*results: Any, **settings: Any) -> tuple[AnthropicLLMClient, StubSDK]:
    sdk = StubSDK(*results)
    return AnthropicLLMClient(Settings(environment="test", **settings), client=sdk), sdk


async def _generate(client: AnthropicLLMClient) -> Answer:
    return await client.generate_structured(system="sys", user="usr", schema=Answer)


async def test_returns_validated_output_and_sends_expected_request() -> None:
    client, sdk = _client(_response(_text('{"value": 42}')))
    assert await _generate(client) == Answer(value=42)

    call = sdk.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["system"] == "sys"
    assert call["messages"] == [{"role": "user", "content": "usr"}]
    assert call["output_config"]["effort"] == "medium"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert call["betas"] == [FALLBACK_BETA]
    assert call["fallbacks"] == "default"


async def test_fallback_can_be_disabled() -> None:
    client, sdk = _client(_response(_text('{"value": 1}')), anthropic_refusal_fallback=False)
    await _generate(client)
    assert "fallbacks" not in sdk.calls[0]
    assert "betas" not in sdk.calls[0]


async def test_ignores_thinking_blocks_and_text_before_a_fallback() -> None:
    client, _ = _client(
        _response(
            SimpleNamespace(type="thinking", thinking=""),
            _text('{"value": '),
            SimpleNamespace(type="fallback"),
            _text('{"value": 7}'),
        )
    )
    assert await _generate(client) == Answer(value=7)


async def test_retries_once_on_invalid_json_then_succeeds() -> None:
    client, sdk = _client(_response(_text("not json")), _response(_text('{"value": 3}')))
    assert await _generate(client) == Answer(value=3)
    assert len(sdk.calls) == 2


async def test_invalid_json_twice_raises() -> None:
    client, _ = _client(_response(_text("{}")), _response(_text(json.dumps({"value": "x"}))))
    with pytest.raises(LLMInvalidResponseError):
        await _generate(client)


async def test_empty_response_raises() -> None:
    client, _ = _client(_response())
    with pytest.raises(LLMInvalidResponseError):
        await _generate(client)


async def test_refusal_is_checked_before_content() -> None:
    client, _ = _client(
        _response(
            _text("I can't help"),
            stop_reason="refusal",
            stop_details=SimpleNamespace(category="cyber"),
        )
    )
    with pytest.raises(LLMRefusalError) as exc_info:
        await _generate(client)
    assert exc_info.value.details == {"category": "cyber"}


async def test_max_tokens_is_truncation() -> None:
    client, _ = _client(_response(_text('{"val'), stop_reason="max_tokens"))
    with pytest.raises(LLMOutputTruncatedError):
        await _generate(client)


def _status_error(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    return cls("error", response=httpx.Response(code, request=REQUEST), body=None)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (anthropic.APITimeoutError(request=REQUEST), LLMUnavailableError),
        (anthropic.APIConnectionError(request=REQUEST), LLMUnavailableError),
        (_status_error(anthropic.RateLimitError, 429), LLMUnavailableError),
        (_status_error(anthropic.InternalServerError, 500), LLMUnavailableError),
        (_status_error(anthropic.AuthenticationError, 401), LLMUnavailableError),
        (_status_error(anthropic.PermissionDeniedError, 403), LLMUnavailableError),
        (_status_error(anthropic.BadRequestError, 400), LLMRequestError),
        (TypeError("Could not resolve authentication method."), LLMUnavailableError),
    ],
)
async def test_sdk_errors_are_mapped(error: Exception, expected: type[Exception]) -> None:
    client, _ = _client(error)
    with pytest.raises(expected):
        await _generate(client)


async def test_unrelated_type_error_is_not_swallowed() -> None:
    client, _ = _client(TypeError("bug in our code"))
    with pytest.raises(TypeError):
        await _generate(client)


async def test_close_closes_sdk_client() -> None:
    client, sdk = _client()
    await client.close()
    assert sdk.closed


def test_builds_real_sdk_client_from_settings() -> None:
    client = AnthropicLLMClient(Settings(environment="test", anthropic_api_key="sk-test-dummy"))
    assert isinstance(client._client, anthropic.AsyncAnthropic)
