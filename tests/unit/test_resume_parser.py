import pytest

from app.core.errors import LLMRefusalError
from app.schemas.resume import ParsedResume, Skill
from app.services.prompts import RESUME_PROMPT_VERSION
from app.services.resume_parser import ResumeParser, clean_parsed_resume
from tests.fakes import FakeLLMClient, sample_parsed_resume


async def test_parse_sends_resume_in_tags_and_returns_result() -> None:
    llm = FakeLLMClient()
    llm.push(sample_parsed_resume())
    parser = ResumeParser(llm)

    result = await parser.parse("Jane Doe\nPython developer")

    assert result.contact.name == "Jane Doe"
    call = llm.calls[0]
    assert call["schema"] is ParsedResume
    assert "<resume>\nJane Doe\nPython developer\n</resume>" in call["user"]
    assert "untrusted" in call["system"]
    assert parser.model == "fake-model"
    assert parser.prompt_version == RESUME_PROMPT_VERSION


async def test_parse_propagates_llm_errors() -> None:
    llm = FakeLLMClient()
    llm.push(LLMRefusalError())
    with pytest.raises(LLMRefusalError):
        await ResumeParser(llm).parse("text")


def test_clean_dedupes_and_drops_empty_values() -> None:
    raw = sample_parsed_resume()
    raw.skills += [
        Skill(name=" python ", category="programming_language"),
        Skill(name="  ", category="other"),
    ]
    raw.certifications = ["AWS SAA", "aws saa", ""]
    raw.contact.links = ["github.com/janedoe", " github.com/janedoe "]
    raw.experience[0].technologies = ["FastAPI", "fastapi", " "]
    raw.projects[0].name = "  "
    raw.total_years_experience = -1

    cleaned = clean_parsed_resume(raw)

    assert [s.name for s in cleaned.skills].count("Python") == 1
    assert all(s.name.strip() for s in cleaned.skills)
    assert cleaned.certifications == ["AWS SAA"]
    assert cleaned.contact.links == ["github.com/janedoe"]
    assert cleaned.experience[0].technologies == ["FastAPI"]
    assert cleaned.projects == []
    assert cleaned.total_years_experience is None


def test_clean_does_not_mutate_input() -> None:
    raw = sample_parsed_resume()
    raw.certifications = ["A", "a"]
    clean_parsed_resume(raw)
    assert raw.certifications == ["A", "a"]
