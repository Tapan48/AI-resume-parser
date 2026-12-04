# Learning Guide: AI Resume Parser

A study guide for understanding this codebase well enough to explain it, change it, and defend its design in an interview. Work through it in order; each part builds on the one before.

---

## Part 1: Reading order

Read files in dependency order: things that depend on nothing first, things that tie everything together last.

| # | File | What to look for | Time |
|---|---|---|---|
| 1 | `app/core/config.py` | How every setting comes from env vars; `SecretStr` for the API key; the production check | 10 min |
| 2 | `app/core/errors.py` | One `AppError` class per failure, each with a `code` and HTTP status; the handlers that build the error envelope | 15 min |
| 3 | `app/core/logging.py` | JSON log lines; how a request ID is created and shared through a `ContextVar` | 15 min |
| 4 | `app/db/models.py`, `app/db/session.py` | The two tables; why `eager_defaults`; one session per request | 15 min |
| 5 | `app/repositories/*.py` | Plain SQL access. Repositories only `flush()`, never `commit()` | 10 min |
| 6 | `app/schemas/resume.py`, `app/schemas/match.py` | Three kinds of model: what the **LLM returns**, what we **store**, what the **API sends** | 20 min |
| 7 | `app/services/pdf_extractor.py` | The order of validation checks and why that order | 20 min |
| 8 | `app/services/llm_client.py` | The heart of the AI integration: one `LLMClient` interface, OpenAI and Anthropic implementations, stop-reason checks, error mapping | 40 min |
| 9 | `app/services/prompts.py` | How prompts guard against injection and demand verbatim quotes | 10 min |
| 10 | `app/services/resume_parser.py` | The LLM call plus deterministic clean-up | 10 min |
| 11 | `app/services/job_matcher.py` | Grounding check and scoring: the most "interview-worthy" file | 30 min |
| 12 | `app/services/resume_service.py`, `match_service.py` | Use cases and **where transactions commit** | 20 min |
| 13 | `app/api/deps.py`, `app/api/v1/*.py` | Dependency injection; thin routes | 15 min |
| 14 | `app/main.py`, `app/core/limits.py` | App factory, lifespan, middleware order | 15 min |
| 15 | `tests/conftest.py`, `tests/fakes.py` | How tests get a real DB and a fake LLM | 20 min |
| 16 | `app/web/app.js` (+ `index.html`, `styles.css`) | How the UI calls the API with `fetch`, shows the error envelope, and renders untrusted text safely (`textContent`, CSP in `main.py`) | 20 min |
| 17 | `app/core/security.py`, `app/api/deps.py` (`get_current_user`) | Argon2 hashing, JWTs, and how one dependency protects every route | 20 min |
| 18 | `app/services/access_service.py`, `access_emails.py`, `mailer.py` | The request-access flow, invitation tokens, and email delivery with retries | 30 min |

Total: about 5–6 hours spread over 2–3 sittings.

---

## Part 2: Follow one request end to end

### A. `POST /api/v1/resumes` (upload a PDF)

1. **`RequestContextMiddleware`** (`core/logging.py`) gives the request an ID and stores it in a `ContextVar`, so every log line and error response for this request carries the same ID.
2. **`MaxBodySizeMiddleware`** (`core/limits.py`) rejects the request immediately if `Content-Length` is far too big, before anything is read.
3. **Route** `upload_resume` (`api/v1/resumes.py`) receives an `UploadFile`. FastAPI builds a `ResumeService` through `get_resume_service` (`api/deps.py`), which needs a DB session, the LLM client and settings.
4. **`ResumeService.upload`** (`services/resume_service.py`):
   1. `read_upload` reads in 64 KB chunks and stops as soon as the size limit is passed.
   2. `validate_pdf_type` checks the declared type **and** the `%PDF-` magic bytes.
   3. `PdfExtractor.extract` runs **in a thread pool** (pypdf is CPU-bound and synchronous): it opens the PDF, checks encryption and page count, extracts and normalizes the text, then checks its length.
   4. **Dedupe:** if a parsed resume with the same SHA-256 exists, return it (no LLM cost).
   5. Insert a `pending` row and **commit**.
   6. `_parse` calls `ResumeParser.parse` → `generate_structured` on the configured client (`OpenAILLMClient` by default, or `AnthropicLLMClient`).
   7. On success: `mark_parsed` + commit. On an `LLMError`: `mark_failed` + commit, add `resume_id` to the error details, and re-raise.
5. **Error handler** (`core/errors.py`) turns any raised `AppError` into the JSON envelope with the right status code.

### B. `POST /api/v1/matches` (score a resume against a job)

