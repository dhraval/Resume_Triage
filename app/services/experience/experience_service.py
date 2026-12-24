import hashlib
import logging
from datetime import date, datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import CandidateFact, CandidateProfile, EmploymentHistory
from app.services.experience.experience_calculator import calculate_experience_summary, format_interval_duration
from app.services.experience.interval_calculator import DateInterval
from app.services.experience.experience_validator import normalize_employment_period

logger = logging.getLogger(__name__)
EXPERIENCE_CALCULATION_VERSION = settings.experience_calculation_version


def employment_source_hash(facts: list[CandidateFact]) -> str:
    digest = hashlib.sha256()
    for fact in sorted(facts, key=lambda item: str(item.id)):
        digest.update(str(fact.id).encode())
        digest.update((fact.content_hash or "").encode())
        digest.update(fact.verification_status.encode())
    return digest.hexdigest()


def calculate_profile_experience(db: Session, profile: CandidateProfile, *, as_of_date: date) -> CandidateProfile:
    facts = list(db.scalars(
        select(CandidateFact).where(CandidateFact.profile_id == profile.id, CandidateFact.kind == "employment").order_by(CandidateFact.created_at, CandidateFact.id)
    ))
    source_hash = employment_source_hash(facts)
    if (profile.experience_calculation_status in {"completed", "partial", "insufficient_data"}
            and profile.experience_as_of_date == as_of_date
            and profile.experience_calculation_version == EXPERIENCE_CALCULATION_VERSION
            and profile.experience_source_hash == source_hash):
        return profile

    db.execute(delete(EmploymentHistory).where(EmploymentHistory.profile_id == profile.id))
    intervals: list[DateInterval] = []
    valid_count = invalid_count = uncertain_count = 0

    for fact in facts:
        value = fact.value if isinstance(fact.value, dict) else {}
        raw_start = _raw_string(value.get("start_date"))
        raw_end = _raw_string(value.get("end_date"))
        record_status = "uncertain"
        note: str | None = None
        period = None

        if fact.verification_status == "rejected":
            record_status = "uncertain"
            note = "employment_fact_evidence_rejected"
        elif not _has_employment_contract(value):
            record_status = "uncertain"
            note = "employment_fact_missing_structured_fields"
        elif not _date_evidence_supported(value, fact.text_snippet):
            record_status = "uncertain"
            note = "employment_dates_not_supported_by_evidence_quote"
        else:
            period = normalize_employment_period(raw_start, raw_end, as_of_date, value.get("is_current"))
            record_status = period.status
            note = period.note
            if record_status == "included" and fact.verification_status != "verified":
                note = "date_evidence_verified_other_employment_fields_unverified"

        if record_status == "included" and period is not None:
            valid_count += 1
            intervals.append(DateInterval(period.start_date, period.end_exclusive))
        elif record_status == "invalid":
            invalid_count += 1
        else:
            uncertain_count += 1

        responsibilities = _string_list(value.get("responsibilities"))
        technologies = _string_list(value.get("technologies_used"))
        duration_days = period.duration_days if period and period.status == "included" else None
        db.add(EmploymentHistory(
            profile_id=profile.id,
            employer=_bounded(value.get("company_name"), 250),
            title=_bounded(value.get("job_title"), 250),
            start_date=period.start_date if period and period.status == "included" else None,
            end_date=period.end_date if period and period.status == "included" else None,
            is_current=period.is_current if period else value.get("is_current"),
            description="\n".join(responsibilities) or None,
            raw_start_date=raw_start,
            raw_end_date=raw_end,
            responsibilities=responsibilities,
            technologies_used=technologies,
            evidence_fact_id=fact.id,
            duration_days=duration_days,
            display_duration=format_interval_duration(period.start_date, period.end_exclusive) if duration_days is not None else None,
            calculation_status=record_status,
            calculation_note=note,
        ))

    summary = calculate_experience_summary(intervals)
    has_valid_periods = bool(intervals)
    if not facts or not has_valid_periods:
        calculation_status = "insufficient_data"
    elif invalid_count or uncertain_count:
        calculation_status = "partial"
    else:
        calculation_status = "completed"

    profile.total_experience_days = summary.total_days if has_valid_periods else None
    profile.total_experience_years = summary.total_years if has_valid_periods else None
    profile.total_experience_months = summary.remaining_months if has_valid_periods else None
    profile.experience_months = summary.total_calendar_months if has_valid_periods else None
    profile.display_experience = summary.display if has_valid_periods else None
    profile.valid_employment_records = valid_count
    profile.invalid_employment_records = invalid_count
    profile.uncertain_employment_records = uncertain_count
    profile.merged_periods = summary.merged_periods
    profile.career_gaps = summary.career_gaps
    profile.experience_calculation_status = calculation_status
    profile.experience_as_of_date = as_of_date
    profile.experience_calculated_at = datetime.now(timezone.utc)
    profile.experience_calculation_version = EXPERIENCE_CALCULATION_VERSION
    profile.experience_source_hash = source_hash
    db.flush()
    logger.info("candidate_experience_calculated profile_id=%s status=%s valid=%d invalid=%d uncertain=%d days=%s", profile.id, calculation_status, valid_count, invalid_count, uncertain_count, profile.total_experience_days)
    return profile


def _has_employment_contract(value: dict) -> bool:
    return {"job_title", "company_name", "start_date", "end_date", "is_current", "responsibilities", "technologies_used"}.issubset(value)


def _date_evidence_supported(value: dict, quote: str | None) -> bool:
    if not isinstance(quote, str) or not quote.strip():
        return False
    start = value.get("start_date")
    end = value.get("end_date")
    if not isinstance(start, str) or not start.strip() or start.casefold() not in quote.casefold():
        return False
    if isinstance(end, str) and end.strip():
        return end.casefold() in quote.casefold()
    if value.get("is_current") is True:
        import re
        return bool(re.search(r"\b(present|current|currently|ongoing|now)\b", quote, re.IGNORECASE))
    return True


def _raw_string(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _string_list(value) -> list[str]:
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _bounded(value, max_length: int) -> str | None:
    return value.strip()[:max_length] if isinstance(value, str) and value.strip() else None
