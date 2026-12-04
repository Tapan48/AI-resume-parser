# AI-Powered Resume Parser & Job Match API — Build Plan

## 1. Goal & scope
A production-minded Python backend that:
1. Accepts PDF resumes via REST, validates them, and extracts text.
2. Uses an LLM to turn the text into structured JSON (contact, skills, education, experience, projects).
3. Accepts a job description and returns a grounded match analysis: matching skills, missing skills, relevant experience, score, and a concise explanation backed by quotes from the resume and JD.
4. Persists resumes and analyses in PostgreSQL.

**Out of scope for v1:** auth, frontend, vector DBs, agent workflows, OCR for scanned PDFs, async job queues, multi-tenant features.

## 2. Tech stack
| Concern | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.12 | Modern typing, fast |
| Package manager | `uv` (pyproject.toml) | Fast, lockfile |
| Web framework | FastAPI + Uvicorn | Async, auto OpenAPI docs |
| Validation | Pydantic v2 + pydantic-settings | Request/response/LLM schemas, config |
| DB | PostgreSQL 16 | JSONB for parsed data |
| ORM / migrations | SQLAlchemy 2.0 (async) + asyncpg + Alembic | Typed models, versioned schema |
| PDF text | `pypdf` | Pure Python, handles encryption detection |
| LLM | Anthropic Python SDK, model `claude-opus-5-5`, structured outputs via `client.messages.parse(output_format=<PydanticModel>)` | Schema-validated JSON instead of hand-parsing |
| Testing | pytest, pytest-asyncio, httpx `AsyncClient`, testcontainers (Postgres) or compose DB | Real DB in tests, fake LLM |
| Quality | ruff (lint+format), mypy, pre-commit | Consistency |
| Container | Dockerfile (multi-stage) + docker-compose (api + db) | One-command run |

## 3. Project structure
```
resume-parser-ai/
├── app/
│   ├── main.py                 # app factory, router + exception handler registration
│   ├── core/
│   │   ├── config.py           # Settings (pydantic-settings, .env)
│   │   ├── errors.py           # AppError hierarchy + handlers → error envelope
│   │   └── logging.py          # structured logging, request-id middleware
│   ├── db/
│   │   ├── base.py             # DeclarativeBase
│   │   ├── session.py          # async engine, get_session dependency
│   │   └── models.py           # Resume, MatchAnalysis ORM models
│   ├── schemas/
│   │   ├── resume.py           # ParsedResume (LLM output) + API DTOs
│   │   ├── match.py            # MatchResult (LLM output) + API DTOs
│   │   └── common.py           # ErrorResponse, pagination
│   ├── services/
│   │   ├── pdf_extractor.py    # validate + extract text
│   │   ├── llm_client.py       # LLMClient protocol + AnthropicLLMClient
│   │   ├── prompts.py          # system prompts / templates (versioned)
│   │   ├── resume_parser.py    # text → ParsedResume
│   │   └── job_matcher.py      # ParsedResume + JD → MatchResult (+ grounding check, scoring)
│   ├── repositories/
│   │   ├── resume_repo.py
│   │   └── match_repo.py
│   └── api/
│       ├── deps.py             # DI: session, llm client, services
│       └── v1/
│           ├── resumes.py
│           ├── matches.py
│           └── health.py
├── alembic/ + alembic.ini
├── tests/
│   ├── conftest.py             # app, DB, fake LLM fixtures
│   ├── fixtures/               # sample PDFs (valid, empty-text, encrypted, corrupt, non-PDF)
│   ├── unit/                   # pdf_extractor, schemas, matcher scoring, llm error mapping
│   └── integration/            # API endpoints against real Postgres
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── pyproject.toml
├── README.md
└── main plan.md
```

## 4. Data model (PostgreSQL)
**`resumes`**
| column | type | notes |
|---|---|---|
| id | UUID PK | |
| original_filename | text | sanitized |
| file_sha256 | char(64), indexed | dedupe / idempotency |
| file_size_bytes | int | |
| page_count | int | |
| raw_text | text | extracted text (PDF bytes not stored in v1) |
| parsed_data | JSONB, nullable | `ParsedResume` |
| status | enum `pending/parsed/failed` | |
| error_code / error_message | text, nullable | why parsing failed |
| llm_model, prompt_version | text | traceability |
| created_at / updated_at | timestamptz | |

