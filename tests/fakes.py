"""Test doubles and sample data."""

from collections import deque
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel

from app.schemas.match import ExperienceAssessment, MatchLLMOutput, RequirementAssessment
from app.schemas.resume import Contact, Education, Experience, ParsedResume, Project, Skill

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class SentEmail:
    to: str
    subject: str
    body: str


class FakeMailer:
    """Records emails instead of sending them. Queue exceptions in `failures` to fail sends."""

    def __init__(self) -> None:
        self.sent: list[SentEmail] = []
        self.failures: deque[BaseException] = deque()

    async def send(self, *, to: str, subject: str, body: str) -> None:
        if self.failures:
            raise self.failures.popleft()
        self.sent.append(SentEmail(to=to, subject=subject, body=body))


class FakeLLMClient:
    """Returns queued results in order. Queue a BaseModel to return it, or an exception to raise.

    A queued dict is validated against the requested schema, like real JSON output would be.
    """

    def __init__(self, model: str = "fake-model") -> None:
        self.model = model
        self.queue: deque[Any] = deque()
        self.calls: list[dict[str, Any]] = []

    def push(self, *items: Any) -> None:
        self.queue.extend(items)

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if not self.queue:
            raise AssertionError("FakeLLMClient called with nothing queued")
        item = self.queue.popleft()
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, dict):
            return schema.model_validate(item)
        assert isinstance(item, schema), f"queued {type(item).__name__}, wanted {schema.__name__}"
        return item

    async def close(self) -> None:
        pass


def sample_parsed_resume() -> ParsedResume:
    """Matches tests.pdf_factory.SAMPLE_RESUME_TEXT."""
    return ParsedResume(
        contact=Contact(
            name="Jane Doe",
            email="jane.doe@example.com",
            phone=None,
            location="Bengaluru, India",
            links=["github.com/janedoe"],
        ),
        summary="Backend engineer with 4 years of experience building Python APIs.",
        skills=[
            Skill(name="Python", category="programming_language"),
            Skill(name="FastAPI", category="framework_library"),
            Skill(name="Django", category="framework_library"),
            Skill(name="PostgreSQL", category="database"),
            Skill(name="Docker", category="cloud_devops"),
            Skill(name="AWS", category="cloud_devops"),
            Skill(name="Redis", category="database"),
        ],
        education=[
            Education(
                institution="National Institute of Technology",
                degree="B.Tech",
                field_of_study="Computer Science",
                start_date="2016",
                end_date="2020",
                grade=None,
            )
        ],
        experience=[
            Experience(
                company="Acme Corp",
                title="Senior Backend Engineer",
                location=None,
                start_date="2022-03",
                end_date=None,
                is_current=True,
                highlights=[
                    "Built REST APIs with FastAPI and PostgreSQL serving 2 million requests "
                    "per day."
                ],
                technologies=["FastAPI", "PostgreSQL", "Docker", "AWS"],
            ),
            Experience(
                company="Beta Labs",
                title="Backend Developer",
                location=None,
                start_date="2020-07",
                end_date="2022-02",
                is_current=False,
                highlights=["Developed Django applications and Celery workers."],
                technologies=["Django", "Celery"],
            ),
        ],
        projects=[
            Project(
                name="Resume Parser",
                description="FastAPI service that extracts structured data from resumes.",
                technologies=["FastAPI"],
                link=None,
            )
        ],
        certifications=[],
        total_years_experience=4.0,
    )


SAMPLE_JOB_DESCRIPTION = """Backend Engineer at Zeta

We are looking for a backend engineer to build our APIs.

Requirements:
- 3+ years of Python experience
- Strong knowledge of FastAPI or Django
- Experience with PostgreSQL
- Docker

Nice to have: Kubernetes, AWS.
"""


def sample_match_output() -> MatchLLMOutput:
    """Grounded against SAMPLE_JOB_DESCRIPTION and tests.pdf_factory.SAMPLE_RESUME_TEXT.

    Required 4/4 matched, preferred 1/2 matched -> score 0.8 * 1 + 0.2 * 0.5 = 90.
    """

    def req(
        skill: str, importance: str, jd: str, resume: str | None = None
    ) -> RequirementAssessment:
        return RequirementAssessment.model_validate(
            {
                "skill": skill,
                "kind": "qualification",
                "importance": importance,
                "jd_evidence": jd,
                "status": "matched" if resume else "missing",
                "resume_evidence": resume,
            }
        )

    return MatchLLMOutput(
        job_title="Backend Engineer",
        requirements=[
            req(
                "Python",
                "required",
                "3+ years of Python experience",
                "Backend engineer with 4 years of experience building Python APIs.",
            ),
            req(
                "FastAPI",
                "required",
                "Strong knowledge of FastAPI or Django",
                "Built REST APIs with FastAPI and PostgreSQL",
            ),
            req("PostgreSQL", "required", "Experience with PostgreSQL", "Django, PostgreSQL"),
            req("Docker", "required", "Docker", "Led migration of services to Docker"),
            req("Kubernetes", "preferred", "Nice to have: Kubernetes"),
            req("AWS", "preferred", "Kubernetes, AWS", "services to Docker and AWS ECS"),
        ],
        relevant_experience=[
            ExperienceAssessment(
                title="Senior Backend Engineer",
                company="Acme Corp",
                relevance="Builds Python REST APIs on FastAPI and PostgreSQL, as the job requires.",
                resume_evidence="Senior Backend Engineer, Acme Corp",
            )
        ],
        explanation="Strong fit: Python, FastAPI, PostgreSQL and Docker are all evidenced. "
        "Missing Kubernetes, which is only a nice-to-have.",
    )
