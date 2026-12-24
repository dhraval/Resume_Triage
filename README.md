# AI Resume Screening & Candidate Matching Platform

Phase 1 establishes the backend, PostgreSQL schema, migrations, and local Docker environment. Resume ingestion and matching are intentionally reserved for later phases.

## Architecture proposal

The system is organized as a modular monolith with a FastAPI HTTP layer, domain services, SQLAlchemy persistence, and Celery workers. This keeps deployment and transactions straightforward in the first release while allowing processing workers or modules to be split out later.

```text
React + Vite + Tailwind (later phase)
             │ REST / JSON
FastAPI routers ── Pydantic schemas ── application services
                                      │
                           SQLAlchemy repositories/models
                                      │
                    PostgreSQL + pgvector (Alembic migrations)

Celery workers (later phase) ─ Redis broker/result backend
             └── document parsing → anonymization → extraction → matching
```

### Proposed repository structure

```text
.
├── app/
│   ├── api/              # routers and dependencies
│   ├── core/             # settings, logging, database setup
│   ├── models/           # SQLAlchemy ORM models
│   ├── schemas/          # Pydantic request/response contracts
│   ├── services/         # application/domain logic
│   ├── tasks/            # Celery tasks (later phase)
│   └── main.py
├── alembic/              # versioned database migrations
├── tests/
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── .env.example
```

### Database schema and relationships

- `users` owns job descriptions and resume batches.
- `job_descriptions` belongs to a user and stores the source description plus structured requirements.
- `resume_batches` belongs to a user and optionally targets one job description; it contains many resumes.
- `resumes` belongs to a batch, is unique by content SHA-256 within the batch, and has one-to-one identity mapping and candidate profile records.
- `candidate_identity_mappings` stores encrypted identity payload separately from anonymized profile data. Encryption/key management is an implementation requirement for the anonymization phase; no identity data is sent to an AI provider.
- `candidate_profiles` stores anonymized extracted profile JSON and has child employment, education, skill, evidence, and embedding records.
- `candidate_scores` links one resume/profile to a job description and stores component scores, total, explanation, and scoring version.
- `evidence_references` points to exact document/page/section/text/character ranges; scores may refer to evidence records.
- `resume_embeddings` stores vector representations with a model/dimension identifier.
- `processing_jobs` records step-level status, attempts, idempotency key, and errors for resumable Celery processing.
- `api_usage_metrics` records provider/model/token/latency/cost metadata without prompt PII.

PostgreSQL UUID primary keys, UTC timestamps, JSONB for evolving extracted structures, uniqueness constraints for idempotency, and indexes on ownership/status/search columns are used. pgvector is enabled by the first migration. The vector dimension is intentionally not fixed in the schema yet; embedding model and dimensions will be chosen/configured in the AI phase.

### API endpoint proposal

All routes will be versioned under `/api/v1`.

| Area | Endpoints |
| --- | --- |
| Health | `GET /health`, `GET /ready` |
| Jobs | `GET/POST /job-descriptions`, `GET/PATCH/DELETE /job-descriptions/{id}` |
| Batches | `GET/POST /resume-batches`, `GET /resume-batches/{id}`, `POST /resume-batches/{id}/files` |
| Resumes | `GET /resumes/{id}`, `GET /resumes/{id}/status`, `GET /resumes/{id}/anonymized` |
| Candidates | `GET /candidates` with filters/sort, `GET /candidates/{id}`, `POST /candidates/compare` |
| Scores/evidence | `GET /candidates/{id}/scorecards/{job_id}`, `GET /evidence/{id}` |

JWT authentication and batch ownership checks were added after the Phase 2 ingestion work. Job-description CRUD routes are not implemented yet.

### Background processing workflow

1. Accept files, validate type/size, expand ZIP entries safely, and compute SHA-256.
2. Create or reuse a `resumes` row and a unique `processing_jobs` row per `(resume, step)`.
3. Queue parse → OCR fallback → PII detection/masking → profile extraction → embedding → scoring tasks.
4. Persist output and mark each step complete in a transaction before enqueueing its successor. Completed step keys are no-ops on retry.
5. Retry transient timeouts, 429s, and provider errors with bounded exponential backoff; route permanent/malformed-output failures to a visible failed status.

