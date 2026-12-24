"""Persist deterministic employment experience calculations.

Revision ID: 0009_deterministic_experience
Revises: 0008_phase4_extraction
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009_deterministic_experience"
down_revision = "0008_phase4_extraction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("employment_history", "is_current", existing_type=sa.Boolean(), nullable=True)
    profile_columns = [
        sa.Column("total_experience_days", sa.Integer(), nullable=True),
        sa.Column("total_experience_years", sa.Integer(), nullable=True),
        sa.Column("total_experience_months", sa.Integer(), nullable=True),
        sa.Column("display_experience", sa.String(length=100), nullable=True),
        sa.Column("experience_calculation_status", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("experience_calculated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("experience_as_of_date", sa.Date(), nullable=True),
        sa.Column("experience_calculation_version", sa.String(length=50), nullable=True),
        sa.Column("experience_source_hash", sa.String(length=64), nullable=True),
        sa.Column("valid_employment_records", sa.Integer(), server_default="0", nullable=False),
        sa.Column("invalid_employment_records", sa.Integer(), server_default="0", nullable=False),
        sa.Column("uncertain_employment_records", sa.Integer(), server_default="0", nullable=False),
        sa.Column("merged_periods", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("career_gaps", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    ]
    for column in profile_columns:
        op.add_column("candidate_profiles", column)
    op.create_check_constraint(
        "ck_candidate_profiles_experience_calculation_status",
        "candidate_profiles",
        "experience_calculation_status IN ('pending', 'processing', 'completed', 'partial', 'insufficient_data', 'failed')",
    )
    op.create_index("ix_candidate_profiles_experience_status", "candidate_profiles", ["experience_calculation_status"])

    history_columns = [
        sa.Column("raw_start_date", sa.String(length=100), nullable=True),
        sa.Column("raw_end_date", sa.String(length=100), nullable=True),
        sa.Column("responsibilities", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("technologies_used", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("evidence_fact_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("duration_days", sa.Integer(), nullable=True),
        sa.Column("display_duration", sa.String(length=100), nullable=True),
        sa.Column("calculation_status", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("calculation_note", sa.Text(), nullable=True),
    ]
    for column in history_columns:
        op.add_column("employment_history", column)
    op.create_foreign_key("fk_employment_history_evidence_fact", "employment_history", "candidate_facts", ["evidence_fact_id"], ["id"], ondelete="SET NULL")
    op.create_unique_constraint("uq_employment_history_evidence_fact", "employment_history", ["evidence_fact_id"])
    op.create_check_constraint("ck_employment_history_calculation_status", "employment_history", "calculation_status IN ('pending', 'included', 'uncertain', 'invalid')")
    op.create_index("ix_employment_history_evidence_fact", "employment_history", ["evidence_fact_id"])
    op.create_index("ix_employment_history_profile_dates", "employment_history", ["profile_id", "start_date", "end_date"])


def downgrade() -> None:
    op.drop_index("ix_employment_history_profile_dates", table_name="employment_history")
    op.drop_index("ix_employment_history_evidence_fact", table_name="employment_history")
    op.drop_constraint("ck_employment_history_calculation_status", "employment_history", type_="check")
    op.drop_constraint("uq_employment_history_evidence_fact", "employment_history", type_="unique")
    op.drop_constraint("fk_employment_history_evidence_fact", "employment_history", type_="foreignkey")
    for column in ("calculation_note", "calculation_status", "display_duration", "duration_days", "evidence_fact_id", "technologies_used", "responsibilities", "raw_end_date", "raw_start_date"):
        op.drop_column("employment_history", column)
    op.drop_index("ix_candidate_profiles_experience_status", table_name="candidate_profiles")
    op.drop_constraint("ck_candidate_profiles_experience_calculation_status", "candidate_profiles", type_="check")
    for column in ("career_gaps", "merged_periods", "uncertain_employment_records", "invalid_employment_records", "valid_employment_records", "experience_source_hash", "experience_calculation_version", "experience_as_of_date", "experience_calculated_at", "experience_calculation_status", "display_experience", "total_experience_months", "total_experience_years", "total_experience_days"):
        op.drop_column("candidate_profiles", column)
    op.execute("UPDATE employment_history SET is_current = false WHERE is_current IS NULL")
    op.alter_column("employment_history", "is_current", existing_type=sa.Boolean(), nullable=False)
