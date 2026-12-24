import logging
import random
import time
import uuid
from datetime import datetime, timedelta, timezone

from kombu.exceptions import OperationalError as BrokerOperationalError
from sqlalchemy.exc import OperationalError as DatabaseOperationalError
from sqlalchemy import select

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.telemetry import log_event
from app.models import (
    APIUsageMetric,
    CandidateIdentityMapping,
    CandidateProfile,
    ProcessingJob,
    ProcessingStatus,
    Resume,
    ResumeBatch,
    ResumeStatus,
)
from app.services.anonymization import (
    ANONYMIZATION_STEP,
    ANONYMIZATION_VERSION,
    PrivacyBoundaryError,
    RedactionConfig,
    anonymization_service,
    identity_mapping_service,
)
from app.services.batch_service import refresh_batch_progress
from app.services.document_errors import InvalidResumeError
from app.services.extraction_service import extraction_service
from app.services.extraction_version import EXTRACTION_STEP, EXTRACTION_VERSION
from app.services.storage_service import storage
from app.services.ai.groq_provider import ProviderError
from app.services.jd_extraction_service import extract_jd_requirements as run_jd_extraction, has_substantive_requirements
from app.services.resume_extraction_service import extract_resume_profile as run_resume_extraction
from app.models import JobDescription

logger = logging.getLogger(__name__)
def _job_for(db, resume_id: uuid.UUID, step: str = EXTRACTION_STEP) -> ProcessingJob:
    job = db.scalar(
        select(ProcessingJob).where(ProcessingJob.resume_id == resume_id, ProcessingJob.step == step)
    )
    if job is None:
        job = ProcessingJob(
            resume_id=resume_id,
            step=step,
            idempotency_key=f"{resume_id}:{step}",
            status=ProcessingStatus.pending,
            attempts=0,
        )
        db.add(job)
        db.flush()
    return job


def _mark_failed(resume_id: uuid.UUID, error: str, batch_id: uuid.UUID | None = None) -> None:
    with SessionLocal() as db:
        resume = db.get(Resume, resume_id)
        if resume is None:
            return
        resume.status = ResumeStatus.failed
        resume.error_message = error[:2000]
        resume.processing_completed_at = datetime.now(timezone.utc)
        if resume.processing_started_at:
            resume.processing_duration = max(0, int((resume.processing_completed_at - resume.processing_started_at).total_seconds() * 1000))
        job = _job_for(db, resume_id)
        job.status = ProcessingStatus.failed
        job.error_message = error[:2000]
        job.completed_at = datetime.now(timezone.utc)
        refresh_batch_progress(db, batch_id or resume.batch_id)
        db.commit()


