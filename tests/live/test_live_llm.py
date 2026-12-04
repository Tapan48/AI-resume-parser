"""Calls the real Anthropic API. Opt-in: `uv run pytest -m llm` with ANTHROPIC_API_KEY set."""

import os

import pytest

from app.core.config import Settings
from app.services.llm_client import AnthropicLLMClient
from app.services.pdf_extractor import PdfExtractor
from app.services.resume_parser import ResumeParser
from tests.pdf_factory import make_text_pdf

pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set"),
]


async def test_parse_sample_resume_with_real_model() -> None:
    text = (
        PdfExtractor(max_pages=3, min_text_chars=100, max_text_chars=50_000)
        .extract(make_text_pdf())
        .text
    )
    llm = AnthropicLLMClient(Settings())
    try:
        parsed = await ResumeParser(llm).parse(text)
    finally:
        await llm.close()

    assert parsed.contact.name == "Jane Doe"
    assert parsed.contact.email == "jane.doe@example.com"
    assert {"python", "fastapi"} <= {s.name.casefold() for s in parsed.skills}
    assert parsed.experience[0].company == "Acme Corp"
    assert parsed.experience[0].is_current is True
