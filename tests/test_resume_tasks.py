import uuid
import shutil
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path

import pytest
from app.models import ProcessingJob, ProcessingStatus, Resume, ResumeBatch, ResumeStatus


@pytest.fixture
def tmp_path():
    path = Path(__file__).parent / "_runtime" / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class FakeDB:
    def __init__(self, resume, batch, job):
        self.resume = resume
        self.batch = batch
        self.job = job
        self.added = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, model, record_id):
        return {Resume: self.resume, ResumeBatch: self.batch, ProcessingJob: self.job}.get(model)

    def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        return {Resume: self.resume, ProcessingJob: self.job}.get(entity)

    def execute(self, statement):
        return SimpleNamespace(all=lambda: [(self.resume.status, 1)])

    def scalars(self, statement):
        return FakeScalarResult([self.resume.id])

    def add(self, value):
        self.added.append(value)

    def flush(self):
        return None

    def commit(self):
        return None


class FakeScalarResult(list):
    def all(self):
        return list(self)


def task_fakes(monkeypatch, status=ResumeStatus.queued):
    from app.tasks import resume_tasks

    now = datetime.now(timezone.utc)
    resume_id, batch_id = uuid.uuid4(), uuid.uuid4()
    resume = SimpleNamespace(
        id=resume_id,
        batch_id=batch_id,
        status=status,
        storage_key="original/batches/b/r/file.pdf",
        file_extension=".pdf",
        file_size=123,
        extracted_text_path="extracted/file.json" if status == ResumeStatus.completed else None,
        processing_started_at=None,
        processing_completed_at=None,
        processing_duration=None,
        error_message=None,
        retry_count=0,
        extraction_method=None,
        extraction_version="1" if status == ResumeStatus.completed else None,
        extraction_duration_ms=None,
        ocr_duration_ms=None,
        page_count=None,
    )
    batch = SimpleNamespace(
        id=batch_id,
        status="queued",
        total_files=1,
        queued_count=1,
        processing_count=0,
        completed_count=0,
        failed_count=0,
        rejected_files=[],
        updated_at=now,
    )
    job = SimpleNamespace(
        resume_id=resume_id,
        step="text_extraction_v1",
        idempotency_key=f"{resume_id}:text_extraction_v1",
        status=ProcessingStatus.pending,
        attempts=0,
        started_at=None,
        completed_at=None,
        error_message=None,
    )
    fake_db = FakeDB(resume, batch, job)
    monkeypatch.setattr(resume_tasks, "SessionLocal", lambda: fake_db)
    monkeypatch.setattr(resume_tasks.anonymize_resume, "apply_async", lambda **kwargs: None)
    return resume_tasks, fake_db, resume, batch, job


def test_process_resume_success_persists_extraction_and_batch_progress(monkeypatch, tmp_path):
    from app.tasks import resume_tasks

    tasks, fake_db, resume, batch, job = task_fakes(monkeypatch)
    monkeypatch.setattr(tasks.storage, "open_original", lambda key: tmp_path / "original.pdf")
    monkeypatch.setattr(tasks.storage, "write_extracted", lambda batch_id, resume_id, payload: "extracted/out.json")
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda path, extension: {"extraction_method": "pymupdf", "page_count": 1, "pages": [], "full_text": "text", "extraction_duration_ms": 11, "ocr_duration_ms": 0})
    monkeypatch.setattr(tasks.storage, "exists", lambda key: False)

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "completed"
    assert resume.status == ResumeStatus.completed
    assert resume.extracted_text_path == "extracted/out.json"
    assert resume.extraction_version == tasks.EXTRACTION_VERSION
    assert resume.extraction_duration_ms == 11
    assert resume.ocr_duration_ms == 0
    assert job.status == ProcessingStatus.completed
    assert batch.status == "completed"
    assert batch.completed_count == 1


def test_duplicate_completed_task_skips_extraction(monkeypatch):
    tasks, _, resume, _, _ = task_fakes(monkeypatch, status=ResumeStatus.completed)
    monkeypatch.setattr(tasks.storage, "exists", lambda key: True)
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda *args: (_ for _ in ()).throw(AssertionError("should not extract")))

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "completed"
    assert result["idempotent"] is True


def test_duplicate_processing_delivery_is_noop_while_first_worker_is_active(monkeypatch):
    tasks, _, resume, _, _ = task_fakes(monkeypatch, status=ResumeStatus.processing)
    resume.processing_started_at = datetime.now(timezone.utc)
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda *args: (_ for _ in ()).throw(AssertionError("already processing")))

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "processing"
    assert result["idempotent"] is True