Original documents and identity mappings are access-controlled; only masked text is sent to external model providers. Uploaded archives must be checked for path traversal and decompression limits.

### Anonymization strategy

Parsing retains page-aware text and offsets. Presidio recognizers plus regex cover names, emails, phones, addresses, URLs, graduation years, and configurable institutions. Detection output is reviewed/normalized into stable placeholders (for example `[PERSON_1]`) while producing an offset map so evidence can still point to original pages and offsets. The identity mapping and original source are stored separately with application-level authenticated encryption and strict access controls; model prompts use only masked text. Detection confidence and replacement metadata are audited, and tests cover common formats and false-positive boundaries.

### Matching methodology

AI extracts structured requirements and anonymized candidate facts into validated JSON. Deterministic code calculates employment duration (union of overlapping date intervals), gaps, and weighted scores. Initial configurable score dimensions are technical skills, relevant experience, education, and role relevance; weights are normalized and versioned. Missing evidence contributes no positive credit and is represented as missing rather than inferred. Each component and overall score must cite one or more stored evidence references from the original document. AI may classify relevance against supplied facts but cannot invent qualifications or calculate dates/scores. Human reviewers retain final decision authority.

## Phase 1 setup

Requirements: Python 3.11+, Docker Desktop with Compose, and (for running the API/tests locally) a virtual environment.

1. Copy `.env.example` to `.env`; set a strong `SECRET_KEY` and a local PostgreSQL password. Keep the password in `DATABASE_URL` synchronized with `POSTGRES_PASSWORD`.
2. Start all services: `docker compose up --build -d`. Compose starts PostgreSQL/pgvector and Redis; the API container applies migrations before starting Uvicorn.
3. API docs: <http://localhost:8000/docs>; liveness: <http://localhost:8000/health>; database and Redis readiness: <http://localhost:8000/ready>.
4. To run the API on your machine while Docker runs the data services and worker, use `docker compose up -d db redis worker`, activate your virtual environment, then run `alembic upgrade head` and `uvicorn app.main:app --reload --host 127.0.0.1 --port 8000`. On Windows, the worker can also run locally with `celery -A app.core.celery_app:celery_app worker --pool=solo --loglevel=INFO` after starting only `db redis`.
5. Run foundation tests locally: `python -m pytest`.

For local processes, `.env` uses `localhost` and PostgreSQL host port `5433`. The API container overrides these URLs to use Compose service names `db` and `redis` on their internal ports. `docker compose exec api alembic upgrade head` can also apply migrations in a running API container.

## Configuration

Settings are loaded from environment variables (see `.env.example`). Upload, archive, OCR, storage, processing, anonymization, and AI extraction limits are configurable there. `DATABASE_URL` is a SQLAlchemy psycopg URL. Phase 4 sends only text from a verified anonymized artifact to Groq; API keys and source resume content are never logged.

## Current scope

Phases 1–5 include the FastAPI foundation, PostgreSQL/pgvector schema and migrations, Redis/Celery, asynchronous resume ingestion/OCR, JWT/RBAC, PII anonymization, job-description CRUD, Groq structured extraction from anonymized resumes, and deterministic experience calculation. Embeddings, vector search, scoring, ranking, and the React dashboard are later phases. No React frontend is present in this repository.

### Phase 2 resume ingestion

The upload API accepts repeated `files` form fields containing PDF, DOCX, or ZIP files. It validates MIME/type signatures, streams bytes to staging storage, expands only safe supported ZIP entries, writes original files under UUID-based storage keys, creates batch/resume/processing-job rows, commits, and queues a batch fan-out Celery task. Each resume then gets an individual worker task. Original bytes live under `storage/original`; structured page/section text is stored once as JSON under `storage/extracted`, while PostgreSQL stores only the path and processing metadata. Docker bind-mounts `./storage` so API and worker share data across container restarts.

