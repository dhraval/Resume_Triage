import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExperienceCalculationRequest(BaseModel):
    as_of_date: date | None = None


class ExperiencePeriod(BaseModel):
    start_date: date
    end_date: date


class CareerGap(BaseModel):
    start_date: date
    end_date: date
    duration_days: int
    duration_months: int
    display_duration: str
    calculation_status: str


class CandidateExperienceRead(BaseModel):
    candidate_profile_id: uuid.UUID
    as_of_date: date | None
    total_experience_days: int | None
    total_experience_years: int | None
    total_experience_months: int | None
    display_experience: str | None
    valid_employment_records: int
    invalid_employment_records: int
    uncertain_employment_records: int
    merged_periods: list[ExperiencePeriod]
    career_gaps: list[CareerGap]
    calculation_status: str
    calculation_version: str | None
    calculated_at: datetime | None


class EmploymentHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str | None
    employer: str | None
    raw_start_date: str | None
    raw_end_date: str | None
    start_date: date | None
    end_date: date | None
    is_current: bool | None
    duration_days: int | None
    display_duration: str | None
    calculation_status: Literal["pending", "included", "uncertain", "invalid"]
    calculation_note: str | None
    responsibilities: list[str]
    technologies_used: list[str]
    evidence_fact_id: uuid.UUID | None
    evidence: dict | None = None


class EmploymentHistoryList(BaseModel):
    candidate_profile_id: uuid.UUID
    extraction_status: str
    calculation_status: str
    items: list[EmploymentHistoryRead]
