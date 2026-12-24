import logging
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import OperationalError as DatabaseOperationalError

from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import SessionLocal
from app.models import CandidateFact, CandidateProfile
from app.services.experience.experience_calculator import default_as_of_date
from app.services.experience.experience_service import calculate_profile_experience, employment_source_hash

logger = logging.getLogger(__name__)
EXPERIENCE_MAX_RETRIES = 3


@celery_app.task(bind=True, name="app.tasks.calculate_candidate_experience", max_retries=EXPERIENCE_MAX_RETRIES, autoretry_for=(DatabaseOperationalError,), retry_backoff=True, retry_jitter=True)
def calculate_candidate_experience(self, candidate_profile_id: str, as_of_date: str | None = None) -> dict:
    try:
        profile_id = uuid.UUID(candidate_profile_id)
        calculation_date = date.fromisoformat(as_of_date) if as_of_date else default_as_of_date()
    except (ValueError, TypeError):
        return {"candidate_profile_id": candidate_profile_id, "status": "invalid_request"}

    with SessionLocal() as db:
        profile = db.scalar(select(CandidateProfile).where(CandidateProfile.id == profile_id).with_for_update())
        if profile is None:
            return {"candidate_profile_id": candidate_profile_id, "status": "missing"}
        facts = list(db.scalars(select(CandidateFact).where(CandidateFact.profile_id == profile.id, CandidateFact.kind == "employment").order_by(CandidateFact.created_at, CandidateFact.id)))
        source_hash = employment_source_hash(facts)
        if (profile.experience_calculation_status in {"completed", "partial", "insufficient_data"}
                and profile.experience_as_of_date == calculation_date
                and profile.experience_calculation_version == settings.experience_calculation_version
                and profile.experience_source_hash == source_hash):
            return {"candidate_profile_id": candidate_profile_id, "status": profile.experience_calculation_status, "idempotent": True}
        profile.experience_calculation_status = "processing"
        try:
            profile = calculate_profile_experience(db, profile, as_of_date=calculation_date)
            db.commit()
            return {
                "candidate_profile_id": candidate_profile_id,
                "status": profile.experience_calculation_status,
                "total_experience_days": profile.total_experience_days,
                "display_experience": profile.display_experience,
                "valid_employment_records": profile.valid_employment_records,
                "invalid_employment_records": profile.invalid_employment_records,
                "uncertain_employment_records": profile.uncertain_employment_records,
            }
        except DatabaseOperationalError:
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            profile = db.get(CandidateProfile, profile_id)
            if profile:
                profile.experience_calculation_status = "failed"
                db.commit()
            logger.exception("candidate_experience_calculation_failed profile_id=%s error_type=%s", candidate_profile_id, type(exc).__name__)
            raise
