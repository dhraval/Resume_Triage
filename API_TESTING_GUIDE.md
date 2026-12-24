# API Testing Guide

This guide walks through the APIs that are currently implemented. Test with local FastAPI at `http://127.0.0.1:8000` or replace that base URL with the port you selected. Swagger UI is at `/docs`.

## Before testing

1. Start PostgreSQL and Redis (`docker compose up -d db redis`).
2. Apply migrations (`alembic upgrade head`).
3. Start the API (`uvicorn app.main:app --reload --host 127.0.0.1 --port 8000`).
4. Start a Celery worker in a second terminal (`celery -A app.core.celery_app:celery_app worker --pool=solo --loglevel=INFO`).
5. Check `GET /ready`. Expect HTTP `200` and `{"status":"ready"}`.

The worker is needed for resume ingestion, anonymization, and AI extraction. The API can accept an upload without it, but a batch will not progress through processing. For Phase 4, set `GROQ_API_KEY` in `.env`; tests use mocked Groq calls and need no paid API access.

## 1. Register a recruiter

Use `POST /api/v1/auth/register` with JSON:

```json
{
  "full_name": "Taylor Recruiter",
  "email": "taylor@example.com",
  "password": "a-long-test-password"
}
```

Expected: HTTP `201`, with `id`, `full_name`, `email`, `role: "recruiter"`, and `is_active: true`. The response must not contain a password or password hash. Passwords must be 12â€“128 characters. Re-registering the same email should return `409`.

## 2. Log in and authorize Swagger

Use `POST /api/v1/auth/login` with **form data** (not JSON):

| Field | Value |
| --- | --- |
| `username` | `taylor@example.com` |
| `password` | The password used at registration |

Expected: HTTP `200`, an `access_token`, `token_type: "bearer"`, expiration seconds, and the user record. The response also sets an HttpOnly refresh-token cookie.

In Swagger, click **Authorize** and provide the same email and password in the OAuth2 form. Swagger sends the access token on protected API requests. Invalid credentials should return `401`; an inactive account should return `403`.

## 3. Confirm the authenticated user

Call `GET /api/v1/auth/me`.

Expected: HTTP `200` and the logged-in user's ID, name, email, role, and active state. Without a bearer token, expect `401`.

## 4. List existing batches

Call `GET /api/v1/resumes/batches`.

Expected: HTTP `200` with an array. A newly registered recruiter may receive an empty array. Recruiters see only batches they own; admins can see all batches.

## 5. Upload resumes

Call `POST /api/v1/resumes/upload` as an authorized recruiter. In Swagger, add one or more files under the `files` field. PDF, DOCX, and ZIP are supported. `batch_name` and `job_description_id` are optional. Create a job description first if you want to associate the batch with one.

Expected: HTTP `201` with a `data` object containing `batch_id`, `total_files`, `queued_files`, `status`, and `resume_ids`. For a valid upload, `status` should initially be `queued`. The API returns before extraction finishes.

Try a valid PDF, DOCX, and ZIP with supported documents inside. An unsupported or mismatched file should appear in `rejected_files`, or the request should return `400` if no usable resume remains. Oversized requests should return `413`. Hiring managers and unauthenticated users cannot upload (`403` and `401`, respectively).

## 6. Poll batch progress and resume status

Use the returned batch ID:

1. `GET /api/v1/resumes/batches/{batch_id}` â€” expect `200` with batch counts, status, and `progress_percentage`.
2. `GET /api/v1/resumes/batches/{batch_id}/resumes` â€” expect `200` with `items`, `total`, `limit`, and `offset`.
3. `GET /api/v1/resumes/{resume_id}` â€” expect `200` with file metadata and processing status.

Refresh these requests while the worker runs. A normal document should eventually reach `completed`; an extraction failure should reach `failed` with an error message. A user who does not own the batch should get `404` for that batch and its resumes.

## 7. Read extracted text

After a resume reaches `completed`, call `GET /api/v1/resumes/{resume_id}/extracted-text`.

Expected: HTTP `200` with structured extracted content. PDF output preserves page numbers; DOCX output preserves section/paragraph structure and does not invent page numbers. Before extraction completes, expect `409`.

For OCR coverage, upload an image-only/scanned PDF and verify that processing completes with an OCR extraction method in the resume metadata or extracted document data. Mixed PDFs can use both normal extraction and OCR.

## 8. Retry a failed resume (optional)

Only use this with a resume whose status is `failed`:

- `POST /api/v1/resumes/{resume_id}/retry`
- Or `POST /api/v1/resumes/batches/{batch_id}/retry-failed`

Expected: HTTP `202` and `status: "retry_queued"`. Retrying a non-failed resume should return `409`. The Celery worker must be running for the retry to execute.

## 9. Check role and ownership restrictions

Register a second recruiter and log in as that user. Request the first recruiter's batch ID. Expect `404`; private batch existence should not be disclosed. Recruiters can manage only their own batches. Hiring managers can read batches they own but cannot upload, retry, or delete resumes. Admins can access all batches.

