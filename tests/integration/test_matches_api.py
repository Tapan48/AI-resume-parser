import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.errors import LLMUnavailableError
from tests.fakes import (
    SAMPLE_JOB_DESCRIPTION,
    FakeLLMClient,
    sample_match_output,
    sample_parsed_resume,
)
from tests.pdf_factory import make_text_pdf


async def parsed_resume_id(client: AsyncClient, fake_llm: FakeLLMClient) -> str:
    fake_llm.push(sample_parsed_resume())
    response = await client.post(
        "/api/v1/resumes", files={"file": ("jane.pdf", make_text_pdf(), "application/pdf")}
    )
    assert response.status_code == 201
    resume_id: str = response.json()["id"]
    return resume_id


async def create_match(client: AsyncClient, **body: Any) -> Any:
    body.setdefault("job_description", SAMPLE_JOB_DESCRIPTION)
    return await client.post("/api/v1/matches", json=body)


async def test_create_match(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    fake_llm.push(sample_match_output())

    response = await create_match(client, resume_id=resume_id)

    assert response.status_code == 201
    body = response.json()
    assert body["resume_id"] == resume_id
    assert body["match_score"] == 90
    assert body["job_title"] == "Backend Engineer"
    assert body["prompt_version"] == "match-v2"
    result = body["result"]
    assert result["score"] == 90
    assert result["score_breakdown"]["required_matched"] == 4
    assert {s["skill"] for s in result["missing_skills"]} == {"Kubernetes"}
    assert result["matching_skills"][0]["resume_evidence"]
    assert result["explanation"]

    fetched = await client.get(f"/api/v1/matches/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == body


async def test_list_matches_for_resume(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    for _ in range(2):
        fake_llm.push(sample_match_output())
        await create_match(client, resume_id=resume_id)

    response = await client.get(f"/api/v1/resumes/{resume_id}/matches", params={"limit": 1})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert len(body["items"]) == 1
    assert body["items"][0]["match_score"] == 90


async def test_deleting_resume_deletes_matches(
    client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    fake_llm.push(sample_match_output())
    match_id = (await create_match(client, resume_id=resume_id)).json()["id"]

    await client.delete(f"/api/v1/resumes/{resume_id}")
    assert (await client.get(f"/api/v1/matches/{match_id}")).status_code == 404


@pytest.mark.parametrize(
    ("job_description", "code"),
    [
        ("too short", "INVALID_JOB_DESCRIPTION"),
        ("   " + "x" * 10 + "   ", "INVALID_JOB_DESCRIPTION"),  # whitespace doesn't count
        ("x" * 20_001, "INVALID_JOB_DESCRIPTION"),
    ],
)
async def test_job_description_length_is_validated(
    client: AsyncClient, fake_llm: FakeLLMClient, job_description: str, code: str
) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    response = await create_match(client, resume_id=resume_id, job_description=job_description)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert len(fake_llm.calls) == 1  # only the resume parse; matching never called the LLM


async def test_missing_fields_are_validation_errors(client: AsyncClient) -> None:
    response = await client.post("/api/v1/matches", json={"job_description": "x" * 100})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_unknown_resume_is_404(client: AsyncClient) -> None:
    response = await create_match(client, resume_id=str(uuid.uuid4()))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RESUME_NOT_FOUND"


async def test_unparsed_resume_is_409(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    fake_llm.push(LLMUnavailableError())
    failed = await client.post(
        "/api/v1/resumes", files={"file": ("jane.pdf", make_text_pdf(), "application/pdf")}
    )
    resume_id = failed.json()["error"]["details"]["resume_id"]

    response = await create_match(client, resume_id=resume_id)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RESUME_NOT_PARSED"


async def test_llm_failure_is_reported_and_nothing_stored(
    client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    resume_id = await parsed_resume_id(client, fake_llm)
    fake_llm.push(LLMUnavailableError())

    response = await create_match(client, resume_id=resume_id)

    assert response.status_code == 503
    listed = await client.get(f"/api/v1/resumes/{resume_id}/matches")
    assert listed.json()["total"] == 0


async def test_unknown_match_is_404(client: AsyncClient) -> None:
    response = await client.get(f"/api/v1/matches/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "MATCH_NOT_FOUND"


async def test_list_matches_for_unknown_resume_is_404(client: AsyncClient) -> None:
    response = await client.get(f"/api/v1/resumes/{uuid.uuid4()}/matches")
    assert response.status_code == 404