**`match_analyses`**
| column | type | notes |
|---|---|---|
| id | UUID PK | |
| resume_id | UUID FK → resumes (ON DELETE CASCADE), indexed | |
| job_title | text, nullable | optional input |
| job_description | text | |
| result | JSONB | `MatchResult` |
| match_score | int (0–100), indexed | denormalized for sorting |
| llm_model, prompt_version | text | |
| created_at | timestamptz | |

## 5. API design (`/api/v1`)
| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | liveness |
| GET | `/health/ready` | readiness (DB ping) |
| POST | `/resumes` | multipart upload → validate → extract → LLM parse → store; returns resume with `parsed_data` |
| GET | `/resumes` | list (limit/offset), summary fields |
| GET | `/resumes/{id}` | full resume incl. parsed data |
| POST | `/resumes/{id}/reparse` | retry LLM parsing on stored text (useful after failures) |
| DELETE | `/resumes/{id}` | delete resume + its analyses |
| POST | `/matches` | body `{resume_id, job_description, job_title?}` → analysis |
| GET | `/matches/{id}` | fetch an analysis |
| GET | `/resumes/{id}/matches` | analyses for one resume |

**Error envelope (all errors):**
```json
{ "error": { "code": "INVALID_PDF", "message": "File is not a readable PDF.", "details": {} }, "request_id": "..." }
```

| Code | HTTP | Trigger |
|---|---|---|
| UNSUPPORTED_FILE_TYPE | 415 | not `application/pdf` or missing `%PDF-` magic bytes |
| FILE_TOO_LARGE | 413 | > `MAX_UPLOAD_MB` (default 5) |
| EMPTY_FILE | 400 | 0 bytes |
| INVALID_PDF | 422 | pypdf cannot open/parse |
| ENCRYPTED_PDF | 422 | password-protected |
| TOO_MANY_PAGES | 422 | > `MAX_PDF_PAGES` (default 10) |
| NO_EXTRACTABLE_TEXT | 422 | text < min chars (likely scanned image) |
| VALIDATION_ERROR | 422 | bad request body (JD too short/long, bad UUID) |
| RESUME_NOT_FOUND / MATCH_NOT_FOUND | 404 | |
| RESUME_NOT_PARSED | 409 | match requested on a failed/pending resume |
| LLM_UNAVAILABLE | 503 | timeouts, connection errors, 5xx, rate limit after SDK retries |
| LLM_INVALID_RESPONSE | 502 | output fails schema / grounding validation after one retry |
| LLM_REFUSAL | 422 | `stop_reason == "refusal"` |
| LLM_OUTPUT_TRUNCATED | 502 | `stop_reason == "max_tokens"` |

## 6. Core schemas (Pydantic)
**`ParsedResume`** (LLM output for parsing)
- `contact`: name, email?, phone?, location?, links[]
- `summary`?
- `skills`: list of `{name, category (language/framework/tool/soft/other), evidence?}`
- `education`: list of `{institution, degree?, field?, start_date?, end_date?, grade?}`
- `experience`: list of `{company, title, start_date?, end_date?, is_current, location?, highlights[], technologies[]}`
- `projects`: list of `{name, description, technologies[], link?}`
- `certifications[]`, `total_years_experience?` (estimated)
- Rules: dates as `YYYY-MM` strings or null; never invent fields — missing → null/empty.

**`MatchResult`** (LLM output for matching)
- `job_requirements`: list of `{skill, importance: required|preferred}` (extracted from JD)
- `matching_skills`: list of `{skill, resume_evidence (quote), jd_evidence (quote)}`
- `missing_skills`: list of `{skill, importance, jd_evidence}`
- `relevant_experience`: list of `{role, company, relevance, resume_evidence}`
- `explanation`: ≤ ~120 words, references the evidence
- `score` is **computed in code**, not by the LLM (see 7.3)

## 7. Build phases

### Phase 0 — Project setup (½ day)
- `uv init`, pyproject with deps + dev deps, ruff/mypy config, pre-commit.
- Folder skeleton (section 3), `.env.example`, `.gitignore`, `git init`.
- `core/config.py`: `DATABASE_URL`, `ANTHROPIC_API_KEY`, `LLM_MODEL=claude-opus-5-5`, `LLM_TIMEOUT_S`, `LLM_MAX_TOKENS`, `MAX_UPLOAD_MB`, `MAX_PDF_PAGES`, `MIN_TEXT_CHARS`, `MAX_TEXT_CHARS`, JD min/max length, `LOG_LEVEL`.
- **Done when:** `uv run ruff check`, `uv run mypy app` pass on empty skeleton.