@celery_app.task(
    bind=True,
    name="app.tasks.process_resume",
    max_retries=settings.resume_max_retries,
    autoretry_for=(DatabaseOperationalError,),
    retry_backoff=True,
    retry_jitter=True,
)
def process_resume(self, resume_id: str) -> dict:
    resume_uuid = uuid.UUID(resume_id)
    started_clock = time.monotonic()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        resume = db.scalar(select(Resume).where(Resume.id == resume_uuid).with_for_update())
        if resume is None:
            return {"resume_id": resume_id, "status": "missing"}
        batch_id = resume.batch_id
        if (
            resume.status == ResumeStatus.completed
            and resume.extraction_version == EXTRACTION_VERSION
            and storage.exists(resume.extracted_text_path)
        ):
            log_event(logger, logging.INFO, "resume_processing_skipped", resume_id=resume_id, batch_id=str(batch_id), reason="current_extraction_already_exists")
            return {"resume_id": resume_id, "status": "completed", "idempotent": True}

        is_redelivered = bool((self.request.delivery_info or {}).get("redelivered"))
        stale_processing = False
        if resume.status == ResumeStatus.processing and resume.processing_started_at:
            age = now - resume.processing_started_at
            if age < timedelta(seconds=settings.resume_processing_timeout) and not is_redelivered:
                if not self.request.retries:
                    return {"resume_id": resume_id, "status": "processing", "idempotent": True}
            else:
                stale_processing = True

        recovered_extraction = None
        recovered_key = f"extracted/batches/{batch_id}/{resume_uuid}/extracted_text.json"
        if storage.exists(recovered_key) and (self.request.retries or is_redelivered or stale_processing or resume.status == ResumeStatus.queued):
            try:
                candidate = storage.read_extracted(recovered_key)
                if candidate.get("processing_version") == EXTRACTION_VERSION:
                    recovered_extraction = candidate
            except (OSError, ValueError):
                recovered_extraction = None

        resume.status = ResumeStatus.processing
        resume.error_message = None
        resume.processing_started_at = now
        resume.processing_completed_at = None
        if self.request.retries:
            resume.retry_count += 1
        job = _job_for(db, resume_uuid)
        job.status = ProcessingStatus.running
        job.attempts += 1
        job.started_at = now
        job.completed_at = None
        job.error_message = None
        storage_key = resume.storage_key
        extension = resume.file_extension or ""
        file_size = resume.file_size
        attempt_number = job.attempts
        db.commit()

    log_event(logger, logging.INFO, "resume_processing_started", resume_id=resume_id, batch_id=str(batch_id), file_extension=extension, file_size=file_size, attempt=attempt_number)

    try:
        if recovered_extraction is not None:
            extracted = recovered_extraction
            extracted_key = recovered_key
            log_event(logger, logging.INFO, "resume_extraction_artifact_reused", resume_id=resume_id, batch_id=str(batch_id), processing_version=EXTRACTION_VERSION)
        else:
            source = storage.open_original(storage_key)
            log_event(logger, logging.INFO, "resume_text_extraction_started", resume_id=resume_id, batch_id=str(batch_id), file_extension=extension)
            extracted = extraction_service.extract(source, extension)
            for page in extracted.get("pages", []):
                if page.get("ocr_duration_ms") is None:
                    continue
                page_details = {
                    "resume_id": resume_id,
                    "batch_id": str(batch_id),
                    "page_number": page.get("page_number"),
                    "duration_ms": page.get("ocr_duration_ms"),
                    "recognized_character_count": len(page.get("ocr_text", "")),
                    "confidence": page.get("ocr_confidence"),
                }
                if page.get("ocr_error"):
                    log_event(logger, logging.WARNING, "resume_ocr_page_failed", **page_details, error_type=page["ocr_error"])
                else:
                    log_event(logger, logging.INFO, "resume_ocr_page_completed", **page_details)
            log_event(
                logger,
                logging.INFO,
                "resume_text_extraction_completed",
                resume_id=resume_id,
                batch_id=str(batch_id),
                extraction_method=extracted.get("extraction_method"),
                page_count=extracted.get("page_count"),
                extracted_character_count=len(extracted.get("full_text", "")),
                ocr_page_count=len(extracted.get("ocr_pages", [])),
                ocr_failed_page_count=sum(bool(page.get("ocr_error")) for page in extracted.get("pages", [])),
                extraction_duration_ms=extracted.get("extraction_duration_ms"),
                ocr_duration_ms=extracted.get("ocr_duration_ms", 0),
            )
            extracted["processing_version"] = EXTRACTION_VERSION
            extracted_key = storage.write_extracted(batch_id, resume_uuid, extracted)
            log_event(logger, logging.INFO, "resume_extracted_text_saved", resume_id=resume_id, batch_id=str(batch_id), storage_area="extracted", extracted_character_count=len(extracted.get("full_text", "")))
    except InvalidResumeError as exc:
        log_event(logger, logging.INFO, "resume_processing_rejected", resume_id=resume_id, batch_id=str(batch_id), error_type=type(exc).__name__)
        _mark_failed(resume_uuid, str(exc), batch_id)
        return {"resume_id": resume_id, "status": "failed", "error": str(exc)}
    except Exception as exc:
        log_event(logger, logging.ERROR, "resume_processing_error", resume_id=resume_id, batch_id=str(batch_id), error_type=type(exc).__name__)
        if self.request.retries < settings.resume_max_retries:
            with SessionLocal() as db:
                resume = db.get(Resume, resume_uuid)
                if resume is not None:
                    resume.status = ResumeStatus.queued
                    resume.error_message = f"Temporary processing error ({type(exc).__name__}); retry scheduled"
                    job = _job_for(db, resume_uuid)
                    job.status = ProcessingStatus.pending
                    job.error_message = resume.error_message
                    refresh_batch_progress(db, resume.batch_id)
                    db.commit()
            raise self.retry(exc=exc, countdown=min(2 ** (self.request.retries + 1), 60))
        _mark_failed(resume_uuid, f"Processing failed ({type(exc).__name__})", batch_id)
        raise

    elapsed_ms = int((time.monotonic() - started_clock) * 1000)
    with SessionLocal() as db:
        resume = db.get(Resume, resume_uuid)
        if resume is None:
            return {"resume_id": resume_id, "status": "deleted"}
        resume.extracted_text_path = extracted_key
        resume.extraction_method = extracted["extraction_method"]
        resume.extraction_version = EXTRACTION_VERSION
        resume.extraction_duration_ms = extracted.get("extraction_duration_ms")
        resume.ocr_duration_ms = extracted.get("ocr_duration_ms", 0)
        resume.page_count = extracted.get("page_count")
        resume.status = ResumeStatus.completed
        resume.error_message = None
        resume.processing_completed_at = datetime.now(timezone.utc)
        resume.processing_duration = elapsed_ms
        job = _job_for(db, resume_uuid)
        job.status = ProcessingStatus.completed
        job.completed_at = datetime.now(timezone.utc)
        job.error_message = None
        refresh_batch_progress(db, batch_id)
        db.commit()
    log_event(
        logger,
        logging.INFO,
        "resume_processing_completed",
        resume_id=resume_id,
        batch_id=str(batch_id),
        file_size=file_size,
        page_count=resume.page_count,
        extraction_method=resume.extraction_method,
        extraction_duration_ms=resume.extraction_duration_ms,
        ocr_duration_ms=resume.ocr_duration_ms,
        processing_duration_ms=elapsed_ms,
    )
    anonymize_resume.apply_async(args=[resume_id], task_id=f"resume:{resume_id}:{ANONYMIZATION_STEP}")
    log_event(logger, logging.INFO, "resume_anonymization_enqueued", resume_id=resume_id, batch_id=str(batch_id))
    return {"resume_id": resume_id, "status": "completed", "duration_ms": elapsed_ms}


