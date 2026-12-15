"""Track the text extraction pipeline version for safe resumability.

Revision ID: 0004_extraction_version
Revises: 0003_resume_hash_index
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_extraction_version"
down_revision = "0003_resume_hash_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("extraction_version", sa.String(length=50), nullable=True))


def downgrade() -> None:
    op.drop_column("resumes", "extraction_version")
