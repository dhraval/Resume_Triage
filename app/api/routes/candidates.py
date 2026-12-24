import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_active_user, require_resume_access, require_roles
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import get_db
from app.models import CandidateFact, CandidateProfile, EmploymentHistory, Resume, User
from app.schemas.experience import CandidateExperienceRead, CareerGap, EmploymentHistoryList, ExperienceCalculationRequest
from app.services.experience.experience_service import employment_source_hash
from app.services.experience.experience_calculator import default_as_of_date

router = APIRouter(prefix="/candidates", tags=["candidate-experience"])


def _get_profile(db: Session, candidate_id: uuid.UUID, user: User, *, write: bool = False) -> CandidateProfile:
    profile = db.get(CandidateProfile, candidate_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    resume = db.get(Resume, profile.resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    require_resume_access(db, resume, user, write=write)
    return profile


@router.get("/{candidate_id}/experience", response_model=CandidateExperienceRead)
def get_candidate_experience(candidate_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    profile = _get_profile(db, candidate_id, user)
    if profile.extraction_status != "completed":
        raise HTTPException(status_code=409, detail="resume extraction must complete before experience results are available")
    return _experience_payload(profile)


@router.post("/{candidate_id}/calculate-experience", status_code=202)
def request_experience_calculation(
    candidate_id: uuid.UUID,
    payload: ExperienceCalculationRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("recruiter")),
):
    profile = _get_profile(db, candidate_id, user, write=True)
    if profile.extraction_status != "completed":
        raise HTTPException(status_code=409, detail="Phase 4 resume extraction must complete before experience calculation")
    requested_date = payload.as_of_date if payload and payload.as_of_date else None
    effective_date = requested_date or default_as_of_date()
    calculation_date = requested_date.isoformat() if requested_date else None
    facts = list(db.scalars(select(CandidateFact).where(CandidateFact.profile_id == profile.id, CandidateFact.kind == "employment")))
    source_hash = employment_source_hash(facts)
    as_of_key = calculation_date or "today-local"
    task_id = f"profile:{profile.id}:experience:{settings.experience_calculation_version}:{as_of_key}:{source_hash[:16]}"
    if (profile.experience_calculation_status in {"completed", "partial", "insufficient_data"}
            and profile.experience_as_of_date == effective_date
            and profile.experience_calculation_version == settings.experience_calculation_version
            and profile.experience_source_hash == source_hash):
        return {"candidate_profile_id": str(profile.id), "status": profile.experience_calculation_status, "idempotent": True}
    profile.experience_calculation_status = "processing"
    db.commit()
    try:
        celery_app.send_task("app.tasks.calculate_candidate_experience", args=[str(profile.id), calculation_date], task_id=task_id)
    except Exception as exc:
        db.refresh(profile)
        profile.experience_calculation_status = "failed"
        db.commit()
        raise HTTPException(status_code=503, detail="experience calculation could not be queued") from exc
    return {"candidate_profile_id": str(profile.id), "status": "processing", "as_of_date": calculation_date}


@router.get("/{candidate_id}/employment-history", response_model=EmploymentHistoryList)
def get_employment_history(candidate_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    profile = _get_profile(db, candidate_id, user)
    if profile.extraction_status != "completed":
        raise HTTPException(status_code=409, detail="resume extraction must complete before employment history is available")
    rows = db.scalars(select(EmploymentHistory).where(EmploymentHistory.profile_id == profile.id).order_by(EmploymentHistory.start_date.nulls_last(), EmploymentHistory.id)).all()
    fact_ids = [row.evidence_fact_id for row in rows if row.evidence_fact_id]
    evidence_facts = {fact.id: fact for fact in db.scalars(select(CandidateFact).where(CandidateFact.id.in_(fact_ids))).all()} if fact_ids else {}
    items = []
    for row in rows:
        fact = evidence_facts.get(row.evidence_fact_id)
        item = {key: getattr(row, key) for key in (
            "id", "title", "employer", "raw_start_date", "raw_end_date", "start_date", "end_date", "is_current",
            "duration_days", "display_duration", "calculation_status", "calculation_note", "responsibilities",
            "technologies_used", "evidence_fact_id",
        )}
        item["evidence"] = ({"text": fact.text_snippet, "page_number": fact.page_number, "section": fact.section,
                             "start_offset": fact.char_start, "end_offset": fact.char_end,
                             "verification_status": fact.verification_status} if fact else None)
        items.append(item)
    return {"candidate_profile_id": profile.id, "extraction_status": profile.extraction_status,
            "calculation_status": profile.experience_calculation_status, "items": items}


@router.get("/{candidate_id}/career-gaps", response_model=list[CareerGap])
def get_candidate_career_gaps(candidate_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    profile = _get_profile(db, candidate_id, user)
    if profile.extraction_status != "completed":
        raise HTTPException(status_code=409, detail="resume extraction must complete before career gaps are available")
    return profile.career_gaps or []


def _experience_payload(profile: CandidateProfile) -> dict:
    return {
        "candidate_profile_id": profile.id,
        "as_of_date": profile.experience_as_of_date,
        "total_experience_days": profile.total_experience_days,
        "total_experience_years": profile.total_experience_years,
        "total_experience_months": profile.total_experience_months,
        "display_experience": profile.display_experience,
        "valid_employment_records": profile.valid_employment_records,
        "invalid_employment_records": profile.invalid_employment_records,
        "uncertain_employment_records": profile.uncertain_employment_records,
        "merged_periods": profile.merged_periods or [],
        "career_gaps": profile.career_gaps or [],
        "calculation_status": profile.experience_calculation_status,
        "calculation_version": profile.experience_calculation_version,
        "calculated_at": profile.experience_calculated_at,
    }
