import logging
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_batch_access, require_resume_access, require_roles, require_active_user
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import get_db
from app.core.telemetry import log_event, sanitize_db_error
from app.models import AuditLog, CandidateProfile, JobDescription, ProcessingJob, ProcessingStatus, Resume, ResumeBatch, ResumeStatus, User
from app.schemas.resume import BatchRead, ResumeList, ResumeRead, UploadData, UploadResponse
from app.services.anonymization import identity_mapping_service
from app.services.batch_service import progress_percentage, refresh_batch_progress
from app.services.document_errors import InvalidResumeError, ZipSafetyError
from app.services.extraction_version import EXTRACTION_STEP
from app.services.file_validation import extension_for, safe_display_filename, validate_upload_content
from app.services.storage_service import StagedFile, storage
from app.services.zip_service import zip_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/resumes", tags=["resumes"])
MAX_BATCH_BYTES = settings.max_batch_size_mb * 1024 * 1024
MAX_FILE_BYTES = settings.max_file_size_mb * 1024 * 1024


def _batch_schema(batch: ResumeBatch) -> BatchRead:
    return BatchRead(
        id=batch.id,
        job_description_id=batch.job_description_id,
        name=batch.name,
        status=batch.status,
        total_files=batch.total_files,
        queued_count=batch.queued_count,
        processing_count=batch.processing_count,
        completed_count=batch.completed_count,
        failed_count=batch.failed_count,
        progress_percentage=progress_percentage(batch),
        rejected_files=batch.rejected_files or [],
        created_at=batch.created_at,
        updated_at=batch.updated_at,
    )


def _record_rejection(batch: ResumeBatch, filename: str, reason: str) -> None:
    batch.rejected_files = [*(batch.rejected_files or []), {"filename": filename[:500], "reason": reason[:500]}]


def _cleanup(staged_files: list[StagedFile]) -> None:
    for staged in staged_files:
        staged.path.unlink(missing_ok=True)


def _rejection_code(reason: str) -> str:
    normalized = reason.lower()
    if "mime" in normalized or "extension" in normalized or "content do not match" in normalized:
        return "file_type_or_mime_mismatch"
    if "size" in normalized or "limit" in normalized or "oversized" in normalized:
        return "size_limit_exceeded"
    if "zip" in normalized or "archive" in normalized or "path traversal" in normalized or "symbolic link" in normalized:
        return "unsafe_or_invalid_archive"
    return "file_rejected"


