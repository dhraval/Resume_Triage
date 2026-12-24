from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class EvidenceClaim(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    chunk_id: str | None = None


class EmploymentFactValue(BaseModel):
    """Structured employment fact; date strings remain exactly as written in the resume."""
    job_title: str | None
    company_name: str | None
    start_date: str | None
    end_date: str | None
    is_current: bool | None
    responsibilities: list[str]
    technologies_used: list[str]


class ResumeFactClaim(BaseModel):
    kind: Literal["skill", "employment", "education", "certification", "project", "award", "publication", "achievement", "activity", "summary", "current_job_title", "career_domain"]
    value: dict[str, Any]
    evidence: EvidenceClaim

    @model_validator(mode="after")
    def validate_employment_shape(self):
        if self.kind == "employment":
            value = EmploymentFactValue.model_validate(self.value)
            self.value = value.model_dump()
        return self


class ResumeChunkExtraction(BaseModel):
    professional_summary: str | None = None
    current_job_title: str | None = None
    career_domain: str | None = None
    facts: list[ResumeFactClaim] = Field(default_factory=list)


class CandidateProfileRead(BaseModel):
    resume_id: str
    anonymous_candidate_id: str
    professional_summary: str | None
    current_job_title: str | None
    career_domain: str | None
    extraction_status: str
    extraction_version: str | None
    facts: list[dict]
