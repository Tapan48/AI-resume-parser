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

# Qualifications (what the candidate must bring) carry the score: required vs preferred is
# split 80/20 among them. Job duties ("what you'll do") are things done after hiring, so they
# count for only a small share, and only when the job lists any.
REQUIRED_WEIGHT = 0.8
PREFERRED_WEIGHT = 0.2
RESPONSIBILITY_WEIGHT = 0.1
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


def _is_duty(item: MatchedSkill | MissingSkill) -> bool:
    return item.kind == "responsibility"


def _count(items: list[MatchedSkill] | list[MissingSkill], *, duty: bool, importance: str) -> int:
    if duty:
        return sum(1 for s in items if _is_duty(s))
    return sum(1 for s in items if not _is_duty(s) and s.importance == importance)


def group_weights(req_total: int, pref_total: int, duty_total: int) -> tuple[float, float, float]:
    """Each group's share of the score. Empty groups get 0 and the others absorb their share."""
    if req_total and pref_total:
        req_w, pref_w = REQUIRED_WEIGHT, PREFERRED_WEIGHT
    elif req_total:
        req_w, pref_w = 1.0, 0.0
    elif pref_total:
        req_w, pref_w = 0.0, 1.0
    else:
        req_w, pref_w = 0.0, 0.0

    has_qualifications = bool(req_total or pref_total)
    if has_qualifications and duty_total:
        duty_w, qual_share = RESPONSIBILITY_WEIGHT, 1.0 - RESPONSIBILITY_WEIGHT
    elif duty_total:
        duty_w, qual_share = 1.0, 0.0
    else:
        duty_w, qual_share = 0.0, 1.0
    return round(req_w * qual_share, 4), round(pref_w * qual_share, 4), duty_w


def compute_score(
    matched: list[MatchedSkill], missing: list[MissingSkill]
) -> tuple[int, ScoreBreakdown]:
    """Weighted share of requirements met.

    Qualifications: required 80% / preferred 20%. When the job also lists duties, those get
    10% of the score and qualifications the other 90%. A group the job doesn't have gives its
    weight to the others, so e.g. required-only qualifications carry the full score.
    """
    req_matched = _count(matched, duty=False, importance="required")
    pref_matched = _count(matched, duty=False, importance="preferred")
    duty_matched = _count(matched, duty=True, importance="")
    req_total = req_matched + _count(missing, duty=False, importance="required")
    pref_total = pref_matched + _count(missing, duty=False, importance="preferred")
    duty_total = duty_matched + _count(missing, duty=True, importance="")

    req_w, pref_w, duty_w = group_weights(req_total, pref_total, duty_total)
    ratio = 0.0
    for got, total, weight in (
        (req_matched, req_total, req_w),
        (pref_matched, pref_total, pref_w),
        (duty_matched, duty_total, duty_w),
    ):
        if total:
            ratio += weight * got / total

    breakdown = ScoreBreakdown(
        required_matched=req_matched,
        required_total=req_total,
        preferred_matched=pref_matched,
        preferred_total=pref_total,
        required_weight=req_w,
        preferred_weight=pref_w,
        responsibilities_matched=duty_matched,
        responsibilities_total=duty_total,
        responsibility_weight=duty_w,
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
                        kind=req.kind,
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
                skill=skill,
                importance=req.importance,
                kind=req.kind,
                jd_evidence=req.jd_evidence.strip(),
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