@celery_app.task(
    bind=True,
    name="app.tasks.anonymize_resume",
    max_retries=settings.resume_max_retries,
    autoretry_for=(DatabaseOperationalError,),
    retry_backoff=True,
    retry_jitter=True,
)
def anonymize_resume(self, resume_id: str, *, force: bool = False) -> dict:
    resume_uuid = uuid.UUID(resume_id)
    started_clock = time.monotonic()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        resume = db.scalar(select(Resume).where(Resume.id == resume_uuid).with_for_update())
        if resume is None:
            return {"resume_id": resume_id, "status": "missing"}
        batch_id = resume.batch_id
        extracted_key = resume.extracted_text_path
        if not extracted_key or not storage.exists(extracted_key):
            return {"resume_id": resume_id, "status": "extraction_required"}

        has_mapping = db.scalar(
            select(CandidateIdentityMapping.id).where(CandidateIdentityMapping.resume_id == resume_uuid)
        )
        if (
            not force
            and resume.anonymization_status == "completed"
            and resume.anonymization_version == ANONYMIZATION_VERSION
            and storage.exists(resume.anonymized_text_path)
            and has_mapping is not None
        ):
            log_event(
                logger,
                logging.INFO,
                "resume_anonymization_skipped",
                resume_id=resume_id,
                batch_id=str(batch_id),
                reason="current_anonymization_already_exists",
            )
            return {"resume_id": resume_id, "status": "completed", "idempotent": True}

        resume.anonymization_status = "running"
        job = _job_for(db, resume_uuid, ANONYMIZATION_STEP)
        job.status = ProcessingStatus.running
        job.attempts += 1
        job.started_at = now
        job.completed_at = None
        job.error_message = None
        original_filename = resume.original_filename
        db.commit()

    log_event(logger, logging.INFO, "resume_anonymization_started", resume_id=resume_id, batch_id=str(batch_id))
    candidate_alias = f"CANDIDATE_{str(resume_uuid).split('-')[0].upper()}"

    try:
        extracted = storage.read_extracted(extracted_key)
        config = RedactionConfig.from_settings(candidate_alias=candidate_alias)
        result = anonymization_service.anonymize_document(
            extracted,
            config=config,
            original_filename=original_filename,
        )
        stats = result.artifact.get("statistics") or {}
        if not result.artifact.get("anonymization_completed") or not stats.get("residual_pii_check_passed"):
            raise PrivacyBoundaryError(
                f"residual PII detected after anonymization: {stats.get('residual_findings')}"
            )
        anon_key = storage.write_anonymized(batch_id, resume_uuid, result.artifact)
        log_event(
            logger,
            logging.INFO,
            "resume_anonymization_artifact_saved",
            resume_id=resume_id,
            batch_id=str(batch_id),
            storage_area="anonymized",
            total_redactions=stats.get("total_redactions", 0),
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "resume_anonymization_failed",
            resume_id=resume_id,
            batch_id=str(batch_id),
            error_type=type(exc).__name__,
        )
        with SessionLocal() as db:
            resume = db.get(Resume, resume_uuid)
            if resume is not None:
                resume.anonymization_status = "failed"
                job = _job_for(db, resume_uuid, ANONYMIZATION_STEP)
                job.status = ProcessingStatus.failed
                job.error_message = f"Anonymization failed ({type(exc).__name__})"
                job.completed_at = datetime.now(timezone.utc)
                db.commit()
        if not isinstance(exc, (PrivacyBoundaryError, ValueError)) and self.request.retries < settings.resume_max_retries:
            raise self.retry(exc=exc, countdown=min(2 ** (self.request.retries + 1), 60))
        return {"resume_id": resume_id, "status": "failed", "error_type": type(exc).__name__}

    elapsed_ms = int((time.monotonic() - started_clock) * 1000)
    with SessionLocal() as db:
        resume = db.get(Resume, resume_uuid)
        if resume is None:
            return {"resume_id": resume_id, "status": "deleted"}
        mapping = identity_mapping_service.upsert_mapping(db, resume_uuid, result.identity_payload)
        log_event(
            logger,
            logging.INFO,
            "resume_identity_mapping_encrypted",
            resume_id=resume_id,
            batch_id=str(batch_id),
            encryption_key_id=mapping.encryption_key_id,
        )
        profile = db.scalar(select(CandidateProfile).where(CandidateProfile.resume_id == resume_uuid))
        if profile is None:
            profile = CandidateProfile(
                resume_id=resume_uuid,
                anonymized_name=candidate_alias,
                extracted_data={},
            )
            db.add(profile)
        elif not profile.anonymized_name:
            profile.anonymized_name = candidate_alias
        resume.anonymized_text_path = anon_key
        resume.anonymization_status = "completed"
        resume.anonymization_version = ANONYMIZATION_VERSION
        job = _job_for(db, resume_uuid, ANONYMIZATION_STEP)
        job.status = ProcessingStatus.completed
        job.completed_at = datetime.now(timezone.utc)
        job.error_message = None
        db.commit()

    log_event(
        logger,
        logging.INFO,
        "resume_anonymization_completed",
        resume_id=resume_id,
        batch_id=str(batch_id),
        total_redactions=stats.get("total_redactions", 0),
        counts_by_type=stats.get("counts_by_type", {}),
        duration_ms=elapsed_ms,
    )
    return {"resume_id": resume_id, "status": "completed", "duration_ms": elapsed_ms, "total_redactions": stats.get("total_redactions", 0)}


