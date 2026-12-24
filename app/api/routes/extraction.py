import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_active_user, require_batch_access, require_resume_access, require_roles
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import get_db
from app.models import CandidateFact, CandidateProfile, Resume, ResumeBatch, User

router = APIRouter(prefix="/resumes", tags=["resume-extraction"])


@router.post("/batches/{batch_id}/extract", status_code=202)
def queue_batch_extraction(batch_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    batch = require_batch_access(db, batch_id, user, write=True)
    if not settings.resume_extraction_enabled:
        raise HTTPException(status_code=503, detail="resume extraction is disabled")
    resumes = db.scalars(select(Resume).where(Resume.batch_id == batch.id)).all()
    eligible = [r for r in resumes if r.anonymization_status == "completed"]
    for resume in eligible:
        resume.ai_extraction_status = "queued"
    db.commit()
    celery_app.send_task("app.tasks.process_resume_extraction_batch", args=[str(batch.id)], task_id=f"batch:{batch.id}:ai-extract:{settings.ai_extraction_version}")
    return {"batch_id": str(batch.id), "queued": len(eligible), "blocked_by_anonymization": len(resumes) - len(eligible), "status": "queued"}


@router.get("/batches/{batch_id}/extraction-status")
def batch_extraction_status(batch_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    batch = require_batch_access(db, batch_id, user)
    resumes = db.scalars(select(Resume).where(Resume.batch_id == batch.id)).all()
    counts = {key: sum(r.ai_extraction_status == key for r in resumes) for key in ("pending", "queued", "processing", "completed", "failed")}
    return {"batch_id": str(batch.id), "total": len(resumes), **counts, "items": [{"resume_id": str(r.id), "status": r.ai_extraction_status, "error": r.ai_extraction_error} for r in resumes]}


@router.post("/{resume_id}/extract", status_code=202)
def queue_resume_extraction(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    if resume.anonymization_status != "completed":
        raise HTTPException(status_code=409, detail="resume anonymization must complete before AI extraction")
    if not settings.resume_extraction_enabled:
        raise HTTPException(status_code=503, detail="resume extraction is disabled")
    if resume.ai_extraction_status != "processing":
        resume.ai_extraction_status = "queued"
        resume.ai_extraction_error = None
        db.commit()
        celery_app.send_task("app.tasks.extract_resume_profile", args=[str(resume.id)], task_id=f"resume:{resume.id}:ai-extract:{settings.ai_extraction_version}")
    return {"resume_id": str(resume.id), "status": resume.ai_extraction_status}


@router.get("/{resume_id}/extraction-status")
def resume_extraction_status(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user)
    return {"resume_id": str(resume.id), "status": resume.ai_extraction_status, "error": resume.ai_extraction_error}


@router.post("/{resume_id}/retry-extraction", status_code=202)
def retry_resume_extraction(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user, write=True)
    if resume.ai_extraction_status != "failed":
        raise HTTPException(status_code=409, detail="only failed extractions can be retried")
    if resume.anonymization_status != "completed":
        raise HTTPException(status_code=409, detail="resume anonymization must complete before AI extraction")
    resume.ai_extraction_status = "queued"
    resume.ai_extraction_error = None
    db.commit()
    celery_app.send_task("app.tasks.extract_resume_profile", args=[str(resume.id)], task_id=f"resume:{resume.id}:ai-extract:{settings.ai_extraction_version}:retry")
    return {"resume_id": str(resume.id), "status": "queued"}


@router.get("/{resume_id}/profile")
def get_resume_profile(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    require_resume_access(db, resume, user)
    profile = db.scalar(select(CandidateProfile).where(CandidateProfile.resume_id == resume.id))
    if profile is None:
        return {"resume_id": str(resume.id), "status": resume.ai_extraction_status, "profile": None, "facts": []}
    facts = db.scalars(select(CandidateFact).where(CandidateFact.profile_id == profile.id).order_by(CandidateFact.kind, CandidateFact.created_at)).all()
    return {"resume_id": str(resume.id), "candidate_profile_id": str(profile.id), "anonymous_candidate_id": profile.anonymized_name, "professional_summary": profile.summary,
            "current_job_title": profile.current_job_title, "career_domain": profile.career_domain,
            "extraction_status": profile.extraction_status, "extraction_version": profile.extraction_version,
            "facts": [{"id": str(f.id), "kind": f.kind, "value": f.value, "evidence": {"text": f.text_snippet, "page_number": f.page_number, "section": f.section, "start_offset": f.char_start, "end_offset": f.char_end, "verification_status": f.verification_status}} for f in facts]}
