# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

FastAPI app (REST API + vanilla-JS UI at `/`) that parses PDF resumes into structured JSON with an LLM (OpenAI or Anthropic, chosen by `LLM_PROVIDER`) and scores them against job descriptions. README.md has the full config table, API list, error codes and design rationale; LEARNING.md has request walkthroughs.

## Commands

Python 3.12, managed with `uv`. Tests need a real PostgreSQL (`TEST_DATABASE_URL`, default `postgresql+asyncpg://localhost:5432/resume_parser_test`).

```bash
uv sync
uv run uvicorn app.main:app --reload
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "..."   # new migration
uv run python -m app.cli create-admin --email you@example.com
docker compose up --build                          # API on :8000, Postgres on host :5433

uv run pytest --cov=app                            # full suite (CI gate: 85% coverage)
uv run pytest tests/unit/test_job_matcher.py::test_name   # single test
uv run pytest -m llm                               # opt-in live API tests (tests/live), per provider key set
uv run ruff check . && uv run ruff format --check . && uv run mypy app   # CI lint + strict mypy
```

Pre-commit runs ruff (with `--fix`), ruff-format and gitleaks.

## Architecture

Layers: `app/api/v1` routes (HTTP only) → `app/services` (use cases, own transactions) → `app/repositories` (SQL) and `LLMClient`.

- **Wiring** lives in `app/api/deps.py`. Services are built per request with `owner_id=user.id`; repositories add the owner filter to every query, so ownership is enforced there, not in routes. Another user's resource is a 404, never 403.
- **Repositories only `flush`; services `commit`.** Services commit *before* calling the LLM so no transaction is open during slow AI calls. Failed parses are stored (retry via `/reparse`) and never satisfy SHA-256 dedupe.
- **LLM**: `app/services/llm_client.py` defines the `LLMClient` Protocol, `AnthropicLLMClient` and `OpenAILLMClient`, picked by `create_llm_client(settings)` in the app lifespan. Both map SDK errors to the same `LLMError` subclasses in `app/core/errors.py` and check the stop reason (refusal / truncation) before validating output. Anthropic uses `messages.create` + local Pydantic validation on purpose, not `messages.parse`.
- **Prompts** are in `app/services/prompts.py` with `RESUME_PROMPT_VERSION` / `MATCH_PROMPT_VERSION`; bump the version when a prompt changes (it is stored with each result).
- **Matching** (`app/services/job_matcher.py`): the model returns requirements with verbatim JD/resume quotes; code normalizes and checks every quote, drops/downgrades unverified items (reported in `warnings`), and computes the score itself (`group_weights`, `compute_score`). Years of experience is also computed in code (`resume_parser.total_years_experience`). Don't move scoring into the prompt.
- **Errors**: every error is an `AppError` subclass in `app/core/errors.py` with a code and HTTP status, rendered in one envelope with `request_id`. Add new failure cases there, and document new codes in README's error table.
- **Auth / access requests**: Argon2 passwords, HS256 JWT with only user id + expiry (`app/core/security.py`). Access-request emails are saved as `access_emails` rows, then sent by a FastAPI background task (`app/services/access_emails.py`) with retries; no Celery/Redis.
- **Web UI** (`app/web/`): no framework or build step, served under a strict CSP. Untrusted text must be rendered with `textContent` only; no inline scripts/styles.
- Raw PDFs are not stored; never log resume text, email recipients or tokens.
- **Deployment**: Vercel (FastAPI preset, `vercel.json`) with Neon Postgres; see README → Vercel. `Settings.database_url` prefers `DATABASE_URL_UNPOOLED` and rewrites libpq URLs to asyncpg form (`to_asyncpg_url` in `app/core/config.py`).

## Tests

- `tests/conftest.py`: tables are created once per session and truncated after each test. `create_app(settings)` gets a `Settings(_env_file=None, ...)` so `.env` credentials are never used. `client` is a signed-in user, `anon_client` is signed out, `admin_client` is the admin.
- `tests/fakes.py`: `FakeLLMClient` (queue models, dicts or exceptions) and `FakeMailer`, injected via `app.dependency_overrides[get_llm_client / get_mailer]`.
- `tests/pdf_factory.py` builds PDF fixtures in code (fpdf2); don't add binary fixtures.
- `tests/integration/test_migrations.py` runs `alembic check`, so a model change without a migration fails the suite.