@celery_app.task(
    name="app.tasks.process_resume_batch",
    max_retries=3,
    autoretry_for=(BrokerOperationalError, DatabaseOperationalError),
    retry_backoff=True,
)
def process_resume_batch(batch_id: str) -> dict:
    batch_uuid = uuid.UUID(batch_id)
    log_event(logger, logging.INFO, "resume_batch_task_started", batch_id=batch_id)
    with SessionLocal() as db:
        batch = db.get(ResumeBatch, batch_uuid)
        if batch is None:
            log_event(logger, logging.WARNING, "resume_batch_task_skipped", batch_id=batch_id, reason="batch_not_found")
            return {"batch_id": batch_id, "status": "missing", "queued": 0}
        resume_ids = list(
            db.scalars(
                select(Resume.id).where(
                    Resume.batch_id == batch_uuid,
                    Resume.status.in_([ResumeStatus.queued, ResumeStatus.uploaded]),
                )
            )
        )
    for resume_id in resume_ids:
        process_resume.apply_async(args=[str(resume_id)], task_id=f"resume:{resume_id}:{EXTRACTION_STEP}")
        log_event(logger, logging.INFO, "resume_task_dispatched", batch_id=batch_id, resume_id=str(resume_id), step=EXTRACTION_STEP)
    log_event(logger, logging.INFO, "resume_batch_tasks_dispatched", batch_id=batch_id, resume_count=len(resume_ids))
    return {"batch_id": batch_id, "status": "dispatched", "queued": len(resume_ids)}