1. `MatchService.create` trims and length-checks the JD, loads the resume (404 if missing, 409 if not parsed), then **commits to end the read transaction**.
2. `JobMatcher.analyze` builds a prompt with three tagged inputs and asks for `MatchLLMOutput`.
3. `build_result` verifies every quote, drops or downgrades unverifiable items, and computes the score.
4. If more than half the quotes failed: try once more, then raise `LLM_INVALID_RESPONSE`.
5. The result is saved as JSONB along with `match_score`, the model name and the prompt version.

**Exercise:** put a breakpoint (or a `logger.info`) in each step above, run one upload, and watch the order.

---

## Part 3: Key concepts

**Dependency injection (FastAPI `Depends`).** Routes declare what they need; FastAPI builds it per request. Payoff: tests replace the real LLM with `FakeLLMClient` in one line (`app.dependency_overrides[get_llm_client] = ...`) without touching any route code.

**Protocol (structural typing).** `LLMClient` in `llm_client.py` is a `Protocol`: anything with `model`, `generate_structured` and `close` counts. `OpenAILLMClient`, `AnthropicLLMClient` and the test `FakeLLMClient` all satisfy it without inheriting from anything. That's why switching providers is one setting (`LLM_PROVIDER`) and no service code changes.

**Async SQLAlchemy and greenlets.** Async SQLAlchemy runs sync ORM code inside greenlets. Two consequences you'll see in the code:
- Lazy-loading an attribute outside an `await` fails, which is why the models set `eager_defaults=True` and the session uses `expire_on_commit=False`.
- Coverage needed `concurrency = ["greenlet", "thread"]` to see those lines at all.

**Transaction boundaries.** Repositories `flush()` (send SQL, keep the transaction open); services `commit()`. The rule: **never hold a transaction open across an LLM call**, because that call can take 10+ seconds while holding a DB connection.

**Structured outputs.** Both providers are given a JSON Schema generated from a Pydantic model: OpenAI via `response_format=Model` in strict mode, Claude via `output_config.format`. The answer is constrained to that shape and validated again locally.

**Stop reasons.** Every response says why it ended. OpenAI: `stop`, `length` (cut off), `content_filter`, or a `refusal` message. Claude: `end_turn`, `max_tokens`, `refusal`. Check this *before* trusting the content.

**Grounding.** LLMs can state things that aren't in the source. Requiring verbatim quotes, then checking them in code, turns "trust the model" into "verify the model".

**Error envelope + error codes.** Clients branch on a stable `code` (`ENCRYPTED_PDF`), not on message text. The `request_id` connects a user's bug report to the exact log lines.

**Password hashing (Argon2).** A slow, salted hash: checking one guess takes real CPU time, so a leaked database can't be brute-forced cheaply. Unknown emails are checked against a dummy hash too, so the response time doesn't reveal which emails have accounts. Hashing runs in a thread pool so it doesn't block the event loop.

**JWT bearer tokens.** After sign-in the server returns a signed token holding the user id and an expiry. The browser sends it as `Authorization: Bearer ...`; the server checks the signature with `JWT_SECRET`, so it needs no session table. The trade-off: a token stays valid until it expires.

**Invitation tokens (HMAC).** The emailed token is `HMAC(JWT_SECRET, request id + version)`. The database stores only its SHA-256, so someone reading the database still can't register. Re-deriving it means retries never need the plain token, and a new version (each approval) kills old links.

**Not revealing who has an account.** "Request access" gives the same answer for every email, and login says "incorrect email or password" without saying which part was wrong.

**Work after the response (`BackgroundTasks`).** The email is saved as a row, the response is sent, then FastAPI runs the send. The row's status (`sending` → `sent` / `retrying` / `failed`) makes the work visible and retryable, which is the same idea Celery gives rag_app, without a broker.

**Prompt versioning.** Each stored result records `prompt_version`. When you change a prompt you bump the version, so you can always tell which prompt produced which result.

---

## Part 4: Likely interview questions

1. **Walk me through what happens when a user uploads a resume.**
   See Part 2A. Mention validation order, the thread pool, dedupe, commit-before-LLM, and failure handling.

2. **Why is the match score computed in code instead of by the LLM?**
   It's repeatable (same decisions → same score), explainable (`score_breakdown`), testable (unit tests on the formula), and can't drift with model phrasing. The LLM does what it's good at: reading and judging each requirement.

3. **How do you stop the LLM from inventing skills?**
   Prompt rules ("only what's present"), verbatim evidence quotes, and a code-side grounding check that drops or downgrades anything unverifiable, with a retry and then an error if too much fails.

4. **What happens if the LLM provider is down?**
   The SDK retries 429/5xx twice with backoff. After that, `LLM_UNAVAILABLE` (503) is returned, the resume is stored as `failed` with the error, and the client can call `/reparse` later.

5. **Why check the magic bytes if you already check the content type?**
   The content type is set by the client and trivially faked; the first bytes of a real PDF are `%PDF-`.

6. **How do you handle scanned PDFs?**
   They have no text layer, so extraction yields almost nothing and we return `NO_EXTRACTABLE_TEXT`. OCR is listed as future work.