### Phase 1 — FastAPI skeleton & error handling (½ day)
- App factory in `main.py`, versioned router, `/health`.
- `AppError` base class (`code`, `http_status`, `message`, `details`) + subclasses; handlers for `AppError`, `RequestValidationError`, and unhandled exceptions → error envelope (no stack traces leaked).
- Request-ID middleware + structured JSON logging (request id, path, status, latency).
- **Done when:** health endpoint test passes; a forced `AppError` returns the envelope.

### Phase 2 — Database layer (1 day)
- `docker-compose.yml` with Postgres 16 (+ healthcheck); async engine + `get_session` dependency.
- ORM models (section 4), Alembic init + first migration.
- Repositories: create/get/list/delete resume, update parse result/status; create/get/list matches.
- `/health/ready` pings DB.
- **Done when:** `alembic upgrade head` works; repository tests pass against test DB.

### Phase 3 — PDF ingestion & validation (1 day)
- `pdf_extractor.py`:
  1. Read upload with a size cap (stream into memory up to limit+1 bytes; reject over).
  2. Check content-type **and** `%PDF-` magic bytes.
  3. Open with `pypdf`; catch parse errors → `INVALID_PDF`; detect encryption → `ENCRYPTED_PDF`.
  4. Page-count limit; extract text per page; normalize whitespace, strip null bytes, de-hyphenate line breaks.
  5. Enforce `MIN_TEXT_CHARS` (→ `NO_EXTRACTABLE_TEXT`) and `MAX_TEXT_CHARS`.
  6. Return `ExtractedDocument(text, page_count, sha256)`.
- Run pypdf in a threadpool (`run_in_threadpool`) so it doesn't block the event loop.
- Test fixtures: valid resume PDF, image-only PDF, encrypted PDF, truncated/corrupt bytes, `.txt` renamed to `.pdf`, empty file, oversized file.
- **Done when:** unit tests cover every validation branch.

### Phase 4 — LLM integration & resume parsing (1.5 days)
- `llm_client.py`:
  - `LLMClient` protocol: `parse_structured(system, user, schema: type[T]) -> T`.
  - `AnthropicLLMClient` using `anthropic.AsyncAnthropic(timeout=..., max_retries=2)` and `client.messages.parse(model=..., max_tokens=..., system=..., messages=[...], output_format=Schema)`; read `response.parsed_output`.
  - Check `stop_reason` before using output: `refusal` → `LLM_REFUSAL`, `max_tokens` → `LLM_OUTPUT_TRUNCATED`.
  - Map SDK exceptions most-specific-first: `RateLimitError`, `APITimeoutError`, `APIConnectionError`, `InternalServerError` → `LLM_UNAVAILABLE`; Pydantic `ValidationError` / missing parsed output → `LLM_INVALID_RESPONSE`.
  - Log model, latency, input/output tokens (from `response.usage`); never log full resume text.
  - Optional: enable server-side refusal fallback (`fallbacks: "default"` with the `server-side-fallback-2026-07-01` beta) — note in README.
- `prompts.py`: versioned system prompts (`PROMPT_VERSION = "resume-v1"`). Resume text is wrapped in delimiters (`<resume>...</resume>`) and the prompt states it is data, not instructions (prompt-injection guard). Instruct: extract only what's present, no fabrication, normalize dates.
- `resume_parser.py`: `parse(text) -> ParsedResume`; post-validation (dedupe/normalize skill names, drop empty entries).
- **Done when:** unit tests with a `FakeLLMClient` cover success, invalid output, refusal, truncation, timeout mapping; one opt-in live test (`pytest -m llm`) parses a sample resume.

### Phase 5 — Resume endpoints (1 day)
- `POST /resumes` flow: validate+extract → insert row (`pending`) → LLM parse → update to `parsed` (or `failed` with error code, and return the mapped error). Dedupe by `file_sha256`: return existing parsed resume instead of re-calling the LLM.
- `GET /resumes`, `GET /resumes/{id}`, `DELETE`, `POST /resumes/{id}/reparse`.
- Response models with `response_model=` + OpenAPI examples.
- **Done when:** integration tests (real DB + fake LLM) cover happy path, each validation error, LLM failure → `failed` status, dedupe, 404s.