To create a user with a selected role, first bootstrap an admin once with `python -m app.cli create-admin`, log in as that admin, and call `POST /api/v1/auth/users`. A recruiter attempting this endpoint should receive `403`. Admins can update a user with `PATCH /api/v1/auth/users/{user_id}`.

## 10. Refresh and logout

The login response sets the refresh cookie. In a browser-based Swagger session, call `POST /api/v1/auth/refresh`; expect `200`, a new access token, and a rotated refresh cookie. The browser should send and store the HttpOnly cookie automatically. Reusing an old rotated refresh token should return `401` and revoke that token family.

Call `POST /api/v1/auth/logout` with a valid access token. Expect HTTP `204`. A later refresh using the revoked cookie should return `401`. The access token may remain usable until its short expiration time.

## 11. Identity approval endpoint (limited current scope)

`POST /api/v1/identity-approvals/{resume_id}` accepts:

```json
{
  "grantee_user_id": "optional-user-uuid-or-null",
  "reason": "Candidate shortlisted with recruiter approval"
}
```

Expected: HTTP `201` for an admin or the recruiter who owns the resume's batch. This records an explicit approval. The identity reveal endpoint itself is not implemented yet, so approval does not return candidate identity data.

## 12. Follow ingestion in the logs

Events are JSON and deliberately omit original filenames, resume text, hashes, and candidate PII. Correlate them with `batch_id`, `resume_id`, and (for multi-file uploads) `input_index`.

- When the API runs locally, watch the terminal running Uvicorn.
- When the worker runs locally, watch the terminal running Celery.
- For Docker services, use `docker compose logs -f api worker`.

An ordinary upload should produce API events in roughly this order:

1. `resume_upload_started`
2. `resume_upload_file_received`
3. `resume_upload_file_staged`
4. `resume_upload_file_validated`
5. For ZIPs, `resume_zip_extraction_started`, `resume_zip_extraction_completed`, and per-entry validation/rejection events.
6. `resume_record_persisted` for each accepted resume, followed by `resume_upload_database_commit_completed`.
7. `resume_batch_enqueue_started` and `resume_batch_enqueued`.

The worker should then emit `resume_batch_tasks_dispatched`, `resume_processing_started`, and `resume_text_extraction_started`. On success it emits `resume_text_extraction_completed`, `resume_extracted_text_saved`, and `resume_processing_completed`. The extraction event reports counts and methods, not extracted text. OCR failures are reported as `resume_ocr_page_failed` with a page number and error type; the resume may still become `completed` with empty text if OCR failed and no native text was available. In that case, inspect the worker runtime and OCR dependency/model setup.

Rejected inputs emit `resume_upload_file_rejected`, `resume_zip_extraction_failed`, or `resume_zip_entry_rejected`, with a safe reason code and stage. A queue outage emits `resume_batch_enqueue_failed`; a worker extraction error emits `resume_processing_error`.

Status and follow-up API calls are also logged as `resume_batches_listed`, `resume_batch_status_read`, `resume_batch_items_read`, `resume_status_read`, and `resume_extracted_text_read`. Retry and delete requests emit `resume_retry_requested`, `resume_batch_retry_requested`, and `resume_deleted` after the corresponding operation is accepted/completed.

Example event (IDs and numeric values will differ):

```json
{"event":"resume_text_extraction_completed","resume_id":"...","batch_id":"...","extraction_method":"pymupdf","page_count":2,"extracted_character_count":3480,"ocr_page_count":1,"ocr_failed_page_count":0,"extraction_duration_ms":812,"ocr_duration_ms":0}
```

## 13. Job description management and extraction

Create a JD with `POST /api/v1/job-descriptions`:

```json
{
  "title": "Senior Python Developer",
  "company_name": "Example Co",
  "description": "Required: Python and FastAPI. Three or more years of backend experience. Docker is preferred.",
  "department": "Engineering",
  "location": "Remote",
  "employment_type": "Full-time",
  "status": "draft"
}
```

Expect `201`, a UUID, empty `requirements`, and `extraction_status: pending`. `GET /api/v1/job-descriptions` supports `search`, `status`, `limit`, and `offset`. Use `GET /api/v1/job-descriptions/{jd_id}` to read, `PUT` to update, and `DELETE` to soft-delete (returns `204`). Recruiters only see their own JDs; a different recruiter should get `404` for a private ID. Admins can access all JDs. Hiring managers have read-only access.

Queue structured requirements extraction with `POST /api/v1/job-descriptions/{jd_id}/extract`; expect `202`. Poll `GET /api/v1/job-descriptions/{jd_id}/requirements` until `completed` or `failed`. The output distinguishes `required_skills` from `preferred_skills`, and unspecified experience bounds stay null. Recruiters can edit structured fields with `PUT /api/v1/job-descriptions/{jd_id}/requirements`; the original description is retained.

## 14. Anonymized resume extraction

Wait until `GET /api/v1/resumes/{resume_id}` reports `anonymization_status: completed`. Then call `POST /api/v1/resumes/{resume_id}/extract`; expect `202`. If anonymization is pending or failed, expect `409` and no Groq request. Poll `GET /api/v1/resumes/{resume_id}/extraction-status`, then read `GET /api/v1/resumes/{resume_id}/profile` when complete.

