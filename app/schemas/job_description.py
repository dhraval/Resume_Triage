import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SkillRequirement(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    importance: Literal["high", "medium", "low"] = "medium"
    mandatory: bool = False


class JDRequirements(BaseModel):
    job_title: str | None = None
    required_skills: list[SkillRequirement] = Field(default_factory=list)
    preferred_skills: list[SkillRequirement] = Field(default_factory=list)
    minimum_experience_years: float | None = Field(default=None, ge=0, le=80)
    maximum_experience_years: float | None = Field(default=None, ge=0, le=80)
    education_requirements: list[str] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    preferred_qualifications: list[str] = Field(default_factory=list)

    @field_validator("required_skills")
    @classmethod
    def required_are_mandatory(cls, items):
        return [item.model_copy(update={"mandatory": True}) for item in items]

    @field_validator("preferred_skills")
    @classmethod
    def preferred_are_optional(cls, items):
        return [item.model_copy(update={"mandatory": False}) for item in items]

    @model_validator(mode="after")
    def experience_order(self):
        if self.minimum_experience_years is not None and self.maximum_experience_years is not None and self.minimum_experience_years > self.maximum_experience_years:
            raise ValueError("minimum experience must not exceed maximum experience")
        return self


class JDCreate(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    description: str = Field(min_length=1, max_length=100000)
    company_name: str | None = Field(default=None, max_length=250)
    department: str | None = Field(default=None, max_length=150)
    location: str | None = Field(default=None, max_length=250)
    employment_type: str | None = Field(default=None, max_length=80)
    status: Literal["draft", "active", "closed"] = "draft"


class JDUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=250)
    description: str | None = Field(default=None, min_length=1, max_length=100000)
    company_name: str | None = Field(default=None, max_length=250)
    department: str | None = Field(default=None, max_length=150)
    location: str | None = Field(default=None, max_length=250)
    employment_type: str | None = Field(default=None, max_length=80)
    status: Literal["draft", "active", "closed"] | None = None


class JDRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    description: str
    company_name: str | None
    department: str | None
    location: str | None
    employment_type: str | None
    status: str
    requirements: dict
    extraction_status: str
    extraction_model: str | None
    requirements_version: str | None
    created_at: datetime
    updated_at: datetime


class JDList(BaseModel):
    items: list[JDRead]
    total: int
    limit: int
    offset: int
