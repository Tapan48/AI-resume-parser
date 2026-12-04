"""Calls the real provider APIs. Opt-in: `uv run pytest -m llm` with the matching key set.

Each provider's test is skipped unless its key is present.
"""

import os

import pytest

from app.core.config import Settings
from app.services.job_matcher import JobMatcher
from app.services.llm_client import create_llm_client
from app.services.pdf_extractor import PdfExtractor
from app.services.resume_parser import ResumeParser
from tests.fakes import SAMPLE_JOB_DESCRIPTION
from tests.pdf_factory import make_text_pdf

pytestmark = pytest.mark.llm

PROVIDERS = [
    pytest.param(
        "openai",
        marks=pytest.mark.skipif(not os.getenv("OPENAI_API_KEY"), reason="OPENAI_API_KEY not set"),
    ),
    pytest.param(
        "anthropic",
        marks=pytest.mark.skipif(
            not os.getenv("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set"
        ),
    ),
]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_parse_and_match_with_real_model(provider: str) -> None:
    text = (
        PdfExtractor(max_pages=3, min_text_chars=100, max_text_chars=50_000)
        .extract(make_text_pdf())
        .text
    )
    llm = create_llm_client(Settings(llm_provider=provider))  # type: ignore[arg-type]
    try:
        parsed = await ResumeParser(llm).parse(text)
        result = await JobMatcher(llm).analyze(
            job_description=SAMPLE_JOB_DESCRIPTION,
            resume_text=text,
            parsed_resume=parsed.model_dump(mode="json"),
        )
    finally:
        await llm.close()

    assert parsed.contact.name == "Jane Doe"
    assert parsed.contact.email == "jane.doe@example.com"
    assert {"python", "fastapi"} <= {s.name.casefold() for s in parsed.skills}
    assert parsed.experience[0].company == "Acme Corp"
    assert parsed.experience[0].is_current is True

    # Models may label a skill by the JD's wording ("3+ years of Python experience").
    assert any("python" in s.skill.casefold() for s in result.matching_skills)
    assert any("kubernetes" in s.skill.casefold() for s in result.missing_skills)
    assert result.score >= 60