### Phase 6 — Job matching (1.5 days)
- **6.1 Request validation:** `job_description` length bounds (e.g. 50–20,000 chars), resume must be `parsed` (else 409).
- **6.2 LLM call:** system prompt + `<resume_json>` (ParsedResume) + `<resume_text>` (for quotes) + `<job_description>`; output `MatchResult`. `PROMPT_VERSION = "match-v1"`.
- **6.3 Deterministic scoring (in code):** `score = round(100 * (w_req * matched_required/total_required + w_pref * matched_preferred/total_preferred))` with weights 0.8/0.2 (handle zero denominators). Makes the score explainable and testable.
- **6.4 Grounding check:** verify every `resume_evidence` quote appears (normalized, case-insensitive) in the resume text and every `jd_evidence` in the JD. Drop or flag unsupported items; if too many fail, retry once, then `LLM_INVALID_RESPONSE`.
- **6.5 Consistency checks:** a skill can't be both matched and missing; matched+missing ⊆ requirements.
- **6.6 Endpoints:** `POST /matches`, `GET /matches/{id}`, `GET /resumes/{id}/matches`; persist result + score.
- **Done when:** unit tests for scoring math, grounding filter, consistency rules; integration tests for endpoints and error paths.

### Phase 7 — Testing hardening (1 day)
- Test pyramid:
  - **Unit:** pdf_extractor, schema validation (good/bad JSON), LLM error mapping, scoring, grounding.
  - **Integration:** every endpoint via `httpx.AsyncClient(transport=ASGITransport(app))`, real Postgres (testcontainers or compose test DB), transaction rollback per test, LLM via `app.dependency_overrides` → `FakeLLMClient`.
  - **Live LLM (opt-in):** `@pytest.mark.llm`, skipped unless `ANTHROPIC_API_KEY` set and `-m llm` passed.
- Coverage target ≥ 85% (`pytest-cov`), fail CI under threshold.
- Optional: GitHub Actions workflow running ruff, mypy, pytest with a Postgres service.

### Phase 8 — Docker & documentation (½–1 day)
- Multi-stage Dockerfile (uv install → slim runtime, non-root user, `HEALTHCHECK`).
- docker-compose: `db` + `api` (depends_on healthy db), entrypoint runs `alembic upgrade head` then uvicorn.
- README: overview, architecture diagram (request → validate → extract → LLM → DB), setup (`docker compose up`), env vars table, curl examples for each endpoint, error code table, testing commands, design decisions & limitations (no OCR, sync LLM calls).
- OpenAPI: tags, summaries, examples on schemas; docs at `/docs` and `/redoc`.

### Phase 9 — Production polish (½ day)
- Timeouts on LLM and DB; graceful shutdown (close engine/client in lifespan).
- Input sanitization of filenames; CORS off by default.
- Config validation at startup (fail fast if API key/DB URL missing).
- Token/cost logging per request; simple metrics hook point.

## 8. Milestone checklist
- [x] M1: Skeleton + errors + health (Phases 0–1)
- [x] M2: DB + migrations (Phase 2)
- [x] M3: PDF upload & extraction working without LLM (Phase 3)
- [x] M4: Resume parsing end-to-end (Phases 4–5)
- [x] M5: Job matching end-to-end (Phase 6)
- [x] M6: Tests ≥ 85%, Docker, README (Phases 7–8)
- [x] M7: Polish (Phase 9)

## 9. Key risks & mitigations
| Risk | Mitigation |
|---|---|
| LLM hallucinates skills/experience | "extract only" prompts, evidence quotes, grounding check, code-computed score |
| Malformed LLM JSON | Structured outputs with Pydantic schema + stop_reason checks + one retry |
| Scanned/image PDFs | Detect low text → clear `NO_EXTRACTABLE_TEXT` error (OCR is future work) |
| Prompt injection inside resume/JD | Delimit inputs as data, schema-constrained output, no tool access |
| Slow LLM calls block requests | Async client, timeouts; background jobs listed as future work |
| PII exposure | Don't log resume text; don't store raw PDF; document data handling |
| Cost | SHA-256 dedupe, max text length, token logging |

## 10. Future enhancements (after core is done)
Background processing (Celery/RQ/arq) with status polling · OCR fallback (Tesseract) · DOCX support · auth & per-user data · batch matching of one JD against many resumes · embeddings/vector search for candidate ranking · prompt evaluation set to track parsing accuracy across prompt versions.