@celery_app.task(
    name="app.tasks.retry_failed_resume",
    max_retries=3,
    autoretry_for=(BrokerOperationalError, DatabaseOperationalError),
    retry_backoff=True,
)
def retry_failed_resume(resume_id: str) -> dict:
    resume_uuid = uuid.UUID(resume_id)
    with SessionLocal() as db:
        resume = db.scalar(select(Resume).where(Resume.id == resume_uuid).with_for_update())
        if resume is None:
            log_event(logger, logging.WARNING, "resume_retry_skipped", resume_id=resume_id, reason="resume_not_found")
            return {"resume_id": resume_id, "status": "not_retryable"}
        if resume.status == ResumeStatus.failed:
            resume.status = ResumeStatus.queued
            resume.error_message = None
            resume.processing_started_at = None
            resume.processing_completed_at = None
            resume.retry_count += 1
        elif resume.status != ResumeStatus.queued:
            log_event(logger, logging.INFO, "resume_retry_skipped", resume_id=resume_id, batch_id=str(resume.batch_id), reason="resume_not_failed")
            return {"resume_id": resume_id, "status": "not_retryable"}
        job = _job_for(db, resume_uuid)
        job.status = ProcessingStatus.pending
        job.error_message = None
        job.completed_at = None
        refresh_batch_progress(db, resume.batch_id)
        db.commit()
    process_resume.apply_async(args=[resume_id], task_id=f"resume:{resume_id}:{EXTRACTION_STEP}:retry")
    log_event(logger, logging.INFO, "resume_retry_enqueued", resume_id=resume_id, batch_id=str(resume.batch_id), retry_count=resume.retry_count)
    return {"resume_id": resume_id, "status": "queued"}


@celery_app.task(bind=True, name="app.tasks.extract_jd_requirements", max_retries=settings.groq_max_retries)
def extract_jd_requirements_task(self, jd_id: str) -> dict:
    jd_uuid = uuid.UUID(jd_id)
    with SessionLocal() as db:
        jd = db.get(JobDescription, jd_uuid)
        if jd is None:
            return {"job_description_id": jd_id, "status": "missing"}
        if (jd.extraction_status == "completed" and jd.requirements_version == settings.ai_extraction_version
                and jd.extraction_model == settings.groq_model and has_substantive_requirements(jd.requirements)):
            return {"job_description_id": jd_id, "status": "completed", "idempotent": True}
        jd.extraction_status = "processing"
        db.commit()
        try:
            result = run_jd_extraction(db, jd)
            db.commit()
            return {"job_description_id": jd_id, "status": "completed", "requirements": result}
        except ProviderError as exc:
            db.rollback()
            jd = db.get(JobDescription, jd_uuid)
            db.add(APIUsageMetric(provider="groq", model_name=settings.groq_model, operation="jd_requirements", succeeded=False, error_code=exc.code))
            if jd:
                jd.extraction_status = "failed" if not exc.retryable or self.request.retries >= settings.groq_max_retries else "processing"
                db.commit()
            if exc.retryable and self.request.retries < settings.groq_max_retries:
                raise self.retry(exc=exc, countdown=exc.retry_after or min(2 ** (self.request.retries + 1), 60) + random.random() * 2)
            raise
        except Exception:
            db.rollback()
            jd = db.get(JobDescription, jd_uuid)
            db.add(APIUsageMetric(provider="groq", model_name=settings.groq_model, operation="jd_requirements", succeeded=False, error_code="invalid_output"))
            if jd:
                jd.extraction_status = "failed"
                db.commit()
            raise


