import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Resume, ResumeBatch, ResumeStatus


def refresh_batch_progress(db: Session, batch_id: uuid.UUID) -> ResumeBatch | None:
    batch = db.get(ResumeBatch, batch_id)
    if batch is None:
        return None

    rows = db.execute(
        select(Resume.status, func.count(Resume.id)).where(Resume.batch_id == batch_id).group_by(Resume.status)
    ).all()
    counts = {status: count for status, count in rows}
    queued = counts.get(ResumeStatus.queued, 0) + counts.get(ResumeStatus.uploaded, 0)
    processing = counts.get(ResumeStatus.processing, 0)
    completed = counts.get(ResumeStatus.completed, 0)
    failed = counts.get(ResumeStatus.failed, 0)
    total = queued + processing + completed + failed

    batch.total_files = total
    batch.queued_count = queued
    batch.processing_count = processing
    batch.completed_count = completed
    batch.failed_count = failed
    if total == 0:
        batch.status = "failed"
    elif queued or processing:
        batch.status = "processing" if processing or completed or failed else "queued"
    elif failed and completed:
        batch.status = "partially_completed"
    elif failed:
        batch.status = "failed"
    elif batch.rejected_files:
        batch.status = "partially_completed"
    else:
        batch.status = "completed"
    db.flush()
    return batch


def progress_percentage(batch: ResumeBatch) -> float:
    if not batch.total_files:
        return 0.0
    return round((batch.completed_count + batch.failed_count) * 100 / batch.total_files, 2)
