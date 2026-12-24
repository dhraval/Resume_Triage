"""Allow queued state for candidate profile extraction.

Revision ID: 0010_profile_queued
Revises: 0009_deterministic_experience
"""
from alembic import op

revision = "0010_profile_queued"
down_revision = "0009_deterministic_experience"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_candidate_profiles_extraction_status",
        "candidate_profiles",
        type_="check",
    )
    op.create_check_constraint(
        "ck_candidate_profiles_extraction_status",
        "candidate_profiles",
        "extraction_status IN ('pending', 'queued', 'processing', 'completed', 'failed')",
    )


def downgrade() -> None:
    # Do not silently downgrade rows that may currently be queued.
    op.drop_constraint(
        "ck_candidate_profiles_extraction_status",
        "candidate_profiles",
        type_="check",
    )
    op.create_check_constraint(
        "ck_candidate_profiles_extraction_status",
        "candidate_profiles",
        "extraction_status IN ('pending', 'processing', 'completed', 'failed')",
    )
