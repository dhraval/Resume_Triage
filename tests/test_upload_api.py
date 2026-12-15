import io
import asyncio
import shutil
import uuid
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.api.routes import resumes as resume_routes
from app.core.database import get_db
from app.api.dependencies.auth import get_current_user
from app.main import app
from app.models import Resume, ResumeBatch
from app.core.upload_limits import UploadBodyLimitMiddleware


@pytest.fixture
def tmp_path():
    path = Path(__file__).parent / "_runtime" / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class FakeDB:
    def __init__(self):
        self.records = []

    def add(self, item):
        self.records.append(item)

    def flush(self):
        now = datetime.now(timezone.utc)
        for item in self.records:
            if isinstance(item, (Resume, ResumeBatch)):
                item.created_at = item.created_at or now
                item.updated_at = item.updated_at or now

    def commit(self):
        self.flush()

    def rollback(self):
        return None

    def get(self, model, record_id):
        return next((item for item in self.records if isinstance(item, model) and item.id == record_id), None)

    def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        if entity is Resume:
            params = statement.compile().params
            batch_id = params.get("batch_id_1")
            file_hash = params.get("file_hash_1")
            return next(
                (
                    item
                    for item in self.records
                    if isinstance(item, Resume)
                    and item.file_hash == file_hash
                    and (batch_id is None or item.batch_id == batch_id)
                ),
                None,
            )
        return None

    def execute(self, statement):
        counts = Counter(item.status for item in self.records if isinstance(item, Resume))
        return SimpleNamespace(all=lambda: list(counts.items()))


@pytest.fixture
def client(monkeypatch, tmp_path):
    fake_db = FakeDB()
    recruiter = SimpleNamespace(id=uuid.uuid4(), role="recruiter", is_active=True)
    monkeypatch.setattr(resume_routes.storage, "root", tmp_path)
    monkeypatch.setattr(resume_routes.celery_app, "send_task", lambda *args, **kwargs: SimpleNamespace(id="queued"))

    def override_db():
        yield fake_db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: recruiter
    with TestClient(app) as test_client:
        yield test_client, fake_db
    app.dependency_overrides.clear()


def sample_pdf(text: str = "Candidate resume") -> bytes:
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), text)
    result = pdf.tobytes()
    pdf.close()
    return result


def test_upload_request_limit_counts_streamed_body_without_buffering():
    async def scenario():
        sent = []

        async def inner(scope, receive, send):
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware = UploadBodyLimitMiddleware(inner, upload_path="/upload", max_bytes=4)
        scope = {"type": "http", "method": "POST", "path": "/upload", "headers": []}

        async def receive():
            return {"type": "http.request", "body": b"12345", "more_body": False}

        async def send(message):
            sent.append(message)

        await middleware(scope, receive, send)
        return sent

    sent = asyncio.run(scenario())
    assert sent[0]["status"] == 413


def test_upload_returns_queued_resume_without_waiting_for_worker(client):
    test_client, fake_db = client
    response = test_client.post(
        "/api/v1/resumes/upload",
        files=[
            ("files", ("candidate-one.pdf", sample_pdf(), "application/pdf")),
            ("files", ("candidate-two.pdf", sample_pdf("Different candidate"), "application/pdf")),
        ],
        data={"batch_name": "Backend roles"},
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["total_files"] == 2
    assert data["queued_files"] == 2
    assert data["status"] == "queued"
    assert len(data["resume_ids"]) == 2
    resume = next(item for item in fake_db.records if isinstance(item, Resume))
    assert resume.storage_key.startswith("original/batches/")
    assert resume.file_hash and len(resume.file_hash) == 64
    assert resume.upload_duration_ms is not None
    assert resume.storage_key not in response.text
    progress = test_client.get(f"/api/v1/resumes/batches/{data['batch_id']}")
    assert progress.status_code == 200
    assert progress.json()["queued_count"] == 2
    assert progress.json()["progress_percentage"] == 0


def test_zip_upload_and_duplicate_content_policy(client):
    test_client, fake_db = client
    pdf = sample_pdf()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("nested/candidate.pdf", pdf)
        zipped.writestr("readme.txt", "ignored")

    first = test_client.post(
        "/api/v1/resumes/upload",
        files=[("files", ("candidates.zip", archive.getvalue(), "application/zip"))],
    )
    assert first.status_code == 201, first.text
    first_data = first.json()["data"]
    assert first_data["total_files"] == 1
    assert first_data["rejected_files"][0]["filename"].endswith("readme.txt")

    # Repeating the same source in a later batch creates a new association but reuses its stored original.
    second = test_client.post(
        "/api/v1/resumes/upload",
        files=[("files", ("candidate.pdf", pdf, "application/pdf"))],
    )
    assert second.status_code == 201, second.text
    resumes = [item for item in fake_db.records if isinstance(item, Resume)]
    assert len(resumes) == 2
    assert resumes[0].storage_key == resumes[1].storage_key


def test_upload_rejects_mismatched_mime_and_extension(client):
    test_client, fake_db = client
    response = test_client.post(
        "/api/v1/resumes/upload",
        files=[("files", ("candidate.pdf", sample_pdf(), "text/plain"))],
    )

    assert response.status_code == 400
    assert "MIME" in response.json()["detail"]["rejected_files"][0]["reason"]
    batch = next(item for item in fake_db.records if isinstance(item, ResumeBatch))
    assert batch.status == "failed"


def test_upload_enforces_per_file_size_limit(client, monkeypatch):
    test_client, _ = client
    monkeypatch.setattr(resume_routes.settings, "max_file_size_mb", 0)
    monkeypatch.setattr(resume_routes, "MAX_FILE_BYTES", 1)
    response = test_client.post(
        "/api/v1/resumes/upload",
        files=[("files", ("candidate.pdf", sample_pdf(), "application/pdf"))],
    )

    assert response.status_code == 413