def test_stale_processing_record_is_recovered_after_worker_interruption(monkeypatch, tmp_path):
    tasks, _, resume, _, job = task_fakes(monkeypatch, status=ResumeStatus.processing)
    resume.processing_started_at = datetime.now(timezone.utc) - timedelta(seconds=tasks.settings.resume_processing_timeout + 1)
    monkeypatch.setattr(tasks.storage, "open_original", lambda key: tmp_path / "original.pdf")
    monkeypatch.setattr(tasks.storage, "write_extracted", lambda *args: "extracted/recovered.json")
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda *args: {"extraction_method": "pymupdf", "page_count": 1})

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "completed"
    assert resume.status == ResumeStatus.completed
    assert resume.extracted_text_path == "extracted/recovered.json"
    assert resume.extraction_version == tasks.EXTRACTION_VERSION
    assert job.status == ProcessingStatus.completed


def test_persisted_current_extraction_is_reused_after_interruption(monkeypatch):
    tasks, _, resume, _, job = task_fakes(monkeypatch, status=ResumeStatus.processing)
    resume.processing_started_at = datetime.now(timezone.utc) - timedelta(seconds=tasks.settings.resume_processing_timeout + 1)
    payload = {
        "processing_version": tasks.EXTRACTION_VERSION,
        "extraction_method": "pymupdf",
        "extraction_duration_ms": 15,
        "ocr_duration_ms": 0,
        "page_count": 1,
        "pages": [],
        "full_text": "previously persisted text",
    }
    monkeypatch.setattr(tasks.storage, "exists", lambda key: True)
    monkeypatch.setattr(tasks.storage, "read_extracted", lambda key: payload)
    monkeypatch.setattr(tasks.storage, "open_original", lambda *args: (_ for _ in ()).throw(AssertionError("original should not be reopened")))
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda *args: (_ for _ in ()).throw(AssertionError("completed extraction should not repeat")))
    monkeypatch.setattr(tasks.storage, "write_extracted", lambda *args: (_ for _ in ()).throw(AssertionError("artifact should be reused")))

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "completed"
    assert resume.extracted_text_path == f"extracted/batches/{resume.batch_id}/{resume.id}/extracted_text.json"
    assert resume.extraction_version == tasks.EXTRACTION_VERSION
    assert job.status == ProcessingStatus.completed


def test_permanent_extraction_error_marks_resume_and_batch_failed(monkeypatch, tmp_path):
    from app.services.document_errors import InvalidResumeError

    tasks, _, resume, batch, job = task_fakes(monkeypatch)
    monkeypatch.setattr(tasks.storage, "open_original", lambda key: tmp_path / "invalid.pdf")
    monkeypatch.setattr(tasks.extraction_service, "extract", lambda *args: (_ for _ in ()).throw(InvalidResumeError("invalid PDF")))

    result = tasks.process_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "failed"
    assert resume.status == ResumeStatus.failed
    assert resume.error_message == "invalid PDF"
    assert job.status == ProcessingStatus.failed
    assert batch.status == "failed"
    assert batch.failed_count == 1


def test_retry_failed_resume_requeues_and_dispatches(monkeypatch):
    tasks, _, resume, batch, job = task_fakes(monkeypatch, status=ResumeStatus.failed)
    dispatched = []
    monkeypatch.setattr(tasks.process_resume, "apply_async", lambda **kwargs: dispatched.append(kwargs))

    result = tasks.retry_failed_resume.apply(args=[str(resume.id)], throw=True).get()

    assert result["status"] == "queued"
    assert resume.status == ResumeStatus.queued
    assert resume.retry_count == 1
    assert job.status == ProcessingStatus.pending
    assert batch.status == "queued"
    assert len(dispatched) == 1


def test_process_resume_batch_fans_out_individual_tasks(monkeypatch):
    tasks, _, resume, _, _ = task_fakes(monkeypatch)
    dispatched = []
    monkeypatch.setattr(tasks.process_resume, "apply_async", lambda **kwargs: dispatched.append(kwargs))

    result = tasks.process_resume_batch.apply(args=[str(resume.batch_id)], throw=True).get()

    assert result == {"batch_id": str(resume.batch_id), "status": "dispatched", "queued": 1}
    assert dispatched[0]["args"] == [str(resume.id)]