PDF extraction keeps page boundaries. Pages below `OCR_MIN_TEXT_CHARS` use RapidOCR only when their image coverage also reaches `OCR_MIN_IMAGE_COVERAGE`; native and OCR text remain separately available per page, with confidence and OCR error metadata where present. DOCX extraction keeps paragraphs, heading sections, tables, paragraph indexes, and character offsets; page numbers remain null. ZIP traversal paths, links, encrypted entries, oversized entries, entry-count excesses, cumulative batch uncompressed-size excesses, and suspicious compression ratios are rejected. Unsupported archive members are listed in the batch's `rejected_files`.

Batch progress endpoints calculate counts from current PostgreSQL resume states. Duplicate content is not inserted twice within a batch; across batches, the `storage_key` is reused for matching SHA-256 content while each batch retains its own resume record. The processing text JSON file is canonical; extracted text is not duplicated into PostgreSQL.

Resume records retain upload, extraction, OCR, and total processing durations in milliseconds, along with file size, page count, extraction method/version, retry count, and safe error details. API and worker logs are JSON events containing identifiers and metrics only; they do not include resume text or API credentials.

To upload test files:

```powershell
curl.exe -X POST http://localhost:8000/api/v1/resumes/upload `
  -F "files=@resume-one.pdf" `
  -F "files=@resume-two.docx" `
  -F "files=@resume-archive.zip" `
  -F "batch_name=Backend applicants"
```

Use the returned `batch_id` with `GET /api/v1/resumes/batches/{batch_id}` to poll progress. Individual statuses are at `GET /api/v1/resumes/batches/{batch_id}/resumes`; extracted text is at `GET /api/v1/resumes/{resume_id}/extracted-text` after processing completes. Failed items can be retried individually or with the batch retry endpoint.

## Authentication and access control

For the step-by-step request sequence and expected responses, see [API_TESTING_GUIDE.md](API_TESTING_GUIDE.md).

Set `JWT_SECRET_KEY` to a randomly generated secret of at least 32 bytes in `.env`; keep it private and different from `SECRET_KEY`. `ACCESS_TOKEN_EXPIRE_MINUTES` controls short-lived bearer access tokens. Refresh tokens are random opaque values stored only as SHA-256 hashes in PostgreSQL, sent to browsers as HttpOnly, SameSite cookies, rotated on refresh, and revoked on logout. Reuse of a rotated token revokes its token family. Set `REFRESH_COOKIE_SECURE=true` when serving the API over HTTPS. The default `false` is for local HTTP development.

Apply the additive migration with `alembic upgrade head` locally or `docker compose up --build -d` when running the API container. It adds password/role columns and new token/identity-approval tables; it does not drop or rewrite existing tables. Existing Phase 1 user rows get the least-privilege `recruiter` role and a null password hash. Bootstrap the first administrator with `python -m app.cli create-admin`; if that email belongs to an old user row with no password hash, this command safely sets its password and grants admin role. Public registration always creates a recruiter. Only admins can provision additional roles through `POST /api/v1/auth/users`.

Auth endpoints:

- `POST /api/v1/auth/register` creates a recruiter (`full_name`, `email`, `password`, minimum 12 characters).
- `POST /api/v1/auth/login` accepts OAuth2 form fields `username` (email) and `password`, returns an access token, and sets a refresh cookie.
- `POST /api/v1/auth/refresh` rotates the refresh cookie and returns a new access token.
- `POST /api/v1/auth/logout` revokes the refresh token and clears the cookie.
- `GET /api/v1/auth/me` returns the authenticated user.
- `POST /api/v1/auth/users` lets an admin create a user with a selected role.
- `PATCH /api/v1/auth/users/{user_id}` lets an admin change a user's role, active state, name, or password (including setting credentials for legacy Phase 1 users).

Send `Authorization: Bearer <access_token>` to protected endpoints. Admins can access all batches. Recruiters can read and manage only batches they own; hiring managers have read-only access to batches explicitly owned by them. Unauthorized batch IDs return 404 to avoid disclosing whether another user's resource exists. Uploads require recruiter or admin. Candidate identity approvals are recorded at `POST /api/v1/identity-approvals/{resume_id}`; the separate `require_identity_reveal` dependency requires admin role or an explicit approval before any future identity reveal route can return mappings. Candidate identity reveal itself is not implemented because anonymization and identity mapping are not part of Phase 2.

