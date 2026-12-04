"""Upload validation and PDF text extraction.

Order of checks: size → content type + magic bytes → open → encryption → page count → text.
Extraction is CPU-bound and synchronous; callers run it in a thread pool.
"""

import hashlib
import io
import logging
import re
import unicodedata
from dataclasses import dataclass

from fastapi import UploadFile
from pypdf import PasswordType, PdfReader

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

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"
# The PDF spec allows the header to appear anywhere in the first 1024 bytes.
MAGIC_SEARCH_WINDOW = 1024
ALLOWED_CONTENT_TYPES = {"application/pdf", "application/x-pdf", "application/octet-stream"}
READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class ExtractedDocument:
    text: str
    page_count: int
    sha256: str
    size_bytes: int


async def read_upload(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload into memory, stopping as soon as it exceeds `max_bytes`."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(READ_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise FileTooLargeError(details={"max_bytes": max_bytes})
        chunks.append(chunk)
    if total == 0:
        raise EmptyFileError()
    return b"".join(chunks)


def validate_pdf_type(content_type: str | None, data: bytes) -> None:
    """Reject anything that is not declared as a PDF or does not start like one.

    The declared content type is easy to fake, so the magic bytes are always checked too.
    """
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared and declared not in ALLOWED_CONTENT_TYPES:
        raise UnsupportedFileTypeError(details={"content_type": declared})
    if PDF_MAGIC not in data[:MAGIC_SEARCH_WINDOW]:
        raise UnsupportedFileTypeError(details={"reason": "missing PDF header"})


def safe_filename(name: str | None, default: str = "resume.pdf") -> str:
    """Keep only the base name, drop control characters, and cap the length."""
    if not name:
        return default
    base = re.split(r"[\\/]", name)[-1]
    cleaned = "".join(ch for ch in base if unicodedata.category(ch)[0] != "C").strip()
    return cleaned[:255] or default


def normalize_text(raw: str) -> str:
    """Make extracted text compact and consistent without losing content."""
    text = raw.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFKC", text)
    # Re-join words hyphenated across line breaks: "develop-\nment" -> "development".
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class PdfExtractor:
    def __init__(self, *, max_pages: int, min_text_chars: int, max_text_chars: int) -> None:
        self.max_pages = max_pages
        self.min_text_chars = min_text_chars
        self.max_text_chars = max_text_chars

    def extract(self, data: bytes) -> ExtractedDocument:
        reader = self._open(data)
        try:
            page_count = len(reader.pages)
        except Exception as exc:  # pypdf parses lazily; a broken page tree fails here
            raise InvalidPdfError(details={"reason": "unreadable page tree"}) from exc
        if page_count == 0:
            raise InvalidPdfError(details={"reason": "no pages"})
        if page_count > self.max_pages:
            raise TooManyPagesError(details={"page_count": page_count, "max": self.max_pages})

        try:
            pages = [page.extract_text() or "" for page in reader.pages]
        except Exception as exc:
            logger.info("pdf_text_extraction_failed", extra={"error_type": type(exc).__name__})
            raise InvalidPdfError(details={"reason": "text extraction failed"}) from exc

        text = normalize_text("\n\n".join(pages))
        if len(text) < self.min_text_chars:
            raise NoExtractableTextError(
                details={"chars": len(text), "min_chars": self.min_text_chars}
            )
        if len(text) > self.max_text_chars:
            raise TextTooLongError(details={"chars": len(text), "max_chars": self.max_text_chars})

        return ExtractedDocument(
            text=text,
            page_count=page_count,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )

    @staticmethod
    def _open(data: bytes) -> PdfReader:
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
        except Exception as exc:
            raise InvalidPdfError() from exc

        if reader.is_encrypted:
            # Some PDFs only have an owner password (editing restrictions) and open with an
            # empty user password; those are fine. Anything else needs a password we don't have.
            try:
                result = reader.decrypt("")
            except Exception as exc:
                raise EncryptedPdfError() from exc
            if result == PasswordType.NOT_DECRYPTED:
                raise EncryptedPdfError()
        return reader
