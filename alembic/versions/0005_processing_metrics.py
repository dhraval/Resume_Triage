"""Persist upload, extraction, and OCR timing metrics.

Revision ID: 0005_processing_metrics
Revises: 0004_extraction_version
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_processing_metrics"
down_revision = "0004_extraction_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("upload_duration_ms", sa.Integer(), nullable=True))
    op.add_column("resumes", sa.Column("extraction_duration_ms", sa.Integer(), nullable=True))
    op.add_column("resumes", sa.Column("ocr_duration_ms", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("resumes", "ocr_duration_ms")
    op.drop_column("resumes", "extraction_duration_ms")
    op.drop_column("resumes", "upload_duration_ms")
