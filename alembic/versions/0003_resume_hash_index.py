"""Index resume hashes for cross-batch duplicate reuse.

Revision ID: 0003_resume_hash_index
Revises: 0002_resume_ingestion_fields
"""
from alembic import op

revision = "0003_resume_hash_index"
down_revision = "0002_resume_ingestion_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_resumes_file_hash", "resumes", ["file_hash"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_resumes_file_hash", table_name="resumes", if_exists=True)
