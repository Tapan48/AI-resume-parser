"""Match schemas: what the LLM returns, the validated result we store, and the API models."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Importance = Literal["required", "preferred"]
# A qualification is something the candidate must bring; a responsibility is a duty of the job.
RequirementKind = Literal["qualification", "responsibility"]

QUOTE_HINT = "Exact, verbatim quote (copied character for character), at most ~200 characters."


# --- LLM output ----------------------------------------------------------------------------


class RequirementAssessment(BaseModel):
    """One requirement from the job description and whether the resume shows it."""

    skill: str = Field(
        description="Short name of the skill, technology or qualification, e.g. 'PostgreSQL', "
        "'5+ years backend experience', 'Bachelor's in CS'."
    )
    kind: RequirementKind = Field(
        description="'qualification' for something the candidate must already have (skill, "
        "tool, knowledge, years of experience, degree), usually listed under Requirements / "
        "Qualifications / What you bring. 'responsibility' for a duty of the job, usually listed "
        "under Responsibilities / What you'll do."
    )
    importance: Importance = Field(
        description="'preferred' if the job description marks it as nice-to-have / bonus / "
        "preferred; otherwise 'required'."
    )
    jd_evidence: str = Field(description="Quote from the job description. " + QUOTE_HINT)
    status: Literal["matched", "missing"]
    resume_evidence: str | None = Field(
        description="When matched: quote from the resume text proving it. " + QUOTE_HINT + " "
        "Null when missing."
    )


class ExperienceAssessment(BaseModel):
    title: str
    company: str
    relevance: str = Field(description="One sentence on why this role is relevant to the job.")
    resume_evidence: str = Field(description="Quote from the resume text. " + QUOTE_HINT)


class MatchLLMOutput(BaseModel):
    job_title: str | None = Field(description="Job title from the job description, if stated.")
    requirements: list[RequirementAssessment] = Field(
        description="Every distinct requirement in the job description, each once."
    )
    relevant_experience: list[ExperienceAssessment] = Field(
        description="Roles from the resume relevant to this job. Empty if none."
    )
    explanation: str = Field(
        description="At most ~120 words: overall fit, strongest matches and key gaps, citing "
        "specifics. No numeric score."
    )


# --- Validated result (stored as JSONB) ----------------------------------------------------


class MatchedSkill(BaseModel):
    skill: str
    importance: Importance
    kind: RequirementKind = "qualification"  # default keeps results stored before v2 valid
    resume_evidence: str
    jd_evidence: str


class MissingSkill(BaseModel):
    skill: str
    importance: Importance
    kind: RequirementKind = "qualification"
    jd_evidence: str


class RelevantExperience(BaseModel):
    title: str
    company: str
    relevance: str
    resume_evidence: str


class ScoreBreakdown(BaseModel):
    """Required/preferred count qualifications only; job duties are counted separately.

    Each weight is that group's share of the final score (they add up to 1 when any group has
    items). The responsibility fields default to 0 so results stored before v2 stay valid.
    """

    required_matched: int
    required_total: int
    preferred_matched: int
    preferred_total: int
    required_weight: float
    preferred_weight: float
    responsibilities_matched: int = 0
    responsibilities_total: int = 0
    responsibility_weight: float = 0.0


class MatchResult(BaseModel):
    job_title: str | None
    score: int = Field(ge=0, le=100, description="Computed in code from the requirements.")
    score_breakdown: ScoreBreakdown
    matching_skills: list[MatchedSkill]
    missing_skills: list[MissingSkill]
    relevant_experience: list[RelevantExperience]
    explanation: str
    warnings: list[str] = Field(
        description="Items the server removed or downgraded because their quotes were not found."
    )


# --- API -----------------------------------------------------------------------------------


class MatchCreate(BaseModel):
    resume_id: uuid.UUID
    job_description: str = Field(description="Full job description text.")
    job_title: str | None = Field(default=None, max_length=255)

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "resume_id": "3f1c2e9a-6b1d-4d8e-9a57-2f0b1c7d8e90",
                    "job_title": "Backend Engineer",
                    "job_description": "We are hiring a Backend Engineer. Requirements: 3+ years "
                    "of Python, FastAPI or Django, PostgreSQL, Docker. Nice to have: AWS, "
                    "Kubernetes.",
                }
            ]
        }
    )


class MatchSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    resume_id: uuid.UUID
    job_title: str | None
    match_score: int
    llm_model: str
    prompt_version: str
    created_at: datetime


class MatchDetail(MatchSummary):
    job_description: str
    result: MatchResult


class MatchList(BaseModel):
    items: list[MatchSummary]
    total: int
    limit: int
    offset: int
