"""Add persisted ingestion state and extraction metadata.

Revision ID: 0002_resume_ingestion_fields
Revises: 0001_initial_schema
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_resume_ingestion_fields"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("resume_batches_owner_id_fkey", "resume_batches", type_="foreignkey")
    op.alter_column("resume_batches", "owner_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    op.create_foreign_key(
        "fk_resume_batches_owner_id_users",
        "resume_batches",
        "users",
        ["owner_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("resume_batches", sa.Column("total_files", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resume_batches", sa.Column("queued_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resume_batches", sa.Column("processing_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resume_batches", sa.Column("completed_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resume_batches", sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column(
        "resume_batches",
        sa.Column("rejected_files", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    )
    for column in ("total_files", "queued_count", "processing_count", "completed_count", "failed_count", "rejected_files"):
        op.alter_column("resume_batches", column, server_default=None)

    op.add_column("resumes", sa.Column("job_description_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_resumes_job_description_id_job_descriptions",
        "resumes",
        "job_descriptions",
        ["job_description_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_resumes_job_description_id", "resumes", ["job_description_id"])
    op.execute(
        "UPDATE resumes SET job_description_id = resume_batches.job_description_id "
        "FROM resume_batches WHERE resumes.batch_id = resume_batches.id"
    )

    op.add_column("resumes", sa.Column("file_extension", sa.String(length=10), nullable=True))
    op.add_column("resumes", sa.Column("file_size", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resumes", sa.Column("extracted_text_path", sa.String(length=1000), nullable=True))
    op.add_column("resumes", sa.Column("extraction_method", sa.String(length=30), nullable=True))
    op.add_column("resumes", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column("resumes", sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("resumes", sa.Column("upload_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("resumes", sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("resumes", sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("resumes", sa.Column("processing_completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("resumes", sa.Column("processing_duration", sa.Integer(), nullable=True))
    op.execute("UPDATE resumes SET uploaded_at = created_at WHERE uploaded_at IS NULL")
    op.alter_column("resumes", "file_size", server_default=None)
    op.alter_column("resumes", "retry_count", server_default=None)


def downgrade() -> None:
    op.drop_column("resumes", "processing_duration")
    op.drop_column("resumes", "processing_completed_at")
    op.drop_column("resumes", "processing_started_at")
    op.drop_column("resumes", "uploaded_at")
    op.drop_column("resumes", "upload_started_at")
    op.drop_column("resumes", "retry_count")
    op.drop_column("resumes", "page_count")
    op.drop_column("resumes", "extraction_method")
    op.drop_column("resumes", "extracted_text_path")
    op.drop_column("resumes", "file_size")
    op.drop_column("resumes", "file_extension")
    op.drop_index("ix_resumes_job_description_id", table_name="resumes")
    op.drop_constraint("fk_resumes_job_description_id_job_descriptions", "resumes", type_="foreignkey")
    op.drop_column("resumes", "job_description_id")

    op.drop_column("resume_batches", "rejected_files")
    op.drop_column("resume_batches", "failed_count")
    op.drop_column("resume_batches", "completed_count")
    op.drop_column("resume_batches", "processing_count")
    op.drop_column("resume_batches", "queued_count")
    op.drop_column("resume_batches", "total_files")
    op.drop_constraint("fk_resume_batches_owner_id_users", "resume_batches", type_="foreignkey")
    op.alter_column("resume_batches", "owner_id", existing_type=postgresql.UUID(as_uuid=True), nullable=False)
    op.create_foreign_key("resume_batches_owner_id_fkey", "resume_batches", "users", ["owner_id"], ["id"], ondelete="CASCADE")
