"""Job matching: the LLM assesses requirements; code verifies its quotes and computes the score.

Why not let the LLM score? A score computed from verified, per-requirement decisions is
repeatable, explainable (see `score_breakdown`) and testable, and can't drift with phrasing.
"""

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import LLMInvalidResponseError
from app.schemas.match import (
    MatchedSkill,
    MatchLLMOutput,
    MatchResult,
    MissingSkill,
    RelevantExperience,
    ScoreBreakdown,
)
from app.services.llm_client import LLMClient
from app.services.prompts import MATCH_PROMPT_VERSION, MATCH_SYSTEM_PROMPT, match_user_prompt

logger = logging.getLogger(__name__)

REQUIRED_WEIGHT = 0.8
PREFERRED_WEIGHT = 0.2
# If more than this share of the model's quotes can't be found, the answer is not trusted.
MAX_UNGROUNDED_RATIO = 0.5
ELLIPSIS = re.compile(r"\.\.\.|…")


# --- Grounding -----------------------------------------------------------------------------


def normalize_for_match(text: str) -> str:
    """Lower-case, unify unicode, and reduce all punctuation/whitespace runs to single spaces.

    PDF extraction and the model can disagree on bullets, dashes, quotes and line breaks;
    those differences shouldn't make a genuine quote fail.
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\W_]+", " ", text).strip()


def quote_in_source(quote: str | None, normalized_source: str) -> bool:
    """True if every '...'-separated fragment of `quote` appears in the (normalized) source."""
    if not quote:
        return False
    fragments = [normalize_for_match(f) for f in ELLIPSIS.split(quote)]
    fragments = [f for f in fragments if f]
    return bool(fragments) and all(f in normalized_source for f in fragments)


# --- Scoring -------------------------------------------------------------------------------


def compute_score(
    matched: list[MatchedSkill], missing: list[MissingSkill]
) -> tuple[int, ScoreBreakdown]:
    """Weighted share of requirements met: required 80%, preferred 20%.

    If the job lists only one kind of requirement, that kind carries the full weight.
    """
    req_matched = sum(1 for s in matched if s.importance == "required")
    pref_matched = sum(1 for s in matched if s.importance == "preferred")
    req_total = req_matched + sum(1 for s in missing if s.importance == "required")
    pref_total = pref_matched + sum(1 for s in missing if s.importance == "preferred")

    if req_total and pref_total:
        req_weight, pref_weight = REQUIRED_WEIGHT, PREFERRED_WEIGHT
    elif req_total:
        req_weight, pref_weight = 1.0, 0.0
    elif pref_total:
        req_weight, pref_weight = 0.0, 1.0
    else:
        req_weight, pref_weight = 0.0, 0.0

    ratio = 0.0
    if req_total:
        ratio += req_weight * req_matched / req_total
    if pref_total:
        ratio += pref_weight * pref_matched / pref_total

    breakdown = ScoreBreakdown(
        required_matched=req_matched,
        required_total=req_total,
        preferred_matched=pref_matched,
        preferred_total=pref_total,
        required_weight=req_weight,
        preferred_weight=pref_weight,
    )
    return round(100 * ratio), breakdown


# --- Validation of the LLM answer ----------------------------------------------------------


@dataclass
class ValidationOutcome:
    result: MatchResult
    checked: int = 0
    ungrounded: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def ungrounded_ratio(self) -> float:
        return self.ungrounded / self.checked if self.checked else 0.0


def build_result(
    output: MatchLLMOutput, *, job_description: str, resume_text: str
) -> ValidationOutcome:
    """Verify every quote, enforce consistency, and compute the score.

    - Requirement whose JD quote isn't in the JD → dropped (the model may have invented it).
    - Matched requirement whose resume quote isn't in the resume → downgraded to missing.
    - Duplicate requirements (same skill, case-insensitive) → first one kept.
    - Relevant experience whose quote isn't in the resume → dropped.
    """
    jd_norm = normalize_for_match(job_description)
    resume_norm = normalize_for_match(resume_text)
    matched: list[MatchedSkill] = []
    missing: list[MissingSkill] = []
    warnings: list[str] = []
    seen: set[str] = set()
    checked = ungrounded = 0

    for req in output.requirements:
        skill = req.skill.strip()
        key = skill.casefold()
        if not skill or key in seen:
            continue
        seen.add(key)

        checked += 1
        if not quote_in_source(req.jd_evidence, jd_norm):
            ungrounded += 1
            warnings.append(f"Dropped requirement '{skill}': quote not found in job description.")
            continue

        if req.status == "matched":
            checked += 1
            if quote_in_source(req.resume_evidence, resume_norm):
                matched.append(
                    MatchedSkill(
                        skill=skill,
                        importance=req.importance,
                        resume_evidence=(req.resume_evidence or "").strip(),
                        jd_evidence=req.jd_evidence.strip(),
                    )
                )
                continue
            ungrounded += 1
            warnings.append(
                f"Marked '{skill}' as missing: supporting quote not found in the resume."
            )
        missing.append(
            MissingSkill(
                skill=skill, importance=req.importance, jd_evidence=req.jd_evidence.strip()
            )
        )

    experience: list[RelevantExperience] = []
    for exp in output.relevant_experience:
        checked += 1
        if quote_in_source(exp.resume_evidence, resume_norm):
            experience.append(RelevantExperience.model_validate(exp.model_dump()))
        else:
            ungrounded += 1
            warnings.append(
                f"Dropped experience '{exp.title} at {exp.company}': quote not found in resume."
            )

    if not matched and not missing:
        warnings.append("No requirements could be identified in the job description.")

    score, breakdown = compute_score(matched, missing)
    result = MatchResult(
        job_title=output.job_title,
        score=score,
        score_breakdown=breakdown,
        matching_skills=matched,
        missing_skills=missing,
        relevant_experience=experience,
        explanation=output.explanation.strip(),
        warnings=warnings,
    )
    return ValidationOutcome(result=result, checked=checked, ungrounded=ungrounded)


# --- Service -------------------------------------------------------------------------------


class JobMatcher:
    prompt_version = MATCH_PROMPT_VERSION

    def __init__(self, llm: LLMClient, *, grounding_retries: int = 1) -> None:
        self.llm = llm
        self.grounding_retries = grounding_retries

    @property
    def model(self) -> str:
        return self.llm.model

    async def analyze(
        self,
        *,
        job_description: str,
        resume_text: str,
        parsed_resume: dict[str, Any],
        job_title: str | None = None,
    ) -> MatchResult:
        prompt = match_user_prompt(
            job_description=job_description,
            resume_text=resume_text,
            resume_json=json.dumps(parsed_resume, ensure_ascii=False),
        )
        for attempt in range(self.grounding_retries + 1):
            output = await self.llm.generate_structured(
                system=MATCH_SYSTEM_PROMPT, user=prompt, schema=MatchLLMOutput
            )
            outcome = build_result(output, job_description=job_description, resume_text=resume_text)
            logger.info(
                "match_grounding",
                extra={
                    "attempt": attempt + 1,
                    "checked": outcome.checked,
                    "ungrounded": outcome.ungrounded,
                },
            )
            if outcome.ungrounded_ratio <= MAX_UNGROUNDED_RATIO:
                result = outcome.result
                if job_title:  # the caller's title wins over the one the model read
                    result = result.model_copy(update={"job_title": job_title})
                return result
        raise LLMInvalidResponseError(
            "The AI response could not be verified against the resume and job description.",
            details={"reason": "ungrounded quotes"},
        )