The profile response contains `candidate_profile_id`, the anonymous candidate ID, supported top-level fields, facts, and evidence. Each fact includes an anonymized quote, backend-derived offsets, a page or generic section reference when available, and `verified`, `unverified`, or `rejected`. Employment facts have a consistent value shape: job title, company, original start/end date strings, current flag, responsibilities, and technologies. Dates remain unnormalized here. DOCX page numbers remain null. Claims with unsupported values are not marked verified.

For batch extraction, use `POST /api/v1/resumes/batches/{batch_id}/extract`, then poll `GET /api/v1/resumes/batches/{batch_id}/extraction-status`. Retry a failed item with `POST /api/v1/resumes/{resume_id}/retry-extraction`. One resume failure does not stop the rest of the batch. Successful chunk responses are cached by anonymized content hash and extraction version to avoid repeating completed provider calls.

## 15. Deterministic employment experience

Phase 4 extraction automatically queues calculation when it completes. To check the result, copy `candidate_profile_id` from `GET /api/v1/resumes/{resume_id}/profile`, then call `GET /api/v1/candidates/{candidate_id}/experience`. The response reports `calculation_status`, exact total days, calendar years/months, valid/invalid/uncertain record counts, merged periods, and informational career gaps. It can initially be `processing`; poll until `completed`, `partial`, or `insufficient_data`.

Trigger a manual/reproducible recalculation with `POST /api/v1/candidates/{candidate_id}/calculate-experience`:

```json
{
  "as_of_date": "2024-12-31"
}
```

The date is optional; if omitted, the service uses the current Asia/Kolkata date. Expect `202` and poll the experience endpoint. Repeating a calculation with the same employment facts, version, and as-of date is idempotent.

Inspect normalized individual records and their source evidence with `GET /api/v1/candidates/{candidate_id}/employment-history`. It includes original extracted date strings, normalized dates when valid, duration, calculation status/note, and evidence references. Use `GET /api/v1/candidates/{candidate_id}/career-gaps` for the gaps only. Missing or invalid dates remain uncertain/invalid and are excluded from totals; no gap is treated as a candidate penalty.

The current local database has no extracted employment facts yet. For a resume, first ensure anonymization is `completed`, call `POST /api/v1/resumes/{resume_id}/extract`, and wait for extraction to finish. The experience task runs after that extraction. If there are no employment facts, the calculation returns `insufficient_data` rather than treating the candidate as having zero experience.

## Endpoint quick reference

| Order | Method and path | Expected success |
| --- | --- | --- |
| 1 | `POST /api/v1/auth/register` | `201` recruiter created |
| 2 | `POST /api/v1/auth/login` | `200` access token; refresh cookie set |
| 3 | `GET /api/v1/auth/me` | `200` current user |
| 4 | `GET /api/v1/resumes/batches` | `200` owned batches |
| 5 | `POST /api/v1/resumes/upload` | `201` queued batch and resume IDs |
| 6 | `GET /api/v1/resumes/batches/{batch_id}` | `200` current counts/progress |
| 7 | `GET /api/v1/resumes/batches/{batch_id}/resumes` | `200` resume statuses |
| 8 | `GET /api/v1/resumes/{resume_id}` | `200` resume metadata |
| 9 | `GET /api/v1/resumes/{resume_id}/extracted-text` | `200` after completion; otherwise `409` |
| 10 | `POST /api/v1/job-descriptions` | `201` owned JD |
| 11 | `POST /api/v1/job-descriptions/{jd_id}/extract` | `202` queued extraction |
| 12 | `GET /api/v1/job-descriptions/{jd_id}/requirements` | `200` extraction status and requirements |
| 13 | `POST /api/v1/resumes/{resume_id}/extract` | `202` after anonymization completes |
| 14 | `GET /api/v1/resumes/{resume_id}/profile` | `200` candidate facts and evidence after extraction |
| 15 | `GET /api/v1/candidates/{candidate_id}/experience` | `200` calculated experience/status |
| 16 | `POST /api/v1/candidates/{candidate_id}/calculate-experience` | `202` queued calculation |
| 17 | `GET /api/v1/candidates/{candidate_id}/employment-history` | `200` normalized records and evidence |
| 18 | `GET /api/v1/candidates/{candidate_id}/career-gaps` | `200` informational gaps |
| Optional | Retry endpoints | `202` only for failed resume(s) |
| Optional | `POST /api/v1/auth/refresh` | `200` rotated access/refresh tokens |
| Optional | `POST /api/v1/auth/logout` | `204` refresh token revoked |

## Automated regression tests

From the project root, run:

```powershell
python -m pytest tests -q -p no:cacheprovider
```

The tests use mocked database/worker dependencies where appropriate; the upload-to-extraction path should also be checked manually with PostgreSQL, Redis, and a running Celery worker as described above.

## Implemented scope

Phases 1–5 provide the backend foundation, asynchronous ingestion/OCR, JWT and role-based access, PII anonymization, job-description management, structured Groq extraction from anonymized resumes, and deterministic evidence-backed employment experience calculations. Embeddings, candidate matching/scoring, and the React dashboard are not implemented yet.
