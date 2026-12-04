# AI Resume Parser

A FastAPI app (REST API + a small web UI) that turns PDF resumes into structured data with an LLM (OpenAI or Claude, switchable) and scores them against job descriptions, with **every matching claim backed by a verified quote** and a **score computed in code**, not by the model.

![CI](https://github.com/Tapan48/ai-resume-parser/actions/workflows/ci.yml/badge.svg)

![Web UI: parsed resume and match result](docs/screenshot.png)

**Stack:** Python 3.12 · FastAPI · Pydantic v2 · PostgreSQL 16 · SQLAlchemy 2 (async) · Alembic · pypdf · Argon2 + JWT · SMTP · OpenAI SDK (`gpt-6.1-terra`) or Anthropic SDK (`claude-opus-5-5`) with structured outputs · vanilla HTML/CSS/JS UI · pytest · Docker · GitHub Actions

---

## Features

- **Upload a PDF resume** → validated (size, type, magic bytes, encryption, page count, extractable text) → text extracted → **structured JSON** (contact, skills, education, experience, projects, certifications) via LLM structured outputs.
- **Match against a job description** → matching skills, missing skills and relevant experience, each with **verbatim evidence quotes** from the resume and the JD that the server checks really exist.
- **Web UI at `/`**: drag-and-drop upload, the parsed profile, a score ring with the breakdown, expandable evidence quotes per skill, saved resumes and past matches. Light/dark mode, mobile layout, no build step.
- **Explainable 0–100 score**: based on what the job requires up front (required 80% / preferred 20%). Job duties ("what you'll do") count for only 10%, so a candidate isn't marked down for not having done the job yet. Comes with a breakdown.
- **Accounts by invitation**: visitors request access, the owner gets an email and approves in an admin panel, and the visitor gets a single-use sign-up link by email. Each user sees only their own resumes and matches. (Same flow as my RAG app, without Celery or Redis.)
- **Years of experience computed in code** from the role dates (overlaps counted once), not guessed by the model.
- **Production-minded:** consistent error envelope with request IDs, JSON logs, failed AI calls stored and retryable, SHA-256 dedupe (no repeat LLM cost), prompt versioning, prompt-injection guards, no DB transaction held open during LLM calls.
- **Tested:** 261 tests at 98% coverage against a real PostgreSQL, a fake LLM for deterministic tests, a migration-drift test, and CI with a secret scan.

## Architecture

```mermaid
flowchart LR
    C[Web UI / client] -->|Bearer token| A[Auth + access requests]
    A --> DB
    A -.->|background task| E[SMTP email]
    C -->|multipart PDF| R[FastAPI routes]
    R --> S[ResumeService]
    S --> V[pdf_extractor<br/>validate + extract text]
    S --> P[ResumeParser]
    P --> L[LLMClient<br/>OpenAI or Claude<br/>structured outputs]
    S --> DB[(PostgreSQL)]
    C -->|resume_id + job description| M[MatchService]
    M --> J[JobMatcher]
    J --> L
    J --> G[Grounding check<br/>+ code-computed score]
    M --> DB
```

Layers: **routes** (HTTP only) → **services** (use cases, transaction boundaries) → **repositories** (SQL) and **LLM client** (an interface with OpenAI and Anthropic implementations chosen by `LLM_PROVIDER`, and a fake in tests).

## Quick start (Docker)

```bash
cp .env.example .env            # then set OPENAI_API_KEY (or LLM_PROVIDER=anthropic + ANTHROPIC_API_KEY)
docker compose up --build
docker compose exec api python -m app.cli create-admin --email you@example.com   # asks for a password
```

Sign in at http://localhost:8000 with that account. To get access-request emails, set `SMTP_USERNAME` and `SMTP_PASSWORD` (for Gmail, an [app password](https://myaccount.google.com/apppasswords)) and `JWT_SECRET` in `.env`.

- **Web UI: http://localhost:8000** (upload a resume, paste a job, see the match)
- API docs: http://localhost:8000/docs (Swagger) and http://localhost:8000/redoc
- Postgres is exposed on host port **5433** (so it doesn't clash with a local one).
- Migrations run automatically when the API container starts.

Without an API key the app still runs: uploads are validated and stored, and the AI step returns a clean `503 LLM_UNAVAILABLE` that can be retried later with `/reparse`.

## Local development

Requires [uv](https://docs.astral.sh/uv/) and PostgreSQL.

```bash
uv sync                                   # installs Python 3.12 deps (+ dev tools)
createdb resume_parser && createdb resume_parser_test
cp .env.example .env                      # set DATABASE_URL and your provider's API key
uv run alembic upgrade head
uv run python -m app.cli create-admin --email you@example.com
uv run uvicorn app.main:app --reload
```

## Configuration

All settings come from environment variables (or `.env`). See [`.env.example`](.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://localhost:5432/resume_parser` | Async SQLAlchemy URL |
| `LLM_PROVIDER` | `openai` | `openai` or `anthropic` |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | – / `gpt-6.1-terra` | Used when `LLM_PROVIDER=openai` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | – / `claude-opus-5-5` | Used when `LLM_PROVIDER=anthropic` |
| `ANTHROPIC_EFFORT` | `medium` | Claude only: `low` … `max`, reasoning depth vs. cost/latency |
| `ANTHROPIC_REFUSAL_FALLBACK` | `true` | Claude only: if the model declines, the API retries on a fallback model |
| `LLM_MAX_TOKENS` / `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | `16000` / `120` / `2` | Output cap, request timeout, SDK retries on 429/5xx |
| `MAX_UPLOAD_MB` / `MAX_PDF_PAGES` | `5` / `10` | Upload limits |
| `MIN_TEXT_CHARS` / `MAX_TEXT_CHARS` | `100` / `50000` | Below min → likely scanned PDF; above max → rejected |
| `JD_MIN_CHARS` / `JD_MAX_CHARS` | `50` / `20000` | Job description length bounds |
| `JWT_SECRET` | dev placeholder | Signs logins and invitation links. **Required** (32+ random chars) in production |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `720` | How long a sign-in lasts |
| `REGISTRATION_MODE` | `approval` | `approval` (request access, owner approves), `open` (anyone registers) or `closed` |
| `INVITATION_EXPIRE_DAYS` / `ACCESS_REQUESTS_PER_HOUR` | `7` / `10` | Invitation link lifetime; owner emails per hour across all visitors |
| `SMTP_HOST` / `SMTP_PORT` | `smtp.gmail.com` / `587` | Mail server (STARTTLS) |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | – | Sender account; for Gmail an app password, not the normal password |
| `ACCESS_NOTIFICATION_EMAIL` | `SMTP_USERNAME` | Who is told about new access requests |
| `PUBLIC_APP_URL` | `http://localhost:8000` | Base URL for links inside emails |
| `CORS_ORIGINS` | `[]` | JSON list of allowed browser origins; empty disables CORS |
| `LOG_LEVEL` / `ENVIRONMENT` | `INFO` / `development` | `production` refuses to start without the selected provider's key or a real `JWT_SECRET` |

## API

Base path: `/api/v1`. Full interactive docs at `/docs` (use **Authorize** to paste a token). Everything except health and the `/auth` sign-in routes needs `Authorization: Bearer <token>`.

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness |
| GET | `/health/ready` | Readiness (DB ping) → 200 / 503 |
| GET | `/auth/config` | Registration mode, so the UI knows what to offer |
| POST | `/auth/login` | Email + password → bearer token |
| GET | `/auth/me` | The signed-in user |
| POST | `/auth/access-requests` | Ask for an account (202, same answer for every email) |
| POST | `/auth/invitations/validate` | Check an invitation link |
| POST | `/auth/register` | Create an account with an invitation token (or freely in `open` mode) |
| GET | `/admin/access-requests?status=` | Admin: requests with their email delivery status |
| POST | `/admin/access-requests/{id}/approve` / `reject` | Admin: approve (emails a new link) or reject |
| POST | `/admin/access-emails/{id}/retry` | Admin: re-send a failed email |
| POST | `/resumes` | Upload + parse a PDF (201; 200 if an identical file was already parsed) |
| GET | `/resumes?limit=&offset=` | List resumes (summaries) |
| GET | `/resumes/{id}` | Resume with parsed data |
| POST | `/resumes/{id}/reparse` | Retry the AI step |
| DELETE | `/resumes/{id}` | Delete resume and its matches |
| POST | `/matches` | Match a parsed resume against a job description |
| GET | `/matches/{id}` | Get a match analysis |
| GET | `/resumes/{id}/matches` | List analyses for a resume |

### Examples

```bash
# Sign in
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "password": "..."}' | jq -r .access_token)

# Upload a resume
curl -H "Authorization: Bearer $TOKEN" -F "file=@resume.pdf;type=application/pdf" \
  http://localhost:8000/api/v1/resumes

# Match it against a job description
curl -X POST http://localhost:8000/api/v1/matches \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
        "resume_id": "<id from upload>",
        "job_title": "Backend Engineer",
        "job_description": "Requirements: 3+ years of Python, FastAPI or Django, PostgreSQL, Docker. Nice to have: AWS, Kubernetes."
      }'
```

Abridged match response:

```json
{
  "match_score": 90,
  "result": {
    "score": 90,
    "score_breakdown": {"required_matched": 4, "required_total": 4, "preferred_matched": 1, "preferred_total": 2,
                        "required_weight": 0.8, "preferred_weight": 0.2,
                        "responsibilities_matched": 0, "responsibilities_total": 0, "responsibility_weight": 0.0},
    "matching_skills": [
      {"skill": "FastAPI", "importance": "required", "kind": "qualification",
       "resume_evidence": "Built REST APIs with FastAPI and PostgreSQL",
       "jd_evidence": "FastAPI or Django"}
    ],
    "missing_skills": [{"skill": "Kubernetes", "importance": "preferred", "kind": "qualification", "jd_evidence": "Kubernetes"}],
    "relevant_experience": [{"title": "Senior Backend Engineer", "company": "Acme Corp", "...": "..."}],
    "explanation": "Strong fit: Python, FastAPI, PostgreSQL and Docker are all evidenced...",
    "warnings": []
  }
}
```

### Errors

Every error uses one envelope; `request_id` matches the `X-Request-ID` response header and the logs.

```json
{"error": {"code": "INVALID_PDF", "message": "The file is not a readable PDF.", "details": {}}, "request_id": "4519a3c1..."}
```

| Code | HTTP | When |
|---|---|---|
| `EMPTY_FILE` | 400 | Zero-byte upload |
| `FILE_TOO_LARGE` | 413 | Over `MAX_UPLOAD_MB` |
| `UNSUPPORTED_FILE_TYPE` | 415 | Not declared as PDF, or no `%PDF-` header |
| `INVALID_PDF` | 422 | Corrupt / unreadable PDF |
| `ENCRYPTED_PDF` | 422 | Password-protected |
| `TOO_MANY_PAGES` | 422 | Over `MAX_PDF_PAGES` |
| `NO_EXTRACTABLE_TEXT` | 422 | Scanned / image-only PDF |
| `TEXT_TOO_LONG` | 422 | Over `MAX_TEXT_CHARS` |
| `INVALID_JOB_DESCRIPTION` | 422 | JD outside length bounds |
| `VALIDATION_ERROR` | 422 | Malformed request |
| `NOT_AUTHENTICATED` | 401 | No token, or it expired / is invalid |
| `INVALID_CREDENTIALS` | 401 | Wrong email or password (doesn't say which) |
| `ADMIN_REQUIRED` | 403 | Admin endpoint, non-admin user |
| `REGISTRATION_CLOSED` | 403 | Registering without an invitation in `approval` mode, or any sign-up in `closed` mode |
| `INVALID_INVITATION` | 400 | Invitation link invalid, expired, already used, or for another email |
| `EMAIL_ALREADY_REGISTERED` | 409 | Open-mode sign-up with an existing email |
| `ACCESS_REQUEST_CONFLICT` | 409 | Approving someone who already has an account, or retrying an email that's no longer needed |
| `RATE_LIMITED` | 429 | Too many access requests in the last hour |
| `RESUME_NOT_FOUND` / `MATCH_NOT_FOUND` | 404 | Also returned for another user's resume, so ids can't be probed |
| `RESUME_NOT_PARSED` | 409 | Matching a resume whose parsing failed |
| `LLM_UNAVAILABLE` | 503 | Timeout, network, rate limit, 5xx, or a missing/invalid API key |
| `LLM_REQUEST_FAILED` | 502 | API rejected the request |
| `LLM_INVALID_RESPONSE` | 502 | Output failed schema or grounding checks after a retry |
| `LLM_OUTPUT_TRUNCATED` | 502 | Hit the output token limit |
| `LLM_REFUSAL` | 422 | The model declined, or the provider's content filter blocked it |

## Accounts and access requests

Ported from my FastAPI RAG project, without Celery or Redis:

1. A visitor enters their email under **Request access**. The answer is the same whether or not the email already has an account, so the form can't be used to find out who's registered. The owner gets one email per person per day, and at most `ACCESS_REQUESTS_PER_HOUR` across everyone.
2. The owner signs in, opens **Access requests** and approves. That emails the visitor a single-use link (`/#invite=<token>`, valid `INVITATION_EXPIRE_DAYS`). The token is an HMAC of the request id and a per-approval version; only its SHA-256 is stored, and approving again makes the old link stop working.
3. The visitor sets a password and is signed in. Passwords are hashed with Argon2; a sign-in is a JWT (HS256) holding only the user id and an expiry.

Every email is first saved in `access_emails`, then sent by a background task after the response: up to 3 attempts, with a clear status (`sent`, `failed` and why) and a **Retry** button in the admin panel. An email is cancelled if the request changed before it went out (e.g. rejected). Logs never contain recipients or tokens.

## How matching stays trustworthy

1. **Structured outputs.** The model must answer with JSON matching a Pydantic schema (OpenAI strict `response_format`, or Claude `output_config.format`); the result is validated against the schema and retried once on failure.
2. **Stop reason first.** Refusals, content filtering and truncation (`length` / `max_tokens`) are detected before the content is trusted.
3. **Grounding check.** Every requirement carries a verbatim quote from the JD and (if matched) from the resume. Quotes are normalized (case, unicode, punctuation, whitespace; `...` splits fragments) and searched in the source text:
   - JD quote not found → requirement dropped (likely invented)
   - resume quote not found → downgraded from matched to missing
   - more than half unverifiable → retry once, then `LLM_INVALID_RESPONSE`

   Every adjustment is reported in `result.warnings`.
4. **Score in code.** Each requirement is a *qualification* (what the candidate must already have) or a *job duty* (what they'll do once hired). Qualifications split 80% required / 20% preferred. When the JD also lists duties, duties get 10% and qualifications 90%, so a candidate isn't marked down for not having done the job yet. A group the JD doesn't have passes its weight to the others: `round(100 × Σ weight × matched/total)`.
5. **Prompt-injection guard.** Resume and JD text are wrapped in tags and declared untrusted data in the system prompt; the model has no tools to misuse.

## Testing

```bash
uv run pytest --cov=app            # 261 tests, real Postgres (TEST_DATABASE_URL), fake LLM and mailer
uv run pytest -m llm               # opt-in: parse + match with the real API (runs for each provider whose key is set)
uv run ruff check . && uv run ruff format --check . && uv run mypy app
```

- PDF fixtures are generated in code (`tests/pdf_factory.py`): valid, blank, multi-page, encrypted, owner-password-only, corrupt.
- `tests/fakes.py` provides `FakeLLMClient` (queue results or exceptions), `FakeMailer` (records emails, can fail on demand) and sample data. The `client` fixture is signed in; `anon_client` and `admin_client` cover the other cases.
- `tests/integration/test_migrations.py` migrates a throwaway database and runs `alembic check` to catch drift between models and migrations.
- CI (`.github/workflows/ci.yml`) runs lint, types, tests with an 85% coverage gate, and gitleaks on every PR.

## Learning the codebase

[LEARNING.md](LEARNING.md) has a reading order, step-by-step request walkthroughs, key concepts, likely interview questions, and hands-on exercises.

## Project structure

```
app/
├── main.py              # app factory, lifespan (DB engine, LLM client, mailer)
├── cli.py               # python -m app.cli create-admin
├── core/                # config, errors, logging, security (Argon2, JWT, invitation tokens)
├── db/                  # models, async session
├── repositories/        # SQL access (flush only; services own commits)
├── schemas/             # Pydantic: LLM output, stored results, API models
├── services/            # pdf_extractor, llm_client, prompts, resume_parser, job_matcher, *_service,
│                        # auth_service, access_service, access_emails, mailer
├── api/                 # dependencies + v1 routes (health, auth, admin, resumes, matches)
└── web/                 # single-page UI (index.html, app.js, styles.css), served at /
alembic/                 # migrations
tests/                   # unit/, integration/, live/ (opt-in)
```

## Design decisions

- **Oversized bodies are refused before they're read**: Starlette spools multipart uploads to disk before the route runs, so `MaxBodySizeMiddleware` checks `Content-Length` first; the route-level streaming check still covers chunked uploads.

- **One `LLMClient` interface, two providers**: services depend on the interface, so switching between OpenAI and Claude is a config change, and each implementation maps its SDK's errors to the same error codes.
- **Claude: `messages.create` + local validation instead of `messages.parse`**: `parse` validates inside the call, so a refusal or truncated reply would surface as a generic validation error before `stop_reason` could be checked. OpenAI's `chat.completions.parse` raises specific errors for length/content-filter first, so it is used directly.
- **Web UI without a framework or build step**: one HTML page, one script and one stylesheet, served by the same app, so it ships in the same image and calls the API from the same origin (no CORS). Resume text and AI output are untrusted, so the script builds the DOM with `textContent` only and the page is served with a strict Content-Security-Policy (no inline scripts or styles, no framing).
- **Accounts by invitation, not open sign-up**: every match spends the owner's AI credits, so the default `REGISTRATION_MODE=approval` lets the owner decide who gets in.
- **Owner checks in the repository, not the routes**: repositories are built with the user's id and add it to every query, so a new endpoint can't forget it. Another user's resume returns 404, not 403, so ids can't be probed.
- **Email sent after the response, from a saved row**: requesting access stays fast even when Gmail is slow, and a failed send is visible and retryable instead of lost. Background tasks replace rag_app's Celery worker; a restart mid-send leaves the row for the admin to retry.
- **Token in `sessionStorage`, sent as a header**: no cookies means no CSRF; the invitation token is in the URL fragment (`#`), which browsers never send to the server, and the page removes it from the address bar as soon as it reads it.
- **Commit before calling the LLM**: AI calls can take many seconds; holding a DB transaction open that long wastes connections.
- **Failed parses are stored**: the client gets the error *and* a `resume_id` to retry with `/reparse`; failed rows never satisfy dedupe.
- **Raw PDFs are not stored**, only extracted text, which limits personal data at rest. Resume text is never logged.

## Limitations & roadmap

- No OCR: scanned resumes return `NO_EXTRACTABLE_TEXT`.
- AI calls are synchronous within the request; a background job queue (arq / Celery) with status polling is the next step for scale.
- Sign-in tokens can't be revoked before they expire (no server-side session list); signing out clears the browser copy. No password reset by email yet (the admin can reset one with `create-admin`).
- Possible next steps: DOCX support, batch matching one JD against many resumes, an evaluation set to measure parsing accuracy across prompt versions.

## Deployment

The Docker image is deploy-ready: it runs as a non-root user, has a `HEALTHCHECK`, applies migrations on start, and is configured entirely by environment variables, so it runs on any container host or VM.

### Vercel

The app also runs as a single Vercel Function (FastAPI preset; Vercel finds `app` in `app/main.py`). The GitHub repo is connected to a Vercel project, so every merge to `main` deploys to production and every PR gets a preview URL.

- **Database:** Neon Postgres from the Vercel Marketplace. Its integration sets `DATABASE_URL` and `DATABASE_URL_UNPOOLED`; the app prefers the unpooled one (PgBouncer's transaction mode breaks asyncpg prepared statements) and rewrites `postgres://…?sslmode=require` into an asyncpg URL itself.
- **Secrets** (`OPENAI_API_KEY`, `JWT_SECRET`, `SMTP_*`) live only in the project's encrypted environment variables, never in the repo. Non-secret settings: `ENVIRONMENT=production`, `PUBLIC_APP_URL`, `MAX_UPLOAD_MB=4` (Vercel caps request bodies at 4.5 MB) and `DB_POOL_SIZE=2`.
- `vercel.json` raises the function's `maxDuration` to 300 s, since a parse or match waits on the LLM.
- **Migrations and the first admin** run from your machine against the production database, not at deploy time. Only the database URL is exported: the secrets are stored as Sensitive variables, which `vercel env pull` leaves empty, so loading the whole file with `ENVIRONMENT=production` would fail the startup checks.

  ```bash
  vercel env pull .env.production.local --environment=production   # gitignored
  export DATABASE_URL_UNPOOLED="$(grep '^DATABASE_URL_UNPOOLED=' .env.production.local | cut -d= -f2- | tr -d '"')"
  rm .env.production.local
  uv run alembic upgrade head
  uv run python -m app.cli create-admin --email you@example.com   # asks for a password
  unset DATABASE_URL_UNPOOLED
  ```
