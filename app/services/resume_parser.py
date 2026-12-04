"""Turns extracted resume text into a validated `ParsedResume`."""

from app.schemas.resume import ParsedResume, Skill
from app.services.llm_client import LLMClient
from app.services.prompts import RESUME_PROMPT_VERSION, RESUME_SYSTEM_PROMPT, resume_user_prompt


class ResumeParser:
    prompt_version = RESUME_PROMPT_VERSION

    def __init__(self, llm: LLMClient) -> None:
        self.llm = llm

    @property
    def model(self) -> str:
        return self.llm.model

    async def parse(self, resume_text: str) -> ParsedResume:
        parsed = await self.llm.generate_structured(
            system=RESUME_SYSTEM_PROMPT,
            user=resume_user_prompt(resume_text),
            schema=ParsedResume,
        )
        return clean_parsed_resume(parsed)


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
    if parsed.total_years_experience is not None and parsed.total_years_experience < 0:
        parsed.total_years_experience = None
    return parsed
