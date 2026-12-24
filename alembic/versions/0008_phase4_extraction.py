"""Add JD workflow fields and candidate extraction status/evidence identity.

Revision ID: 0008_phase4_extraction
Revises: 0007_privacy_and_ai_extraction
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_phase4_extraction"
down_revision = "0007_privacy_and_ai_extraction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_descriptions", sa.Column("company_name", sa.String(length=250), nullable=True))
    op.add_column("job_descriptions", sa.Column("department", sa.String(length=150), nullable=True))
    op.add_column("job_descriptions", sa.Column("location", sa.String(length=250), nullable=True))
    op.add_column("job_descriptions", sa.Column("employment_type", sa.String(length=80), nullable=True))
    op.add_column("job_descriptions", sa.Column("status", sa.String(length=30), nullable=True))
    op.execute("UPDATE job_descriptions SET status = CASE WHEN is_active THEN 'active' ELSE 'closed' END")
    op.alter_column("job_descriptions", "status", existing_type=sa.String(length=30), server_default="draft", nullable=False)
    op.create_check_constraint("ck_job_descriptions_status", "job_descriptions", "status IN ('draft', 'active', 'closed')")
    op.create_check_constraint("ck_job_descriptions_extraction_status", "job_descriptions", "extraction_status IN ('pending', 'processing', 'completed', 'failed')")

    op.add_column("candidate_profiles", sa.Column("extraction_status", sa.String(length=30), server_default="pending", nullable=False))
    op.add_column("candidate_profiles", sa.Column("current_job_title", sa.String(length=250), nullable=True))
    op.add_column("candidate_profiles", sa.Column("career_domain", sa.String(length=250), nullable=True))
    op.create_check_constraint("ck_candidate_profiles_extraction_status", "candidate_profiles", "extraction_status IN ('pending', 'processing', 'completed', 'failed')")

    op.add_column("candidate_facts", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.execute("UPDATE candidate_facts SET content_hash = md5(id::text) || md5('candidate-fact:' || id::text) WHERE content_hash IS NULL")
    op.alter_column("candidate_facts", "content_hash", existing_type=sa.String(length=64), nullable=False)
    op.create_unique_constraint("uq_candidate_facts_profile_kind_hash", "candidate_facts", ["profile_id", "kind", "content_hash"])
    op.create_check_constraint("ck_candidate_facts_verification_status", "candidate_facts", "verification_status IN ('verified', 'unverified', 'rejected')")


def downgrade() -> None:
    op.drop_constraint("ck_candidate_facts_verification_status", "candidate_facts", type_="check")
    op.drop_constraint("uq_candidate_facts_profile_kind_hash", "candidate_facts", type_="unique")
    op.drop_column("candidate_facts", "content_hash")
    op.drop_constraint("ck_candidate_profiles_extraction_status", "candidate_profiles", type_="check")
    op.drop_column("candidate_profiles", "career_domain")
    op.drop_column("candidate_profiles", "current_job_title")
    op.drop_column("candidate_profiles", "extraction_status")
    op.drop_constraint("ck_job_descriptions_extraction_status", "job_descriptions", type_="check")
    op.drop_constraint("ck_job_descriptions_status", "job_descriptions", type_="check")
    op.drop_column("job_descriptions", "status")
    op.drop_column("job_descriptions", "employment_type")
    op.drop_column("job_descriptions", "location")
    op.drop_column("job_descriptions", "department")
    op.drop_column("job_descriptions", "company_name")
