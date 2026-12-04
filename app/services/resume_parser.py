"""Turns extracted resume text into a validated `ParsedResume`."""

import re
from datetime import date

from app.schemas.resume import Experience, ParsedResume, ResumeExtraction, Skill
from app.services.llm_client import LLMClient
from app.services.prompts import RESUME_PROMPT_VERSION, RESUME_SYSTEM_PROMPT, resume_user_prompt


class ResumeParser:
    prompt_version = RESUME_PROMPT_VERSION

    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm

    @property
    def model(self) -> str:
        return self.llm.model

    async def parse(self, resume_text: str, *, today: date | None = None) -> ParsedResume:
        extraction = await self.llm.generate_structured(
            system=RESUME_SYSTEM_PROMPT,
            user=resume_user_prompt(resume_text),
            schema=ResumeExtraction,
        )
        parsed = clean_parsed_resume(
            ParsedResume.model_validate(extraction.model_dump(exclude={"total_years_experience"}))
        )
        # Computed, not asked of the model: date arithmetic is exact in code and a guess there.
        parsed.total_years_experience = total_years_experience(
            parsed.experience, today=today or date.today()
        )
        return parsed


# --- Years of experience -------------------------------------------------------------------

_DATE = re.compile(r"^\s*(\d{4})(?:-(\d{1,2}))?")


def _month_number(value: str | None, *, is_end: bool) -> int | None:
    """'2024-03' -> months since year 0. A year alone counts from January (start) or to
    December (end). Anything unparseable -> None."""
    if not value:
        return None
    match = _DATE.match(value)
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else (12 if is_end else 1)
    if not 1 <= month <= 12:
        return None
    return year * 12 + month - 1


def total_years_experience(experience: list[Experience], *, today: date) -> float | None:
    """Sum of the months covered by the roles, counting overlapping periods once.

    Months are inclusive (Jan-Mar = 3 months). A current role runs to `today`. Roles whose
    start, or end (when not current), can't be read are skipped; if none can be read -> None.
    """
    now = today.year * 12 + today.month - 1
    periods: list[tuple[int, int]] = []
    for role in experience:
        start = _month_number(role.start_date, is_end=False)
        end = now if role.is_current else _month_number(role.end_date, is_end=True)
        if start is None or end is None:
            continue
        end = min(end, now)
        if end >= start:
            periods.append((start, end))
    if not periods:
        return None

    merged: list[list[int]] = []
    for start, end in sorted(periods):
        if merged and start <= merged[-1][1] + 1:  # overlapping or back-to-back roles
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    months = sum(end - start + 1 for start, end in merged)
    return round(months / 12, 1)


def _clean_list(values: list[str]) -> list[str]:
    """Strip items, drop blanks, and remove case-insensitive duplicates (keeping the first)."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        item = value.strip()
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            result.append(item)
    return result


def _dedupe_skills(skills: list[Skill]) -> list[Skill]:
    seen: set[str] = set()
    result: list[Skill] = []
    for skill in skills:
        name = skill.name.strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            result.append(skill.model_copy(update={"name": name}))
    return result


def clean_parsed_resume(parsed: ParsedResume) -> ParsedResume:
    """Deterministic clean-up of LLM output: trims, de-duplicates and drops empty entries."""
    parsed = parsed.model_copy(deep=True)
    parsed.contact.links = _clean_list(parsed.contact.links)
    parsed.skills = _dedupe_skills(parsed.skills)
    parsed.certifications = _clean_list(parsed.certifications)
    parsed.education = [e for e in parsed.education if e.institution.strip()]
    parsed.experience = [e for e in parsed.experience if e.company.strip() or e.title.strip()]
    for exp in parsed.experience:
        exp.highlights = _clean_list(exp.highlights)
        exp.technologies = _clean_list(exp.technologies)
    parsed.projects = [p for p in parsed.projects if p.name.strip()]
    for project in parsed.projects:
        project.technologies = _clean_list(project.technologies)
    return parsed