@celery_app.task(bind=True, name="app.tasks.extract_resume_profile", max_retries=settings.groq_max_retries)
def extract_resume_profile_task(self, resume_id: str) -> dict:
    resume_uuid = uuid.UUID(resume_id)
    with SessionLocal() as db:
        resume = db.scalar(select(Resume).where(Resume.id == resume_uuid).with_for_update())
        if resume is None:
            return {"resume_id": resume_id, "status": "missing"}
        if resume.ai_extraction_status == "completed" and resume.profile and resume.profile.extraction_version == settings.ai_extraction_version and resume.profile.extraction_model == settings.groq_model:
            return {"resume_id": resume_id, "status": "completed", "idempotent": True}
        if resume.anonymization_status != "completed":
            resume.ai_extraction_status = "failed"
            resume.ai_extraction_error = "anonymization is not complete"
            db.commit()
            return {"resume_id": resume_id, "status": "failed", "error": "anonymization_required"}
        resume.ai_extraction_status = "processing"
        resume.ai_extraction_error = None
        if resume.profile:
            resume.profile.extraction_status = "processing"
        db.commit()
        try:
            profile = run_resume_extraction(db, resume)
            db.commit()
            profile_id = profile.id
            try:
                celery_app.send_task("app.tasks.calculate_candidate_experience", args=[str(profile_id)])
            except Exception as dispatch_error:
                log_event(logger, logging.ERROR, "candidate_experience_enqueue_failed", resume_id=resume_id, profile_id=str(profile_id), error_type=type(dispatch_error).__name__)
            return {"resume_id": resume_id, "status": "completed", "profile_id": str(profile_id)}
        except ProviderError as exc:
            db.rollback()
            resume = db.get(Resume, resume_uuid)
            db.add(APIUsageMetric(provider="groq", model_name=settings.groq_model, operation="resume_profile", succeeded=False, error_code=exc.code))
            if resume:
                resume.ai_extraction_status = "failed" if not exc.retryable or self.request.retries >= settings.groq_max_retries else "queued"
                resume.ai_extraction_error = f"AI provider error ({exc.code})"
                if resume.profile:
                    resume.profile.extraction_status = resume.ai_extraction_status
                db.commit()
            if exc.retryable and self.request.retries < settings.groq_max_retries:
                raise self.retry(exc=exc, countdown=exc.retry_after or min(2 ** (self.request.retries + 1), 60) + random.random() * 2)
            raise
        except Exception as exc:
            db.rollback()
            resume = db.get(Resume, resume_uuid)
            db.add(APIUsageMetric(provider="groq", model_name=settings.groq_model, operation="resume_profile", succeeded=False, error_code="invalid_output" if isinstance(exc, ValueError) else type(exc).__name__))
            if resume:
                resume.ai_extraction_status = "failed"
                resume.ai_extraction_error = f"Extraction failed ({type(exc).__name__})"
                if resume.profile:
                    resume.profile.extraction_status = "failed"
                db.commit()
            raise


@celery_app.task(name="app.tasks.process_resume_extraction_batch")
def process_resume_extraction_batch(batch_id: str) -> dict:
    batch_uuid = uuid.UUID(batch_id)
    with SessionLocal() as db:
        if db.get(ResumeBatch, batch_uuid) is None:
            return {"batch_id": batch_id, "status": "missing", "queued": 0}
        ids = list(db.scalars(select(Resume.id).where(Resume.batch_id == batch_uuid, Resume.anonymization_status == "completed", Resume.ai_extraction_status.in_(["pending", "queued", "failed"]))))
    for resume_uuid in ids:
        extract_resume_profile_task.apply_async(args=[str(resume_uuid)], task_id=f"resume:{resume_uuid}:ai-extract:{settings.ai_extraction_version}")
    return {"batch_id": batch_id, "status": "dispatched", "queued": len(ids)}