@router.post("/upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
def upload_resumes(
    files: list[UploadFile] = File(...),
    job_description_id: uuid.UUID | None = Form(default=None),
    batch_name: str | None = Form(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("recruiter")),
) -> UploadResponse:
    upload_started_clock = time.perf_counter()
    if not files:
        log_event(logger, logging.WARNING, "resume_upload_rejected", user_id=str(user.id), reason_code="empty_file_list")
        raise HTTPException(status_code=400, detail="at least one file is required")
    if len(files) > settings.max_files_per_batch:
        log_event(logger, logging.WARNING, "resume_upload_rejected", user_id=str(user.id), input_file_count=len(files), reason_code="too_many_files")
        raise HTTPException(status_code=413, detail="too many uploaded parts")
    if job_description_id is not None:
        job = db.get(JobDescription, job_description_id)
        if job is None or (user.role != "admin" and job.owner_id != user.id):
            log_event(logger, logging.WARNING, "resume_upload_rejected", user_id=str(user.id), job_description_id=str(job_description_id), reason_code="job_description_not_found")
            raise HTTPException(status_code=404, detail="job description not found")
        log_event(logger, logging.INFO, "resume_upload_job_description_validated", user_id=str(user.id), job_description_id=str(job_description_id))

    now = datetime.now(timezone.utc)
    batch = ResumeBatch(
        id=uuid.uuid4(),
        owner_id=user.id,
        job_description_id=job_description_id,
        name=(batch_name or f"Resume batch {now:%Y-%m-%d %H:%M UTC}")[:250],
        status="queued",
        total_files=0,
        queued_count=0,
        processing_count=0,
        completed_count=0,
        failed_count=0,
        rejected_files=[],
    )
    log_event(logger, logging.INFO, "resume_upload_started", batch_id=str(batch.id), user_id=str(user.id), input_file_count=len(files), job_description_attached=job_description_id is not None)
    staged_for_cleanup: list[StagedFile] = []
    extracted_inputs: list[tuple[str, str, str, StagedFile]] = []
    newly_saved_keys: list[str] = []
    total_uploaded_bytes = 0
    try:
        total_zip_uncompressed_bytes = 0
        for input_index, upload in enumerate(files, start=1):
            display_name = safe_display_filename(upload.filename or "unnamed")
            extension = extension_for(display_name)
            log_event(logger, logging.INFO, "resume_upload_file_received", batch_id=str(batch.id), input_index=input_index, file_extension=extension or "unknown", declared_mime=upload.content_type or "unknown")
            if extension not in {".pdf", ".docx", ".zip"}:
                _record_rejection(batch, display_name, "only PDF, DOCX, and ZIP files are supported")
                log_event(logger, logging.WARNING, "resume_upload_file_rejected", batch_id=str(batch.id), input_index=input_index, stage="extension_check", reason_code="unsupported_extension")
                continue

            remaining = MAX_BATCH_BYTES - total_uploaded_bytes
            if remaining <= 0:
                _record_rejection(batch, display_name, "total batch upload size limit exceeded")
                log_event(logger, logging.WARNING, "resume_upload_file_rejected", batch_id=str(batch.id), input_index=input_index, stage="size_check", reason_code="batch_size_limit_exceeded")
                continue
            per_upload_limit = MAX_FILE_BYTES if extension in {".pdf", ".docx"} else MAX_BATCH_BYTES
            stage_limit = min(per_upload_limit, remaining)
            try:
                staged = storage.stage_stream(upload.file, stage_limit)
            except ValueError as exc:
                reason = "total batch upload size limit exceeded" if stage_limit == remaining and remaining < per_upload_limit else "file exceeds configured upload size limit"
                log_event(logger, logging.WARNING, "resume_upload_file_rejected", batch_id=str(batch.id), input_index=input_index, stage="stream_to_staging", reason_code=_rejection_code(reason), error_type=type(exc).__name__)
                raise HTTPException(status_code=413, detail=reason) from exc
            staged_for_cleanup.append(staged)
            total_uploaded_bytes += staged.size
            log_event(logger, logging.INFO, "resume_upload_file_staged", batch_id=str(batch.id), input_index=input_index, file_extension=extension, file_size=staged.size)

            try:
                canonical_mime = validate_upload_content(staged.path, extension, upload.content_type)
            except InvalidResumeError as exc:
                _record_rejection(batch, display_name, str(exc))
                log_event(logger, logging.WARNING, "resume_upload_file_rejected", batch_id=str(batch.id), input_index=input_index, stage="content_validation", reason_code=_rejection_code(str(exc)), error_type=type(exc).__name__)
                continue
            log_event(logger, logging.INFO, "resume_upload_file_validated", batch_id=str(batch.id), input_index=input_index, file_extension=extension, canonical_mime=canonical_mime, file_size=staged.size)

            if extension == ".zip":
                log_event(logger, logging.INFO, "resume_zip_extraction_started", batch_id=str(batch.id), input_index=input_index, archive_size=staged.size)
                try:
                    remaining_uncompressed = settings.max_zip_uncompressed_size_mb * 1024 * 1024 - total_zip_uncompressed_bytes
                    archive_result = zip_service.extract(staged, max_uncompressed_size=remaining_uncompressed)
                except ZipSafetyError as exc:
                    _record_rejection(batch, display_name, str(exc))
                    log_event(logger, logging.WARNING, "resume_zip_extraction_failed", batch_id=str(batch.id), input_index=input_index, reason_code=_rejection_code(str(exc)), error_type=type(exc).__name__)
                    continue
                total_zip_uncompressed_bytes += archive_result.uncompressed_size
                log_event(logger, logging.INFO, "resume_zip_extraction_completed", batch_id=str(batch.id), input_index=input_index, accepted_entries=len(archive_result.files), rejected_entries=len(archive_result.rejected), uncompressed_bytes=archive_result.uncompressed_size)
                for archive_entry_index, item in enumerate(archive_result.rejected, start=1):
                    _record_rejection(batch, f"{display_name}: {item['filename']}", item["reason"])
                    log_event(logger, logging.WARNING, "resume_zip_entry_rejected", batch_id=str(batch.id), input_index=input_index, archive_entry_index=archive_entry_index, file_extension=extension_for(item["filename"]) or "unknown", reason_code=_rejection_code(item["reason"]))
                for archive_entry_index, item in enumerate(archive_result.files, start=1):
                    staged_for_cleanup.append(item.staged)
                    try:
                        mime = validate_upload_content(item.staged.path, item.extension)
                    except InvalidResumeError as exc:
                        _record_rejection(batch, f"{display_name}: {item.filename}", str(exc))
                        log_event(logger, logging.WARNING, "resume_zip_entry_rejected", batch_id=str(batch.id), input_index=input_index, archive_entry_index=archive_entry_index, file_extension=item.extension, reason_code=_rejection_code(str(exc)), error_type=type(exc).__name__)
                        continue
                    extracted_inputs.append((item.filename, item.extension, mime, item.staged))
                    log_event(logger, logging.INFO, "resume_zip_entry_validated", batch_id=str(batch.id), input_index=input_index, archive_entry_index=archive_entry_index, file_extension=item.extension, file_size=item.staged.size)
            else:
                extracted_inputs.append((display_name, extension, canonical_mime, staged))

        if len(extracted_inputs) > settings.max_files_per_batch:
            for filename, _, _, staged in extracted_inputs[settings.max_files_per_batch :]:
                _record_rejection(batch, filename, "maximum number of resumes per batch exceeded")
                staged.path.unlink(missing_ok=True)
            extracted_inputs = extracted_inputs[: settings.max_files_per_batch]

        if not extracted_inputs:
            batch.status = "failed"
            db.add(batch)
            db.commit()
            log_event(logger, logging.WARNING, "resume_upload_batch_rejected", batch_id=str(batch.id), rejected_file_count=len(batch.rejected_files or []), reason_code="no_valid_resumes")
            raise HTTPException(status_code=400, detail={"message": "no valid resume files were found", "batch_id": str(batch.id), "rejected_files": batch.rejected_files})

        db.add(batch)
        db.flush()
        resume_ids: list[uuid.UUID] = []
        duplicate_count = 0
        created_resume_logs: list[dict] = []
        for accepted_index, (filename, extension, mime, staged) in enumerate(extracted_inputs, start=1):
            existing_in_batch = db.scalar(
                select(Resume).where(Resume.batch_id == batch.id, Resume.file_hash == staged.sha256)
            )
            if existing_in_batch is not None:
                duplicate_count += 1
                resume_ids.append(existing_in_batch.id)
                log_event(logger, logging.INFO, "resume_upload_duplicate_detected", batch_id=str(batch.id), resume_id=str(existing_in_batch.id), scope="in_batch")
                created_resume_logs.append({"resume_id": str(existing_in_batch.id), "file_extension": extension, "file_size": staged.size, "duplicate_in_batch": True, "original_reused": True})
                continue

            # Content-addressed reuse across batches avoids storing the same original bytes twice.
            existing_anywhere = db.scalar(select(Resume).where(Resume.file_hash == staged.sha256).limit(1))
            resume_id = uuid.uuid4()
            if existing_anywhere is not None:
                storage_key = existing_anywhere.storage_key
                staged.path.unlink(missing_ok=True)
                original_reused = True
                log_event(logger, logging.INFO, "resume_upload_duplicate_detected", batch_id=str(batch.id), resume_id=str(resume_id), scope="cross_batch")
            else:
                storage_key = storage.save_original(staged, batch.id, resume_id, extension)
                newly_saved_keys.append(storage_key)
                original_reused = False
                log_event(logger, logging.INFO, "resume_upload_original_saved", batch_id=str(batch.id), resume_id=str(resume_id), file_extension=extension, file_size=staged.size)

            resume = Resume(
                id=resume_id,
                batch_id=batch.id,
                job_description_id=job_description_id,
                original_filename=filename[:500],
                storage_key=storage_key,
                file_hash=staged.sha256,
                mime_type=mime,
                file_extension=extension,
                file_size=staged.size,
                upload_duration_ms=int((time.perf_counter() - upload_started_clock) * 1000),
                status=ResumeStatus.queued,
                retry_count=0,
                upload_started_at=now,
                uploaded_at=now,
            )
            db.add(resume)
            db.flush()
            db.add(
                ProcessingJob(
                    resume_id=resume_id,
                    step=EXTRACTION_STEP,
                    status=ProcessingStatus.pending,
                    idempotency_key=f"{resume_id}:{EXTRACTION_STEP}",
                    attempts=0,
                )
            )
            resume_ids.append(resume_id)
            created_resume_logs.append({"resume_id": str(resume_id), "file_extension": extension, "file_size": staged.size, "duplicate_in_batch": False, "original_reused": original_reused, "accepted_index": accepted_index})

        refresh_batch_progress(db, batch.id)
        log_event(logger, logging.INFO, "resume_upload_database_commit_started", batch_id=str(batch.id), candidate_resume_count=len(resume_ids))
        db.commit()
        for record_log in created_resume_logs:
            log_event(logger, logging.INFO, "resume_record_persisted", batch_id=str(batch.id), **record_log)
        log_event(logger, logging.INFO, "resume_upload_database_commit_completed", batch_id=str(batch.id), persisted_resume_count=len(created_resume_logs), duplicate_count=duplicate_count, rejected_file_count=len(batch.rejected_files or []))
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        for key in newly_saved_keys:
            storage.delete_key(key)
        log_event(logger, logging.ERROR, "resume_upload_database_failure", batch_id=str(batch.id), **sanitize_db_error(exc))
        raise HTTPException(status_code=500, detail="could not save resume batch") from exc
    finally:
        _cleanup(staged_for_cleanup)

    try:
        log_event(logger, logging.INFO, "resume_batch_enqueue_started", batch_id=str(batch.id), queued_resume_count=len(resume_ids))
        celery_app.send_task(
            "app.tasks.process_resume_batch",
            args=[str(batch.id)],
            task_id=f"batch:{batch.id}:process",
        )
        log_event(logger, logging.INFO, "resume_batch_enqueued", batch_id=str(batch.id), queued_resume_count=len(resume_ids))
    except Exception as exc:
        log_event(logger, logging.ERROR, "resume_batch_enqueue_failed", batch_id=str(batch.id), error_type=type(exc).__name__)
        with db.begin():
            failed_batch = db.get(ResumeBatch, batch.id)
            if failed_batch:
                for resume in db.scalars(select(Resume).where(Resume.batch_id == batch.id)):
                    resume.status = ResumeStatus.failed
                    resume.error_message = "Processing queue unavailable; use retry after the worker is online"
                    job = db.scalar(select(ProcessingJob).where(ProcessingJob.resume_id == resume.id))
                    if job:
                        job.status = ProcessingStatus.failed
                        job.error_message = resume.error_message
                refresh_batch_progress(db, batch.id)
        raise HTTPException(status_code=503, detail={"message": "files were saved but could not be queued", "batch_id": str(batch.id)}) from exc

    rejected = batch.rejected_files or []
    upload_duration_ms = int((time.perf_counter() - upload_started_clock) * 1000)
    log_event(
        logger,
        logging.INFO,
        "resume_batch_uploaded",
        batch_id=str(batch.id),
        accepted_files=batch.total_files,
        rejected_files=len(rejected),
        uploaded_bytes=total_uploaded_bytes,
        upload_duration_ms=upload_duration_ms,
    )
    return UploadResponse(
        code=201,
        message="Resume batch uploaded successfully",
        data=UploadData(
            batch_id=batch.id,
            total_files=batch.total_files,
            queued_files=batch.queued_count,
            status=batch.status,
            resume_ids=resume_ids,
            duplicate_count=duplicate_count,
            rejected_files=rejected,
        ),
    )


@router.get("/batches", response_model=list[BatchRead])
def list_batches(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_active_user),
) -> list[BatchRead]:
    query = select(ResumeBatch)
    if user.role != "admin":
        query = query.where(ResumeBatch.owner_id == user.id)
    batches = db.scalars(query.order_by(ResumeBatch.created_at.desc()).limit(limit).offset(offset)).all()
    for batch in batches:
        refresh_batch_progress(db, batch.id)
    db.commit()
    log_event(logger, logging.INFO, "resume_batches_listed", user_id=str(user.id), batch_count=len(batches), limit=limit, offset=offset)
    return [_batch_schema(batch) for batch in batches]


