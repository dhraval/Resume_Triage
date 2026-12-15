"""Add anonymization artifacts, candidate facts, audit logs and AI stage metadata.

Revision ID: 0007_privacy_and_ai_extraction
Revises: 0006_auth_rbac_tokens
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_privacy_and_ai_extraction"
down_revision = "0006_auth_rbac_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("anonymized_text_path", sa.String(length=1000), nullable=True))
    op.add_column("resumes", sa.Column("anonymization_status", sa.String(length=30), server_default="pending", nullable=False))
    op.add_column("resumes", sa.Column("anonymization_version", sa.String(length=50), nullable=True))
    op.add_column("resumes", sa.Column("ai_extraction_status", sa.String(length=30), server_default="pending", nullable=False))
    op.add_column("resumes", sa.Column("ai_extraction_error", sa.Text(), nullable=True))

    op.add_column("job_descriptions", sa.Column("extraction_status", sa.String(length=30), server_default="pending", nullable=False))
    op.add_column("job_descriptions", sa.Column("extraction_model", sa.String(length=150), nullable=True))
    op.add_column("job_descriptions", sa.Column("requirements_version", sa.String(length=50), nullable=True))

    op.add_column("candidate_profiles", sa.Column("extraction_model", sa.String(length=150), nullable=True))
    op.add_column("candidate_profiles", sa.Column("shortlisted", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("candidate_profiles", sa.Column("shortlisted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("candidate_profiles", sa.Column("shortlisted_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))

    op.create_table(
        "candidate_facts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("candidate_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("resumes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("section", sa.String(length=250), nullable=True),
        sa.Column("text_snippet", sa.Text(), nullable=True),
        sa.Column("char_start", sa.Integer(), nullable=True),
        sa.Column("char_end", sa.Integer(), nullable=True),
        sa.Column("extraction_method", sa.String(length=50), nullable=False),
        sa.Column("verification_status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_candidate_facts_profile_kind", "candidate_facts", ["profile_id", "kind"])
    op.create_index("ix_candidate_facts_resume_page", "candidate_facts", ["resume_id", "page_number"])

    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_audit_logs_resume_created", "audit_logs", ["resume_id", "created_at"])
    op.create_index("ix_audit_logs_actor_created", "audit_logs", ["actor_user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_actor_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_resume_created", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_index("ix_candidate_facts_resume_page", table_name="candidate_facts")
    op.drop_index("ix_candidate_facts_profile_kind", table_name="candidate_facts")
    op.drop_table("candidate_facts")
    op.drop_column("candidate_profiles", "shortlisted_by_user_id")
    op.drop_column("candidate_profiles", "shortlisted_at")
    op.drop_column("candidate_profiles", "shortlisted")
    op.drop_column("candidate_profiles", "extraction_model")
    op.drop_column("job_descriptions", "requirements_version")
    op.drop_column("job_descriptions", "extraction_model")
    op.drop_column("job_descriptions", "extraction_status")
    op.drop_column("resumes", "ai_extraction_error")
    op.drop_column("resumes", "ai_extraction_status")
    op.drop_column("resumes", "anonymization_version")
    op.drop_column("resumes", "anonymization_status")
    op.drop_column("resumes", "anonymized_text_path")
