"""Rare failure paths that the main tests don't reach naturally."""

import json
import logging
from typing import Any

import anthropic
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import BaseModel

from app.api.deps import get_llm_client
from app.core.config import Settings
from app.core.errors import EncryptedPdfError, InvalidPdfError, LLMUnavailableError
from app.core.logging import JsonFormatter
from app.services import pdf_extractor
from app.services.llm_client import AnthropicLLMClient, OpenAILLMClient
from app.services.pdf_extractor import PdfExtractor
from tests.fakes import FakeLLMClient, sample_parsed_resume
from tests.pdf_factory import make_encrypted_pdf, make_text_pdf


@pytest.fixture
def extractor() -> PdfExtractor:
    return PdfExtractor(max_pages=3, min_text_chars=10, max_text_chars=50_000)


class _Reader:
    """Stand-in for pypdf.PdfReader with configurable failures."""

    is_encrypted = False

    def __init__(self, pages: Any) -> None:
        self._pages = pages

    @property
    def pages(self) -> Any:
        if isinstance(self._pages, Exception):
            raise self._pages
        return self._pages


def _patch_reader(monkeypatch: pytest.MonkeyPatch, reader: Any) -> None:
    monkeypatch.setattr(pdf_extractor, "PdfReader", lambda *a, **k: reader)


def test_broken_page_tree_is_invalid(
    monkeypatch: pytest.MonkeyPatch, extractor: PdfExtractor
) -> None:
    _patch_reader(monkeypatch, _Reader(KeyError("/Pages")))
    with pytest.raises(InvalidPdfError):
        extractor.extract(make_text_pdf())


def test_pdf_without_pages_is_invalid(
    monkeypatch: pytest.MonkeyPatch, extractor: PdfExtractor
) -> None:
    _patch_reader(monkeypatch, _Reader([]))
    with pytest.raises(InvalidPdfError):
        extractor.extract(make_text_pdf())


def test_page_text_extraction_failure_is_invalid(
    monkeypatch: pytest.MonkeyPatch, extractor: PdfExtractor
) -> None:
    class BadPage:
        def extract_text(self) -> str:
            raise ValueError("bad content stream")

    _patch_reader(monkeypatch, _Reader([BadPage()]))
    with pytest.raises(InvalidPdfError):
        extractor.extract(make_text_pdf())


def test_decrypt_failure_is_treated_as_encrypted(
    monkeypatch: pytest.MonkeyPatch, extractor: PdfExtractor
) -> None:
    class EncryptedReader(_Reader):
        is_encrypted = True

        def decrypt(self, password: str) -> int:
            raise NotImplementedError("unsupported encryption")

    _patch_reader(monkeypatch, EncryptedReader([]))
    with pytest.raises(EncryptedPdfError):
        extractor.extract(make_encrypted_pdf())


class _Schema(BaseModel):
    value: int


async def test_llm_client_construction_failure_becomes_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_: Any) -> None:
        raise anthropic.AnthropicError("no credentials")

    monkeypatch.setattr(anthropic, "AsyncAnthropic", boom)
    client = AnthropicLLMClient(Settings(environment="test"))
    with pytest.raises(LLMUnavailableError, match="not configured"):
        await client.generate_structured(system="s", user="u", schema=_Schema)
    await client.close()  # no client to close; must not fail


def test_json_formatter_includes_extra_fields_and_exceptions() -> None:
    try:
        raise RuntimeError("kaboom")
    except RuntimeError:
        record = logging.getLogger("t").makeRecord(
            "t", logging.ERROR, __file__, 1, "failed", None, exc_info=True, extra={"user_id": 7}
        )
        import sys

        record.exc_info = sys.exc_info()
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == "failed"
    assert payload["user_id"] == 7
    assert "kaboom" in payload["exc_info"]


async def test_default_llm_dependency_uses_app_state(app: FastAPI, client: AsyncClient) -> None:
    """Without an override, routes use the client created in the lifespan (app.state.llm)."""
    assert isinstance(app.state.llm, OpenAILLMClient)  # default provider
    app.dependency_overrides.pop(get_llm_client)
    state_llm = FakeLLMClient(model="from-app-state")
    state_llm.push(sample_parsed_resume())
    app.state.llm = state_llm  # never call the real API from tests

    response = await client.post(
        "/api/v1/resumes", files={"file": ("cv.pdf", make_text_pdf(), "application/pdf")}
    )
    assert response.status_code == 201
    assert response.json()["llm_model"] == "from-app-state"
