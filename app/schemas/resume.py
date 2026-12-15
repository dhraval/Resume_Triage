import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ResumeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID
    job_description_id: uuid.UUID | None
    original_filename: str
    file_extension: str | None
    mime_type: str
    file_size: int
    upload_duration_ms: int | None
    file_hash: str
    status: str
    anonymization_status: str = "pending"
    anonymization_version: str | None = None
    ai_extraction_status: str = "pending"
    extraction_method: str | None
    extraction_duration_ms: int | None
    ocr_duration_ms: int | None
    page_count: int | None
    retry_count: int
    error_message: str | None
    upload_started_at: datetime | None
    uploaded_at: datetime | None
    processing_started_at: datetime | None
    processing_completed_at: datetime | None
    processing_duration: int | None
    created_at: datetime
    updated_at: datetime


class RejectedFile(BaseModel):
    filename: str
    reason: str


class BatchRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_description_id: uuid.UUID | None
    name: str
    status: str
    total_files: int
    queued_count: int
    processing_count: int
    completed_count: int
    failed_count: int
    progress_percentage: float
    rejected_files: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class UploadData(BaseModel):
    batch_id: uuid.UUID
    total_files: int
    queued_files: int
    status: str
    resume_ids: list[uuid.UUID]
    duplicate_count: int = 0
    rejected_files: list[dict[str, Any]] = Field(default_factory=list)


class UploadResponse(BaseModel):
    code: int = 201
    message: str
    data: UploadData


class ResumeList(BaseModel):
    items: list[ResumeRead]
    total: int
    limit: int
    offset: int
