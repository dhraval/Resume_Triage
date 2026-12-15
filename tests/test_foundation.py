import runpy

from app.main import app
from app.models import Base


def test_health_route_is_registered() -> None:
    paths = set(app.openapi()["paths"])
    assert "/health" in paths
    assert "/ready" in paths


def test_expected_database_tables_are_declared() -> None:
    expected = {
        "users",
        "job_descriptions",
        "resume_batches",
        "resumes",
        "candidate_identity_mappings",
        "candidate_profiles",
        "employment_history",
        "education",
        "skills",
        "candidate_scores",
        "evidence_references",
        "resume_embeddings",
        "processing_jobs",
        "api_usage_metrics",
    }
    assert expected <= set(Base.metadata.tables)


def test_resume_hash_and_processing_step_are_idempotent() -> None:
    resume_constraints = {constraint.name for constraint in Base.metadata.tables["resumes"].constraints}
    processing_constraints = {constraint.name for constraint in Base.metadata.tables["processing_jobs"].constraints}
    assert "uq_resumes_batch_file_hash" in resume_constraints
    assert "uq_processing_jobs_resume_step" in processing_constraints


def test_initial_migration_keeps_phase_one_schema_frozen() -> None:
    migration = runpy.run_path("alembic/versions/0001_initial_schema.py")
    metadata = migration["_phase_one_metadata"]()
    assert "extraction_version" not in metadata.tables["resumes"].columns
    assert "total_files" not in metadata.tables["resume_batches"].columns
    assert metadata.tables["resume_batches"].c.owner_id.nullable is False


def test_logging_configuration_emits_info_events_and_sanitizes_db_errors(caplog) -> None:
    import logging
    from sqlalchemy.exc import ProgrammingError
    from app.core.telemetry import configure_logging, log_event, sanitize_db_error

    configure_logging()
    test_logger = logging.getLogger("app.test_flow")
    assert test_logger.getEffectiveLevel() == logging.INFO
    with caplog.at_level(logging.INFO, logger="app.test_flow"):
        log_event(test_logger, logging.INFO, "resume_upload_started", batch_id="b-1")
    assert any("resume_upload_started" in rec.message for rec in caplog.records)

    class _Orig(Exception):
        sqlstate = "42703"

    err = ProgrammingError("INSERT INTO resumes ...", {}, _Orig('column "anonymized_text_path" does not exist'))
    details = sanitize_db_error(err)
    assert details["error_type"] == "ProgrammingError"
    assert details["sqlstate"] == "42703"
    assert "alembic upgrade head" in details["hint"]