For local CLI testing, first register a recruiter, then use the login endpoint in `/docs`. When running the API in Docker, bootstrap admin inside the container with `docker compose exec api python -m app.cli create-admin`.

The React application does not exist in this repository yet, so browser auth state and protected frontend routes are not included in this backend change.

Run all Phase 2 tests with `python -m pytest tests -q -p no:cacheprovider`. OCR tests use a mocked recognizer; the local RapidOCR smoke check was also run against an image-only PDF. Full worker/container execution requires Docker Desktop and the configured PostgreSQL/Redis services.

RESUME DATASET
https://www.kaggle.com/datasets/hadikp/resume-data-pdf

## Phase 4: job descriptions and structured extraction

Apply the additive migration with `alembic upgrade head` locally or `docker compose up --build -d` (the API container applies migrations at startup). Set `GROQ_API_KEY` in `.env`; `GROQ_MODEL`, `GROQ_TIMEOUT`, and `GROQ_MAX_RETRIES` configure the provider. Extraction can be disabled with `JD_EXTRACTION_ENABLED=false` or `RESUME_EXTRACTION_ENABLED=false`.

Start PostgreSQL and Redis, the API, and a Celery worker. Create a recruiter and authenticate in Swagger. Recruiters can manage only their own job descriptions and resume batches; admins can access all. Hiring managers have read access but cannot edit or trigger extraction.

Job-description APIs are `POST/GET /api/v1/job-descriptions`, `GET/PUT/DELETE /api/v1/job-descriptions/{jd_id}`, `POST /api/v1/job-descriptions/{jd_id}/extract`, `GET /api/v1/job-descriptions/{jd_id}/requirements`, and `PUT /api/v1/job-descriptions/{jd_id}/requirements`. Extraction is asynchronous; poll `extraction_status`. Manual requirement edits do not alter the original description.

Resume extraction APIs are `POST /api/v1/resumes/{resume_id}/extract`, `GET /api/v1/resumes/{resume_id}/profile`, `GET /api/v1/resumes/{resume_id}/extraction-status`, `POST /api/v1/resumes/batches/{batch_id}/extract`, `GET /api/v1/resumes/batches/{batch_id}/extraction-status`, and `POST /api/v1/resumes/{resume_id}/retry-extraction`. Anonymization must be `completed` before extraction can be queued. Facts include evidence snippets and backend-derived offsets; unsupported quotes are marked `rejected`.

Resume chunks are cached by anonymized content hash and extraction version under `storage/ai-cache`, so retries can reuse completed model responses. Deleting the resume removes its cache files. `api_usage_metrics` records model, operation, token counts (when returned), latency, success, and error code. This phase does not generate embeddings or candidate scores.

See [API_TESTING_GUIDE.md](API_TESTING_GUIDE.md) for request examples and expected status transitions.

## Phase 5: deterministic experience calculation

Apply the additive migration with `alembic upgrade head` locally or rebuild/start the API container so its startup migration advances to `0009_deterministic_experience`. After Phase 4 resume extraction completes, a Celery task calculates employment durations without calling an AI provider. The task can also be requested manually through the candidate experience API.

Employment source facts remain in `candidate_facts` with their original date strings and evidence. `employment_history` stores a normalized, evidence-linked projection with the original date text retained. Unsupported or missing dates are left uncertain; dates are not invented.

Date-only values use their exact day. Month-only start dates use the first of that month; month-only end dates include the entire month. Employment intervals are represented internally as half-open intervals, with the stated end date included. Overlapping and directly adjacent periods are merged before total days are counted. Career gaps are informational. Exact elapsed days are authoritative; year/month display uses complete calendar months per merged period, and leftover days are shown separately. Current roles end at the requested `as_of_date` (or the current Asia/Kolkata date).

Use the `candidate_profile_id` returned by `GET /api/v1/resumes/{resume_id}/profile` with `GET /api/v1/candidates/{candidate_id}/experience`, `GET /employment-history`, or `GET /career-gaps`. `POST /api/v1/candidates/{candidate_id}/calculate-experience` supports an optional `{"as_of_date":"YYYY-MM-DD"}` body for reproducible calculations. See [API_TESTING_GUIDE.md](API_TESTING_GUIDE.md) for expected statuses and examples.
