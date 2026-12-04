from datetime import date

import pytest

from app.core.errors import LLMRefusalError
from app.schemas.resume import Experience, ResumeExtraction, Skill
from app.services.prompts import RESUME_PROMPT_VERSION
from app.services.resume_parser import (
    ResumeParser,
    clean_parsed_resume,
    total_years_experience,
)
from tests.fakes import FakeLLMClient, sample_parsed_resume


async def test_parse_sends_resume_in_tags_and_returns_result() -> None:
    llm = FakeLLMClient()
    llm.push(sample_parsed_resume())
    parser = ResumeParser(llm)

    result = await parser.parse("Jane Doe\nPython developer", today=date(2026, 12, 4))

    assert result.contact.name == "Jane Doe"
    # Computed from the dates (Jul 2020 to Dec 2026 = 78 months, back-to-back roles), not 4.0.
    assert result.total_years_experience == 6.5
    call = llm.calls[0]
    assert call["schema"] is ResumeExtraction
    assert "total_years_experience" not in ResumeExtraction.model_fields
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

    cleaned = clean_parsed_resume(raw)

    assert [s.name for s in cleaned.skills].count("Python") == 1
    assert all(s.name.strip() for s in cleaned.skills)
    assert cleaned.certifications == ["AWS SAA"]
    assert cleaned.contact.links == ["github.com/janedoe"]
    assert cleaned.experience[0].technologies == ["FastAPI"]
    assert cleaned.projects == []


def test_clean_does_not_mutate_input() -> None:
    raw = sample_parsed_resume()
    raw.certifications = ["A", "a"]
    clean_parsed_resume(raw)
    assert raw.certifications == ["A", "a"]


# --- years of experience -------------------------------------------------------------------

TODAY = date(2026, 12, 4)


def _role(start: str | None, end: str | None = None, *, current: bool = False) -> Experience:
    return Experience(
        company="c",
        title="t",
        location=None,
        start_date=start,
        end_date=end,
        is_current=current,
        highlights=[],
        technologies=[],
    )


def test_years_add_up_separate_roles_with_gaps() -> None:
    """Five short roles: 4 + 6 + 3 + 3 + 3 = 19 months -> 1.6 years."""
    roles = [
        _role("2026-01", "2026-03"),
        _role("2025-09", "2025-11"),
        _role("2024-11", "2025-01"),
        _role("2024-01", "2024-06"),
        _role("2023-05", "2023-08"),
    ]
    assert total_years_experience(roles, today=TODAY) == 1.6


def test_overlapping_roles_count_once() -> None:
    roles = [_role("2024-01", "2024-12"), _role("2024-06", "2025-05")]  # Jan 2024 - May 2025
    assert total_years_experience(roles, today=TODAY) == 1.4  # 17 months


def test_current_role_runs_to_today() -> None:
    assert total_years_experience([_role("2025-12", current=True)], today=TODAY) == 1.1  # 13


def test_year_only_dates_cover_whole_years() -> None:
    assert total_years_experience([_role("2020", "2021")], today=TODAY) == 2.0


@pytest.mark.parametrize(
    "roles",
    [
        [],
        [_role(None, "2024-01")],  # no start
        [_role("2024-01")],  # ended, but no end date
        [_role("sometime", "later")],
        [_role("2024-13", "2024-14")],  # not real months
        [_role("2025-06", "2025-01")],  # ends before it starts
    ],
)
def test_unreadable_dates_give_none(roles: list[Experience]) -> None:
    assert total_years_experience(roles, today=TODAY) is None


def test_future_end_dates_are_capped_at_today() -> None:
    assert total_years_experience([_role("2026-01", "2027-12")], today=TODAY) == 1.0  # 12