@router.get("/batches/{batch_id}", response_model=BatchRead)
def get_batch(batch_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> BatchRead:
    require_batch_access(db, batch_id, user)
    batch = refresh_batch_progress(db, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="batch not found")
    db.commit()
    log_event(logger, logging.INFO, "resume_batch_status_read", batch_id=str(batch_id), user_id=str(user.id), status=batch.status, total_files=batch.total_files, completed_count=batch.completed_count, failed_count=batch.failed_count, progress_percentage=progress_percentage(batch))
    return _batch_schema(batch)


@router.get("/batches/{batch_id}/resumes", response_model=ResumeList)
def list_batch_resumes(
    batch_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_active_user),
) -> ResumeList:
    require_batch_access(db, batch_id, user)
    query = select(Resume).where(Resume.batch_id == batch_id).order_by(Resume.created_at, Resume.id)
    items = db.scalars(query.limit(limit).offset(offset)).all()
    total = db.scalar(select(func.count(Resume.id)).where(Resume.batch_id == batch_id)) or 0
    log_event(logger, logging.INFO, "resume_batch_items_read", batch_id=str(batch_id), user_id=str(user.id), returned_count=len(items), total_count=total, limit=limit, offset=offset)
    return ResumeList(items=items, total=total, limit=limit, offset=offset)


