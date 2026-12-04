import hashlib

import pytest
from starlette.datastructures import UploadFile

from app.core.errors import (
    EmptyFileError,
    EncryptedPdfError,
    FileTooLargeError,
    InvalidPdfError,
    NoExtractableTextError,
    TextTooLongError,
    TooManyPagesError,
    UnsupportedFileTypeError,
)
from app.services.pdf_extractor import (
    PdfExtractor,
    normalize_text,
    read_upload,
    safe_filename,
    validate_pdf_type,
)
from tests.pdf_factory import (
    make_blank_pdf,
    make_corrupt_pdf,
    make_encrypted_pdf,
    make_text_pdf,
)


@pytest.fixture
def extractor() -> PdfExtractor:
    return PdfExtractor(max_pages=3, min_text_chars=100, max_text_chars=50_000)


# --- extraction --------------------------------------------------------------------------


def test_extracts_text_from_valid_pdf(extractor: PdfExtractor) -> None:
    data = make_text_pdf()
    doc = extractor.extract(data)
    assert "Jane Doe" in doc.text
    assert "FastAPI" in doc.text
    assert doc.page_count == 1
    assert doc.size_bytes == len(data)
    assert doc.sha256 == hashlib.sha256(data).hexdigest()


def test_blank_pdf_has_no_extractable_text(extractor: PdfExtractor) -> None:
    with pytest.raises(NoExtractableTextError) as exc_info:
        extractor.extract(make_blank_pdf())
    assert exc_info.value.details["chars"] == 0


def test_too_many_pages(extractor: PdfExtractor) -> None:
    with pytest.raises(TooManyPagesError):
        extractor.extract(make_text_pdf(pages=4))


def test_text_too_long() -> None:
    small_limit = PdfExtractor(max_pages=3, min_text_chars=10, max_text_chars=200)
    with pytest.raises(TextTooLongError):
        small_limit.extract(make_text_pdf())


def test_corrupt_pdf_is_invalid(extractor: PdfExtractor) -> None:
    with pytest.raises(InvalidPdfError):
        extractor.extract(make_corrupt_pdf())


def test_truncated_pdf_is_invalid(extractor: PdfExtractor) -> None:
    data = make_text_pdf()
    with pytest.raises((InvalidPdfError, NoExtractableTextError)):
        extractor.extract(data[: len(data) // 3])


def test_password_protected_pdf_is_rejected(extractor: PdfExtractor) -> None:
    with pytest.raises(EncryptedPdfError):
        extractor.extract(make_encrypted_pdf(user_password="secret"))


def test_owner_password_only_pdf_is_readable(extractor: PdfExtractor) -> None:
    doc = extractor.extract(make_encrypted_pdf(user_password=""))
    assert "Jane Doe" in doc.text


# --- type validation -----------------------------------------------------------------------


def test_accepts_pdf_content_types() -> None:
    data = make_text_pdf()
    for content_type in ("application/pdf", "application/octet-stream", None, ""):
        validate_pdf_type(content_type, data)


def test_rejects_wrong_content_type() -> None:
    with pytest.raises(UnsupportedFileTypeError):
        validate_pdf_type("text/plain", make_text_pdf())


def test_rejects_non_pdf_bytes_even_with_pdf_content_type() -> None:
    with pytest.raises(UnsupportedFileTypeError):
        validate_pdf_type("application/pdf", b"just some text renamed to .pdf")


# --- upload reading ------------------------------------------------------------------------


async def _upload(data: bytes) -> UploadFile:
    import io

    return UploadFile(file=io.BytesIO(data), filename="cv.pdf")


async def test_read_upload_returns_bytes() -> None:
    assert await read_upload(await _upload(b"%PDF-1.7 abc"), max_bytes=100) == b"%PDF-1.7 abc"


async def test_read_upload_rejects_empty_file() -> None:
    with pytest.raises(EmptyFileError):
        await read_upload(await _upload(b""), max_bytes=100)


async def test_read_upload_rejects_oversized_file() -> None:
    with pytest.raises(FileTooLargeError):
        await read_upload(await _upload(b"x" * 101), max_bytes=100)


# --- helpers -------------------------------------------------------------------------------


def test_normalize_text() -> None:
    raw = "Senior   Engineer\r\n\r\n\r\n\r\nBuilt  develop-\nment\x00 tools\t\there  "
    assert normalize_text(raw) == "Senior Engineer\n\nBuilt development tools here"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("cv.pdf", "cv.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\cv.pdf", "cv.pdf"),
        ("bad\nname\x00.pdf", "badname.pdf"),
        (None, "resume.pdf"),
        ("", "resume.pdf"),
        ("a" * 300 + ".pdf", "a" * 255),
    ],
)
def test_safe_filename(name: str | None, expected: str) -> None:
    assert safe_filename(name) == expected
