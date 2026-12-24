import enum
import uuid
from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class ResumeStatus(str, enum.Enum):
    uploaded = "uploaded"
    queued = "queued"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class ProcessingStatus(str, enum.Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin', 'recruiter', 'hiring_manager')", name="ck_users_role"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    hashed_password: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(30), default="recruiter", server_default="recruiter", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    job_descriptions: Mapped[list["JobDescription"]] = relationship(back_populates="owner", cascade="all, delete-orphan")
    batches: Mapped[list["ResumeBatch"]] = relationship(back_populates="owner", cascade="all, delete-orphan")
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class RefreshToken(TimestampMixin, Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_user_expiry", "user_id", "expires_at"), Index("ix_refresh_tokens_family", "family_id"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("refresh_tokens.id", ondelete="SET NULL"))
    user: Mapped[User] = relationship(back_populates="refresh_tokens", foreign_keys=[user_id])


class IdentityRevealApproval(TimestampMixin, Base):
    __tablename__ = "identity_reveal_approvals"
    __table_args__ = (UniqueConstraint("resume_id", "grantee_user_id", name="uq_identity_approval_resume_grantee"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), nullable=False, index=True)
    approved_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    grantee_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class JobDescription(TimestampMixin, Base):
    __tablename__ = "job_descriptions"
    __table_args__ = (Index("ix_job_descriptions_owner_active", "owner_id", "is_active"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    requirements: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    extraction_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    extraction_model: Mapped[str | None] = mapped_column(String(150))
    requirements_version: Mapped[str | None] = mapped_column(String(50))
    company_name: Mapped[str | None] = mapped_column(String(250))
    department: Mapped[str | None] = mapped_column(String(150))
    location: Mapped[str | None] = mapped_column(String(250))
    employment_type: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(30), default="draft", server_default="draft", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    owner: Mapped[User] = relationship(back_populates="job_descriptions")
    batches: Mapped[list["ResumeBatch"]] = relationship(back_populates="job_description")
    resumes: Mapped[list["Resume"]] = relationship(back_populates="job_description")
    scores: Mapped[list["CandidateScore"]] = relationship(back_populates="job_description", cascade="all, delete-orphan")


class ResumeBatch(TimestampMixin, Base):
    __tablename__ = "resume_batches"
    __table_args__ = (Index("ix_resume_batches_owner_status", "owner_id", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Nullable until recruiter authentication is introduced; no fake user is created for uploads.
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    job_description_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("job_descriptions.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(250), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    total_files: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    queued_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejected_files: Mapped[list[dict]] = mapped_column(JSONB, default=list, nullable=False)
    owner: Mapped[User | None] = relationship(back_populates="batches")
    job_description: Mapped[JobDescription | None] = relationship(back_populates="batches")
    resumes: Mapped[list["Resume"]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class Resume(TimestampMixin, Base):
    __tablename__ = "resumes"
    __table_args__ = (
        UniqueConstraint("batch_id", "file_hash", name="uq_resumes_batch_file_hash"),
        Index("ix_resumes_batch_status", "batch_id", "status"),
        Index("ix_resumes_file_hash", "file_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resume_batches.id", ondelete="CASCADE"), nullable=False)
    job_description_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("job_descriptions.id", ondelete="SET NULL"), index=True)
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(150), nullable=False)
    file_extension: Mapped[str | None] = mapped_column(String(10))
    file_size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    upload_duration_ms: Mapped[int | None] = mapped_column(Integer)
    extracted_text_path: Mapped[str | None] = mapped_column(String(1000))
    anonymized_text_path: Mapped[str | None] = mapped_column(String(1000))
    anonymization_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    anonymization_version: Mapped[str | None] = mapped_column(String(50))
    ai_extraction_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    ai_extraction_error: Mapped[str | None] = mapped_column(Text)
    extraction_method: Mapped[str | None] = mapped_column(String(30))
    extraction_version: Mapped[str | None] = mapped_column(String(50))
    extraction_duration_ms: Mapped[int | None] = mapped_column(Integer)
    ocr_duration_ms: Mapped[int | None] = mapped_column(Integer)
    page_count: Mapped[int | None] = mapped_column(Integer)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    upload_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_duration: Mapped[int | None] = mapped_column(Integer)  # milliseconds
    status: Mapped[ResumeStatus] = mapped_column(Enum(ResumeStatus, name="resume_status"), default=ResumeStatus.queued, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    batch: Mapped[ResumeBatch] = relationship(back_populates="resumes")
    job_description: Mapped[JobDescription | None] = relationship(back_populates="resumes")
    identity_mapping: Mapped["CandidateIdentityMapping | None"] = relationship(back_populates="resume", cascade="all, delete-orphan", uselist=False)
    profile: Mapped["CandidateProfile | None"] = relationship(back_populates="resume", cascade="all, delete-orphan", uselist=False)
    processing_jobs: Mapped[list["ProcessingJob"]] = relationship(back_populates="resume", cascade="all, delete-orphan")


class CandidateIdentityMapping(TimestampMixin, Base):
    __tablename__ = "candidate_identity_mappings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), unique=True, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text, nullable=False)
    encryption_key_id: Mapped[str] = mapped_column(String(150), nullable=False)
    resume: Mapped[Resume] = relationship(back_populates="identity_mapping")


class CandidateProfile(TimestampMixin, Base):
    __tablename__ = "candidate_profiles"
    __table_args__ = (Index("ix_candidate_profiles_experience_status", "experience_calculation_status"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), unique=True, nullable=False)
    anonymized_name: Mapped[str | None] = mapped_column(String(100))
    summary: Mapped[str | None] = mapped_column(Text)
    extracted_data: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    experience_months: Mapped[int | None] = mapped_column(Integer)
    total_experience_days: Mapped[int | None] = mapped_column(Integer)
    total_experience_years: Mapped[int | None] = mapped_column(Integer)
    total_experience_months: Mapped[int | None] = mapped_column(Integer)
    display_experience: Mapped[str | None] = mapped_column(String(100))
    experience_calculation_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    experience_calculated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    experience_as_of_date: Mapped[date | None] = mapped_column(Date)
    experience_calculation_version: Mapped[str | None] = mapped_column(String(50))
    experience_source_hash: Mapped[str | None] = mapped_column(String(64))
    valid_employment_records: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    invalid_employment_records: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    uncertain_employment_records: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    merged_periods: Mapped[list[dict]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)
    career_gaps: Mapped[list[dict]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)
    extraction_version: Mapped[str | None] = mapped_column(String(100))
    extraction_model: Mapped[str | None] = mapped_column(String(150))
    extraction_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    current_job_title: Mapped[str | None] = mapped_column(String(250))
    career_domain: Mapped[str | None] = mapped_column(String(250))
    shortlisted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    shortlisted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    shortlisted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resume: Mapped[Resume] = relationship(back_populates="profile")
    employment_history: Mapped[list["EmploymentHistory"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    education: Mapped[list["Education"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    skills: Mapped[list["Skill"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    scores: Mapped[list["CandidateScore"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    evidence: Mapped[list["EvidenceReference"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    embeddings: Mapped[list["ResumeEmbedding"]] = relationship(back_populates="profile", cascade="all, delete-orphan")
    facts: Mapped[list["CandidateFact"]] = relationship(back_populates="profile", cascade="all, delete-orphan")


class CandidateFact(TimestampMixin, Base):
    """One extracted item with independently verifiable source evidence."""
    __tablename__ = "candidate_facts"
    __table_args__ = (Index("ix_candidate_facts_profile_kind", "profile_id", "kind"), Index("ix_candidate_facts_resume_page", "resume_id", "page_number"), UniqueConstraint("profile_id", "kind", "content_hash", name="uq_candidate_facts_profile_kind_hash"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False)
    resume_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(50), nullable=False)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(String(250))
    text_snippet: Mapped[str | None] = mapped_column(Text)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    extraction_method: Mapped[str] = mapped_column(String(50), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(30), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    profile: Mapped[CandidateProfile] = relationship(back_populates="facts")


class AuditLog(TimestampMixin, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_resume_created", "resume_id", "created_at"), Index("ix_audit_logs_actor_created", "actor_user_id", "created_at"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resume_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("resumes.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)


class EmploymentHistory(TimestampMixin, Base):
    __tablename__ = "employment_history"
    __table_args__ = (
        CheckConstraint("calculation_status IN ('pending', 'included', 'uncertain', 'invalid')", name="ck_employment_history_calculation_status"),
        UniqueConstraint("evidence_fact_id", name="uq_employment_history_evidence_fact"),
        Index("ix_employment_history_evidence_fact", "evidence_fact_id"),
        Index("ix_employment_history_profile_dates", "profile_id", "start_date", "end_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    employer: Mapped[str | None] = mapped_column(String(250))
    title: Mapped[str | None] = mapped_column(String(250))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    is_current: Mapped[bool | None] = mapped_column(Boolean, default=None, nullable=True)
    description: Mapped[str | None] = mapped_column(Text)
    raw_start_date: Mapped[str | None] = mapped_column(String(100))
    raw_end_date: Mapped[str | None] = mapped_column(String(100))
    responsibilities: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)
    technologies_used: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)
    evidence_fact_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("candidate_facts.id", ondelete="SET NULL"))
    duration_days: Mapped[int | None] = mapped_column(Integer)
    display_duration: Mapped[str | None] = mapped_column(String(100))
    calculation_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    calculation_note: Mapped[str | None] = mapped_column(Text)
    profile: Mapped[CandidateProfile] = relationship(back_populates="employment_history")


class Education(TimestampMixin, Base):
    __tablename__ = "education"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    institution: Mapped[str | None] = mapped_column(String(250))
    degree: Mapped[str | None] = mapped_column(String(250))
    field_of_study: Mapped[str | None] = mapped_column(String(250))
    graduation_year: Mapped[int | None] = mapped_column(Integer)
    profile: Mapped[CandidateProfile] = relationship(back_populates="education")


class Skill(TimestampMixin, Base):
    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("profile_id", "name", name="uq_skills_profile_name"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    category: Mapped[str | None] = mapped_column(String(100))
    profile: Mapped[CandidateProfile] = relationship(back_populates="skills")


class CandidateScore(TimestampMixin, Base):
    __tablename__ = "candidate_scores"
    __table_args__ = (UniqueConstraint("profile_id", "job_description_id", "scoring_version", name="uq_scores_profile_job_version"), Index("ix_candidate_scores_job_total", "job_description_id", "total_score"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False)
    job_description_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False)
    technical_skills_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    experience_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    education_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    role_relevance_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    total_score: Mapped[float | None] = mapped_column(Numeric(5, 2), index=True)
    score_details: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(100), nullable=False)
    profile: Mapped[CandidateProfile] = relationship(back_populates="scores")
    job_description: Mapped[JobDescription] = relationship(back_populates="scores")
    evidence: Mapped[list["EvidenceReference"]] = relationship(back_populates="score")


class EvidenceReference(TimestampMixin, Base):
    __tablename__ = "evidence_references"
    __table_args__ = (Index("ix_evidence_profile_page", "profile_id", "page_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False)
    score_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("candidate_scores.id", ondelete="SET NULL"))
    document_name: Mapped[str] = mapped_column(String(500), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(String(150))
    text_snippet: Mapped[str] = mapped_column(Text, nullable=False)
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    profile: Mapped[CandidateProfile] = relationship(back_populates="evidence")
    score: Mapped[CandidateScore | None] = relationship(back_populates="evidence")


class ResumeEmbedding(TimestampMixin, Base):
    __tablename__ = "resume_embeddings"
    __table_args__ = (UniqueConstraint("profile_id", "model_name", "chunk_index", name="uq_embeddings_profile_model_chunk"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String(150), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(), nullable=False)
    profile: Mapped[CandidateProfile] = relationship(back_populates="embeddings")


class ProcessingJob(TimestampMixin, Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (UniqueConstraint("resume_id", "step", name="uq_processing_jobs_resume_step"), Index("ix_processing_jobs_status", "status"))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("resumes.id", ondelete="CASCADE"), nullable=False)
    step: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[ProcessingStatus] = mapped_column(Enum(ProcessingStatus, name="processing_status"), default=ProcessingStatus.pending, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resume: Mapped[Resume] = relationship(back_populates="processing_jobs")


class APIUsageMetric(TimestampMixin, Base):
    __tablename__ = "api_usage_metrics"
    __table_args__ = (Index("ix_api_usage_created_provider", "created_at", "provider"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model_name: Mapped[str] = mapped_column(String(150), nullable=False)
    operation: Mapped[str] = mapped_column(String(100), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    estimated_cost: Mapped[float | None] = mapped_column(Numeric(12, 6))
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(100))