@router.get("/{resume_id}", response_model=ResumeRead)
def get_resume(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> Resume:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user)
    log_event(logger, logging.INFO, "resume_status_read", resume_id=str(resume_id), batch_id=str(resume.batch_id), user_id=str(user.id), status=resume.status.value if isinstance(resume.status, ResumeStatus) else str(resume.status), extraction_method=resume.extraction_method, page_count=resume.page_count)
    return resume


@router.get("/{resume_id}/extracted-text")
def get_extracted_text(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user)
    if resume.status != ResumeStatus.completed or not resume.extracted_text_path:
        raise HTTPException(status_code=409, detail="resume text is not available yet")
    try:
        payload = storage.read_extracted(resume.extracted_text_path)
        log_event(logger, logging.INFO, "resume_extracted_text_read", resume_id=str(resume_id), batch_id=str(resume.batch_id), user_id=str(user.id), extraction_method=payload.get("extraction_method"), page_count=payload.get("page_count"), extracted_character_count=len(payload.get("full_text", "")))
        return payload
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="stored extracted text is unavailable") from exc


@router.get("/{resume_id}/anonymized")
def get_anonymized_text(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user)
    if resume.anonymization_status != "completed" or not resume.anonymized_text_path:
        raise HTTPException(status_code=409, detail="anonymized resume text is not available yet")
    try:
        payload = storage.read_anonymized(resume.anonymized_text_path)
        log_event(
            logger,
            logging.INFO,
            "resume_anonymized_text_read",
            resume_id=str(resume_id),
            batch_id=str(resume.batch_id),
            user_id=str(user.id),
            anonymization_version=payload.get("anonymization_version"),
            total_redactions=(payload.get("statistics") or {}).get("total_redactions", 0),
        )
        return payload
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="stored anonymized text is unavailable") from exc


