import uuid
from typing import Any

import pytest
from httpx import AsyncClient, Response

from app.core.errors import LLMRefusalError, LLMUnavailableError
from tests.fakes import FakeLLMClient, sample_parsed_resume
from tests.pdf_factory import (
    make_blank_pdf,
    make_corrupt_pdf,
    make_encrypted_pdf,
    make_text_pdf,
)

URL = "/api/v1/resumes"


async def upload(
    client: AsyncClient,
    data: bytes,
    filename: str = "jane.pdf",
    content_type: str = "application/pdf",
) -> Response:
    return await client.post(URL, files={"file": (filename, data, content_type)})


def error_code(response: Response) -> Any:
    return response.json()["error"]["code"]


# --- upload: happy path --------------------------------------------------------------------


async def test_upload_parses_and_stores_resume(
    client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    fake_llm.push(sample_parsed_resume())

    response = await upload(client, make_text_pdf())

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "parsed"
    assert body["original_filename"] == "jane.pdf"
    assert body["page_count"] == 1
    assert body["parsed_data"]["contact"]["name"] == "Jane Doe"
    assert body["llm_model"] == "fake-model"
    assert body["prompt_version"] == "resume-v1"
    assert "Jane Doe" in fake_llm.calls[0]["user"]

    fetched = await client.get(f"{URL}/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["parsed_data"] == body["parsed_data"]


async def test_identical_file_is_deduplicated(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    fake_llm.push(sample_parsed_resume())
    pdf = make_text_pdf()

    first = await upload(client, pdf)
    second = await upload(client, pdf, filename="copy.pdf")

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(fake_llm.calls) == 1  # the LLM was not called again


async def test_filename_is_sanitized(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    fake_llm.push(sample_parsed_resume())
    response = await upload(client, make_text_pdf(), filename="../../etc/cv.pdf")
    assert response.json()["original_filename"] == "cv.pdf"


# --- upload: validation errors -------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "content_type", "status", "code"),
    [
        (b"", "application/pdf", 400, "EMPTY_FILE"),
        (make_text_pdf(), "text/plain", 415, "UNSUPPORTED_FILE_TYPE"),
        (b"plain text renamed to pdf", "application/pdf", 415, "UNSUPPORTED_FILE_TYPE"),
        (make_corrupt_pdf(), "application/pdf", 422, "INVALID_PDF"),
        (make_encrypted_pdf(), "application/pdf", 422, "ENCRYPTED_PDF"),
        (make_blank_pdf(), "application/pdf", 422, "NO_EXTRACTABLE_TEXT"),
        (make_text_pdf(pages=11), "application/pdf", 422, "TOO_MANY_PAGES"),
    ],
)
async def test_upload_rejects_bad_files(
    client: AsyncClient,
    fake_llm: FakeLLMClient,
    data: bytes,
    content_type: str,
    status: int,
    code: str,
) -> None:
    response = await upload(client, data, content_type=content_type)
    assert response.status_code == status
    assert error_code(response) == code
    assert fake_llm.calls == []  # invalid files never reach the LLM
    assert (await client.get(URL)).json()["total"] == 0  # and are not stored


async def test_upload_rejects_oversized_file(client: AsyncClient) -> None:
    response = await upload(client, b"%PDF-1.7" + b"0" * (5 * 1024 * 1024))
    assert response.status_code == 413
    assert error_code(response) == "FILE_TOO_LARGE"


async def test_upload_requires_a_file(client: AsyncClient) -> None:
    response = await client.post(URL)
    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"


# --- upload: LLM failures and reparse ------------------------------------------------------


@pytest.mark.parametrize(
    ("llm_error", "status", "code"),
    [
        (LLMUnavailableError(), 503, "LLM_UNAVAILABLE"),
        (LLMRefusalError(), 422, "LLM_REFUSAL"),
    ],
)
async def test_llm_failure_marks_resume_failed(
    client: AsyncClient,
    fake_llm: FakeLLMClient,
    llm_error: Exception,
    status: int,
    code: str,
) -> None:
    fake_llm.push(llm_error)

    response = await upload(client, make_text_pdf())

    assert response.status_code == status
    assert error_code(response) == code
    resume_id = response.json()["error"]["details"]["resume_id"]
    stored = (await client.get(f"{URL}/{resume_id}")).json()
    assert stored["status"] == "failed"
    assert stored["error_code"] == code
    assert stored["parsed_data"] is None


async def test_reparse_recovers_failed_resume(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    fake_llm.push(LLMUnavailableError(), sample_parsed_resume())
    failed = await upload(client, make_text_pdf())
    resume_id = failed.json()["error"]["details"]["resume_id"]

    response = await client.post(f"{URL}/{resume_id}/reparse")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "parsed"
    assert body["error_code"] is None
    assert body["parsed_data"]["contact"]["name"] == "Jane Doe"


async def test_failed_resume_is_not_used_for_dedupe(
    client: AsyncClient, fake_llm: FakeLLMClient
) -> None:
    fake_llm.push(LLMUnavailableError(), sample_parsed_resume())
    pdf = make_text_pdf()
    await upload(client, pdf)
    retry = await upload(client, pdf)
    assert retry.status_code == 201
    assert retry.json()["status"] == "parsed"


# --- list / get / delete -------------------------------------------------------------------


async def test_list_resumes_paginates(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    for i in range(3):
        fake_llm.push(sample_parsed_resume())
        await upload(client, make_text_pdf(text=f"Candidate {i}\n" + "Python developer. " * 20))

    page = (await client.get(URL, params={"limit": 2, "offset": 0})).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert "parsed_data" not in page["items"][0]  # summaries only

    rest = (await client.get(URL, params={"limit": 2, "offset": 2})).json()
    assert len(rest["items"]) == 1


async def test_list_validates_query_params(client: AsyncClient) -> None:
    response = await client.get(URL, params={"limit": 0})
    assert response.status_code == 422


async def test_get_unknown_resume_is_404(client: AsyncClient) -> None:
    response = await client.get(f"{URL}/{uuid.uuid4()}")
    assert response.status_code == 404
    assert error_code(response) == "RESUME_NOT_FOUND"


async def test_get_with_invalid_uuid_is_422(client: AsyncClient) -> None:
    response = await client.get(f"{URL}/not-a-uuid")
    assert response.status_code == 422


async def test_delete_resume(client: AsyncClient, fake_llm: FakeLLMClient) -> None:
    fake_llm.push(sample_parsed_resume())
    resume_id = (await upload(client, make_text_pdf())).json()["id"]

    assert (await client.delete(f"{URL}/{resume_id}")).status_code == 204
    assert (await client.get(f"{URL}/{resume_id}")).status_code == 404
    assert (await client.delete(f"{URL}/{resume_id}")).status_code == 404
