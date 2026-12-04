"""Resume schemas: the structured data the LLM extracts, and the API's request/response models."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import ResumeStatus

DATE_HINT = "Format YYYY-MM, or YYYY if only the year is known. Null if not stated."

SkillCategory = Literal[
    "programming_language",
    "framework_library",
    "database",
    "cloud_devops",
    "tool",
    "soft_skill",
    "other",
]


# --- LLM output ----------------------------------------------------------------------------


class Contact(BaseModel):
    name: str | None = Field(description="Candidate's full name.")
    email: str | None
    phone: str | None
    location: str | None = Field(description="City / region / country as written.")
    links: list[str] = Field(description="Profile or portfolio URLs (LinkedIn, GitHub, site).")


class Skill(BaseModel):
    name: str = Field(description="Skill as written, e.g. 'PostgreSQL', 'Team leadership'.")
    category: SkillCategory


class Education(BaseModel):
    institution: str
    degree: str | None = Field(description="e.g. 'B.Tech', 'MSc'.")
    field_of_study: str | None
    start_date: str | None = Field(description=DATE_HINT)
    end_date: str | None = Field(description=DATE_HINT)
    grade: str | None = Field(description="GPA / percentage / class, as written.")


class Experience(BaseModel):
    company: str
    title: str
    location: str | None
    start_date: str | None = Field(description=DATE_HINT)
    end_date: str | None = Field(description=DATE_HINT + " Null if current.")
    is_current: bool
    highlights: list[str] = Field(description="Achievements / responsibilities, one per item.")
    technologies: list[str] = Field(description="Technologies used in this role.")


class Project(BaseModel):
    name: str
    description: str | None
    technologies: list[str]
    link: str | None


class ResumeExtraction(BaseModel):
    """What the LLM extracts. Only facts present in the resume; missing data is null/empty."""

    contact: Contact
    summary: str | None = Field(description="Professional summary if the resume has one.")
    skills: list[Skill]
    education: list[Education]
    experience: list[Experience] = Field(description="Most recent first.")
    projects: list[Project]
    certifications: list[str]


class ParsedResume(ResumeExtraction):
    """The stored/returned resume: the extraction plus fields computed by the server."""

    total_years_experience: float | None = Field(
        default=None,
        description="Total professional experience in years, computed by the server from the "
        "experience dates (overlaps counted once). Null if the dates are too incomplete.",
    )


# --- API -----------------------------------------------------------------------------------


class ResumeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    original_filename: str
    status: ResumeStatus
    page_count: int
    file_size_bytes: int
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class ResumeDetail(ResumeSummary):
    parsed_data: ParsedResume | None
    error_message: str | None
    llm_model: str | None
    prompt_version: str | None


class ResumeList(BaseModel):
    items: list[ResumeSummary]
    total: int
    limit: int
    offset: int