@router.post("/{resume_id}/anonymize", status_code=status.HTTP_202_ACCEPTED)
def queue_anonymize_resume(
    resume_id: uuid.UUID,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("recruiter")),
) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    if resume.status != ResumeStatus.completed or not resume.extracted_text_path:
        raise HTTPException(status_code=409, detail="resume extraction must complete before anonymization")
    celery_app.send_task("app.tasks.anonymize_resume", args=[str(resume_id)], kwargs={"force": force})
    log_event(logger, logging.INFO, "resume_anonymization_requested", resume_id=str(resume_id), batch_id=str(resume.batch_id), user_id=str(user.id), force=force)
    return {"resume_id": resume_id, "status": "anonymization_queued"}


class ShortlistRequest(BaseModel):
    shortlisted: bool = True


@router.post("/{resume_id}/shortlist")
def set_shortlist_status(
    resume_id: uuid.UUID,
    payload: ShortlistRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("recruiter")),
) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    alias = f"CANDIDATE_{str(resume.id).split('-')[0].upper()}"
    profile = db.scalar(select(CandidateProfile).where(CandidateProfile.resume_id == resume.id))
    if profile is None:
        profile = CandidateProfile(resume_id=resume.id, anonymized_name=alias, extracted_data={})
        db.add(profile)
        db.flush()
    elif not profile.anonymized_name:
        profile.anonymized_name = alias

    now = datetime.now(timezone.utc)
    profile.shortlisted = payload.shortlisted
    profile.shortlisted_at = now if payload.shortlisted else None
    profile.shortlisted_by_user_id = user.id if payload.shortlisted else None
    db.add(
        AuditLog(
            actor_user_id=user.id,
            resume_id=resume.id,
            action="candidate_shortlisted" if payload.shortlisted else "candidate_unshortlisted",
            details={"actor_role": user.role},
        )
    )
    db.commit()
    log_event(logger, logging.INFO, "candidate_shortlist_updated", resume_id=str(resume_id), user_id=str(user.id), shortlisted=payload.shortlisted)
    return {
        "resume_id": resume.id,
        "candidate_alias": profile.anonymized_name,
        "shortlisted": profile.shortlisted,
        "shortlisted_at": profile.shortlisted_at,
    }


