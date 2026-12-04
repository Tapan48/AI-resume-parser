"""Builds PDF test fixtures in code, so no binary files are committed."""

import io

from fpdf import FPDF
from pypdf import PdfReader, PdfWriter

SAMPLE_RESUME_TEXT = """Jane Doe
jane.doe@example.com | Bengaluru, India | github.com/janedoe

Summary
Backend engineer with 4 years of experience building Python APIs.

Skills
Python, FastAPI, Django, PostgreSQL, Docker, AWS, Redis, REST APIs, Git

Experience
Senior Backend Engineer, Acme Corp (2022-03 to present)
- Built REST APIs with FastAPI and PostgreSQL serving 2 million requests per day.
- Led migration of services to Docker and AWS ECS.

Backend Developer, Beta Labs (2020-07 to 2022-02)
- Developed Django applications and Celery workers.

Education
B.Tech in Computer Science, National Institute of Technology, 2016-2020

Projects
Resume Parser: FastAPI service that extracts structured data from resumes using an LLM.
"""


def make_text_pdf(text: str = SAMPLE_RESUME_TEXT, pages: int = 1) -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for _ in range(pages):
        pdf.add_page()
        pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


def make_blank_pdf(pages: int = 1) -> bytes:
    """A valid PDF with no text, like a scanned image-only resume."""
    pdf = FPDF()
    for _ in range(pages):
        pdf.add_page()
    return bytes(pdf.output())


def make_encrypted_pdf(user_password: str = "secret", owner_password: str = "owner") -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_text_pdf())))
    writer.encrypt(user_password=user_password, owner_password=owner_password, algorithm="AES-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def make_corrupt_pdf() -> bytes:
    """Starts like a PDF but the body is garbage."""
    return b"%PDF-1.7\n" + b"\x00garbage-not-a-real-pdf" * 50
