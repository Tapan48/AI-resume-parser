import json

import pytest

from app.core.errors import LLMInvalidResponseError
from app.schemas.match import MatchedSkill, MatchLLMOutput, MissingSkill
from app.services.job_matcher import (
    JobMatcher,
    build_result,
    compute_score,
    normalize_for_match,
    quote_in_source,
)
from app.services.prompts import MATCH_PROMPT_VERSION
from tests.fakes import (
    SAMPLE_JOB_DESCRIPTION,
    FakeLLMClient,
    sample_match_output,
    sample_parsed_resume,
)
from tests.pdf_factory import SAMPLE_RESUME_TEXT

# --- grounding helpers ---------------------------------------------------------------------


def test_normalize_ignores_case_punctuation_and_whitespace() -> None:
    assert (
        normalize_for_match("  Built REST-APIs,\n with  “FastAPI”! ")
        == "built rest apis with fastapi"
    )


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("Python, FastAPI, Django", True),
        ("python fastapi django", True),  # case and punctuation differences are fine
        ("Built REST APIs ... 2 million requests", True),  # ellipsis joins fragments
        ("Built REST APIs … per day", True),
        ("Kubernetes", False),
        ("Built GraphQL APIs", False),
        ("", False),
        (None, False),
        ("...", False),
    ],
)
def test_quote_in_source(quote: str | None, expected: bool) -> None:
    assert quote_in_source(quote, normalize_for_match(SAMPLE_RESUME_TEXT)) is expected


# --- scoring -------------------------------------------------------------------------------


def _matched(importance: str) -> MatchedSkill:
    return MatchedSkill.model_validate(
        {"skill": "x", "importance": importance, "resume_evidence": "r", "jd_evidence": "j"}
    )


def _missing(importance: str) -> MissingSkill:
    return MissingSkill.model_validate({"skill": "y", "importance": importance, "jd_evidence": "j"})


@pytest.mark.parametrize(
    ("matched", "missing", "expected"),
    [
        (["required"] * 4 + ["preferred"], ["preferred"], 90),  # 0.8*1 + 0.2*0.5
        (["required"], ["required"], 50),  # only required -> full weight
        (["preferred"], ["preferred", "preferred"], 33),  # only preferred -> full weight
        ([], ["required", "preferred"], 0),
        (["required", "preferred"], [], 100),
        ([], [], 0),  # nothing to assess
    ],
)
def test_compute_score(matched: list[str], missing: list[str], expected: int) -> None:
    score, breakdown = compute_score([_matched(i) for i in matched], [_missing(i) for i in missing])
    assert score == expected
    assert breakdown.required_total + breakdown.preferred_total == len(matched) + len(missing)


# --- build_result --------------------------------------------------------------------------


def _build(output: MatchLLMOutput):  # type: ignore[no-untyped-def]
    return build_result(
        output, job_description=SAMPLE_JOB_DESCRIPTION, resume_text=SAMPLE_RESUME_TEXT
    )


def test_grounded_output_is_kept_and_scored() -> None:
    outcome = _build(sample_match_output())
    result = outcome.result
    assert result.score == 90
    assert [s.skill for s in result.matching_skills] == [
        "Python",
        "FastAPI",
        "PostgreSQL",
        "Docker",
        "AWS",
    ]
    assert [s.skill for s in result.missing_skills] == ["Kubernetes"]
    assert len(result.relevant_experience) == 1
    assert result.warnings == []
    assert outcome.ungrounded == 0


def test_invented_requirement_is_dropped() -> None:
    output = sample_match_output()
    output.requirements[0].jd_evidence = "10 years of Rust experience"
    result = _build(output).result
    assert "Python" not in {s.skill for s in result.matching_skills + result.missing_skills}
    assert any("Python" in w for w in result.warnings)


def test_match_with_unverified_resume_quote_becomes_missing() -> None:
    output = sample_match_output()
    output.requirements[3].resume_evidence = "Certified Docker Captain"
    result = _build(output).result
    assert "Docker" in {s.skill for s in result.missing_skills}
    assert "Docker" not in {s.skill for s in result.matching_skills}
    assert result.score < 90


def test_matched_without_evidence_becomes_missing() -> None:
    output = sample_match_output()
    output.requirements[0].resume_evidence = None
    assert "Python" in {s.skill for s in _build(output).result.missing_skills}


def test_duplicate_requirements_are_merged() -> None:
    output = sample_match_output()
    output.requirements.append(output.requirements[0].model_copy(update={"skill": " python "}))
    result = _build(output).result
    names = [s.skill.casefold() for s in result.matching_skills + result.missing_skills]
    assert names.count("python") == 1


def test_unverified_experience_is_dropped() -> None:
    output = sample_match_output()
    output.relevant_experience[0].resume_evidence = "CTO at Google"
    result = _build(output).result
    assert result.relevant_experience == []
    assert result.warnings


def test_no_requirements_gives_zero_and_warning() -> None:
    output = sample_match_output()
    output.requirements = []
    result = _build(output).result
    assert result.score == 0
    assert "No requirements" in result.warnings[0]


# --- JobMatcher ----------------------------------------------------------------------------


async def _analyze(llm: FakeLLMClient, job_title: str | None = None):  # type: ignore[no-untyped-def]
    return await JobMatcher(llm).analyze(
        job_description=SAMPLE_JOB_DESCRIPTION,
        resume_text=SAMPLE_RESUME_TEXT,
        parsed_resume=sample_parsed_resume().model_dump(mode="json"),
        job_title=job_title,
    )


def _ungrounded_output() -> MatchLLMOutput:
    output = sample_match_output()
    for req in output.requirements:
        req.jd_evidence = "made up quote"
    return output


async def test_analyze_sends_all_inputs_in_tags() -> None:
    llm = FakeLLMClient()
    llm.push(sample_match_output())
    result = await _analyze(llm)

    assert result.score == 90
    user = llm.calls[0]["user"]
    assert "<job_description>" in user and "Zeta" in user
    assert "<resume_text>" in user and "Acme Corp" in user
    resume_json = user.split("<resume_json>\n")[1].split("\n</resume_json>")[0]
    assert json.loads(resume_json)["contact"]["name"] == "Jane Doe"
    assert llm.calls[0]["schema"] is MatchLLMOutput
    assert JobMatcher(llm).prompt_version == MATCH_PROMPT_VERSION


async def test_caller_job_title_overrides_model_title() -> None:
    llm = FakeLLMClient()
    llm.push(sample_match_output())
    assert (await _analyze(llm, job_title="Platform Engineer")).job_title == "Platform Engineer"


async def test_ungrounded_answer_is_retried_once() -> None:
    llm = FakeLLMClient()
    llm.push(_ungrounded_output(), sample_match_output())
    result = await _analyze(llm)
    assert result.score == 90
    assert len(llm.calls) == 2


async def test_ungrounded_twice_raises() -> None:
    llm = FakeLLMClient()
    llm.push(_ungrounded_output(), _ungrounded_output())
    with pytest.raises(LLMInvalidResponseError):
        await _analyze(llm)