@router.get("/{resume_id}/identity")
def reveal_candidate_identity(
    resume_id: uuid.UUID,
    override: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(require_active_user),
) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    return identity_mapping_service.reveal_identity(db, resume, user, override=override)


@router.post("/{resume_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_resume(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    if resume.status != ResumeStatus.failed:
        raise HTTPException(status_code=409, detail="only failed resumes can be retried")
    celery_app.send_task("app.tasks.retry_failed_resume", args=[str(resume_id)])
    log_event(logger, logging.INFO, "resume_retry_requested", resume_id=str(resume_id), batch_id=str(resume.batch_id), user_id=str(user.id), retry_count=resume.retry_count)
    return {"resume_id": resume_id, "status": "retry_queued"}


@router.post("/batches/{batch_id}/retry-failed", status_code=status.HTTP_202_ACCEPTED)
def retry_batch_failed(batch_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))) -> dict:
    batch = require_batch_access(db, batch_id, user, write=True)
    resume_ids = list(
        db.scalars(
            select(Resume.id).where(Resume.batch_id == batch_id, Resume.status == ResumeStatus.failed)
        )
    )
    for resume_id in resume_ids:
        celery_app.send_task("app.tasks.retry_failed_resume", args=[str(resume_id)])
    log_event(logger, logging.INFO, "resume_batch_retry_requested", batch_id=str(batch_id), user_id=str(user.id), queued_files=len(resume_ids))
    return {"batch_id": batch_id, "queued_files": len(resume_ids), "status": "retry_queued"}


@router.delete("/{resume_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_resume(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))) -> None:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    if resume.status == ResumeStatus.processing:
        raise HTTPException(status_code=409, detail="cannot delete a resume while it is processing")
    batch_id = resume.batch_id
    storage_key = resume.storage_key
    extracted_key = resume.extracted_text_path
    anonymized_key = resume.anonymized_text_path
    db.delete(resume)
    refresh_batch_progress(db, batch_id)
    db.commit()
    log_event(logger, logging.INFO, "resume_deleted", resume_id=str(resume_id), batch_id=str(batch_id), user_id=str(user.id))
    if not db.scalar(select(Resume.id).where(Resume.storage_key == storage_key).limit(1)):
        storage.delete_key(storage_key)
    storage.delete_key(extracted_key)
    storage.delete_key(anonymized_key)
    storage.delete_resume_directory(batch_id, resume_id)