7. **How would you add another LLM provider?**
   Write a class with `model`, `generate_structured` and `close` that maps the new SDK's errors to our `LLMError` codes, add it to `create_llm_client`, and add stubbed-SDK tests like `test_openai_client.py`. No service, route or schema changes. (Follow-up: why does the Claude client use `messages.create` rather than `messages.parse`? `parse` validates inside the call, hiding refusals and truncation behind a generic validation error.)

8. **How is prompt injection handled?**
   User text is wrapped in tags and the system prompt says it's untrusted data; the output is schema-constrained; the model has no tools; and quotes are verified, so injected claims don't survive grounding.

9. **How do you test code that calls an LLM?**
   Three layers: (a) `FakeLLMClient` for deterministic service/API tests; (b) stubbed OpenAI and Anthropic SDKs to test request shape and error mapping; (c) opt-in live tests per provider (`pytest -m llm`).

10. **Why test against a real Postgres instead of SQLite?**
    JSONB, enums, check constraints and cascade deletes behave differently or don't exist in SQLite. Testing on the real engine avoids "works in tests, breaks in prod".

11. **How do you know the migrations match the models?**
    `test_migrations.py` migrates a fresh database and runs `alembic check`, which fails if autogenerate would produce any change.

12. **What does the request ID give you?**
    Every log line and error response for one request shares an ID; it's returned in `X-Request-ID`, so a user's error report maps straight to the logs.

13. **How would you scale this?**
    Move AI calls to a background queue (arq/Celery) and return `202` + status polling; run several API replicas behind a load balancer (stateless app); run migrations as a separate deploy step; add caching keyed by file hash plus prompt version.

14. **What would you improve next?**
    OCR, a background job queue, revocable sessions and password reset, an evaluation set to measure parsing accuracy per prompt version, and batch matching of one JD against many resumes.

15. **Why are failed parses stored at all?**
    So the client gets both the error *and* an ID to retry with, failures are auditable, and no work (extraction) is lost.

16. **How do you stop one user from reading another user's resume?**
    Repositories are created with the signed-in user's id and add `owner_id = :id` to every query (matches go through their resume). Someone else's id gives 404, the same as an id that doesn't exist, so ids can't be probed. `test_ownership.py` checks every endpoint.

17. **Why is the invitation token not stored?**
    Only its SHA-256 is. The token is re-derived with an HMAC when the email is (re)sent, so the plain token never sits in the database or the logs. A database leak can't be turned into an account.

18. **What happens if Gmail is down when someone requests access?**
    The request and an `access_emails` row are saved first. The background send retries (3 attempts with waits); if it still fails the row says `failed` and why, and the admin presses Retry. Wrong credentials fail at once without retrying, since retrying can't help.

19. **Why does the 401 response have a `WWW-Authenticate: Bearer` header?**
    The HTTP spec says a 401 must tell the client how to authenticate; it also makes Swagger's Authorize flow behave.

---

## Part 5: Hands-on exercises

Each one is small; run `uv run pytest` after each to check yourself.

1. **Warm-up:** add a `GET /api/v1/version` endpoint returning the app version and the active model (`llm.model`). Add a test.
2. **Validation:** reject job titles longer than 120 characters with a clear error. Where does the change belong: schema, service, or route? Why?
3. **Feature:** add a `min_score` query parameter to `GET /resumes/{id}/matches` that filters results. Touch the repository, service, route and tests.
4. **Data:** add a `language` field (e.g. `"en"`) to `ParsedResume`. Notice what has to change: schema, prompt version bump, tests. Do you need a migration? (Hint: where is `parsed_data` stored?)
5. **Scoring:** make the required/preferred/duty weights (`REQUIRED_WEIGHT`, `PREFERRED_WEIGHT`, `RESPONSIBILITY_WEIGHT`) configurable via settings. Update the unit tests in `test_job_matcher.py`.
6. **Stretch:** support `.docx` uploads with `python-docx`. Decide how to restructure `pdf_extractor.py` so both formats share the validation flow.
7. **Auth:** add `POST /auth/password` to change your own password (current + new). Which errors should it return? Add tests.
8. **Stretch:** move resume parsing to a background task and return `202 Accepted`; clients poll `GET /resumes/{id}` until the status leaves `pending`.

---

## Part 6: Commands cheat sheet

```bash
uv run uvicorn app.main:app --reload         # run the API → http://localhost:8000/docs
uv run pytest -q                             # all tests
uv run pytest tests/unit/test_job_matcher.py -q   # one file
uv run pytest --cov=app                      # with coverage
uv run alembic revision --autogenerate -m "describe change"   # new migration
uv run alembic upgrade head                  # apply migrations
uv run python -m app.cli create-admin --email you@example.com   # owner account
uv run ruff check . && uv run mypy app       # lint + types
docker compose up --build                    # everything in containers
```
