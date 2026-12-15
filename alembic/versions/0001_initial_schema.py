"""Create the initial application schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-10

The model metadata is the source of truth for this first release. Subsequent
schema changes should use explicit Alembic operations and must not rewrite this
revision.
"""
from alembic import op
from sqlalchemy import ForeignKeyConstraint, MetaData

from app.models import Base

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def _phase_one_metadata() -> MetaData:
    """Freeze the Phase 1 schema shape while reusing the original table definitions."""
    metadata = MetaData()
    for source_table in Base.metadata.sorted_tables:
        source_table.to_metadata(metadata)

    def remove_column(table_name: str, column_name: str) -> None:
        table = metadata.tables[table_name]
        for index in list(table.indexes):
            if column_name in index.columns:
                table.indexes.remove(index)
        for constraint in list(table.constraints):
            if column_name in constraint.columns:
                table.constraints.remove(constraint)
        table._columns.remove(table.c[column_name])

    for column in ("total_files", "queued_count", "processing_count", "completed_count", "failed_count", "rejected_files"):
        remove_column("resume_batches", column)
    for column in (
        "job_description_id", "file_extension", "file_size", "upload_duration_ms", "extracted_text_path", "extraction_method",
        "extraction_duration_ms", "ocr_duration_ms", "page_count", "extraction_version", "retry_count", "upload_started_at", "uploaded_at", "processing_started_at",
        "processing_completed_at", "processing_duration",
    ):
        remove_column("resumes", column)
    for index in list(metadata.tables["resumes"].indexes):
        if index.name == "ix_resumes_file_hash":
            metadata.tables["resumes"].indexes.remove(index)

    batches = metadata.tables["resume_batches"]
    batches.c.owner_id.nullable = False
    for constraint in list(batches.constraints):
        if "owner_id" in constraint.columns and constraint is not batches.primary_key:
            batches.constraints.remove(constraint)
    batches.append_constraint(
        ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name="resume_batches_owner_id_fkey", ondelete="CASCADE"
        )
    )
    return metadata


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    _phase_one_metadata().create_all(bind=op.get_bind())


def downgrade() -> None:
    _phase_one_metadata().drop_all(bind=op.get_bind())
