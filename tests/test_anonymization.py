from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies.auth import get_current_user
from app.api.routes import resumes as resume_routes
from app.core.database import get_db
from app.main import app
from app.models import (
    AuditLog,
    CandidateIdentityMapping,
    CandidateProfile,
    IdentityRevealApproval,
    ProcessingJob,
    ProcessingStatus,
    Resume,
    ResumeBatch,
    ResumeStatus,
    User,
)
from app.services.anonymization import (
    ANONYMIZATION_STEP,
    ANONYMIZATION_VERSION,
    IdentityEncryptionError,
    IdentityMappingService,
    PrivacyBoundaryError,
    RedactionConfig,
    anonymization_service,
    assert_resume_anonymized_for_ai,
    map_anon_to_orig_offset,
    map_orig_to_anon_offset,
    verify_anonymized_text,
)
from app.services.anonymization.pii_detector import PIIDetector
from app.services.anonymization.redaction_rules import DEMOGRAPHIC_LABELED_REGEX
from app.tasks import resume_tasks


@pytest.fixture
def tmp_path():
    path = Path(__file__).parent / "_runtime" / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def test_prompt_example_and_skill_preservation():
    raw_text = (
        "John Smith\n"
        "Email: john@example.com\n"
        "Phone: 9876543210\n"
        "Graduated from ABC University in 2020.\n"
        "Skills: Python, FastAPI, PostgreSQL, Docker, Go, Rust\n"
        "Experience:\n"
        "Senior Backend Engineer, Acme Corp (2021 - Present)\n"
    )
    extracted = {
        "document_type": "pdf",
        "page_count": 1,
        "pages": [{"page_number": 1, "text": raw_text, "char_start": 0, "char_end": len(raw_text)}],
        "full_text": raw_text,
    }
    config = RedactionConfig(
        mask_institutions=True,
        mask_graduation_years=True,
        candidate_alias="CANDIDATE_001",
    )

    result = anonymization_service.anonymize_document(extracted, config=config)
    anon_text = result.artifact["full_text"]

    assert "CANDIDATE_001" in anon_text
    assert "[EMAIL_REDACTED]" in anon_text
    assert "[PHONE_REDACTED]" in anon_text
    assert "[INSTITUTION_REDACTED]" in anon_text
    assert "[YEAR_REDACTED]" in anon_text

    assert "John Smith" not in anon_text
    assert "john@example.com" not in anon_text
    assert "9876543210" not in anon_text
    assert "ABC University" not in anon_text

    # Technical skills and employment dates must remain intact
    for expected_term in ("Python", "FastAPI", "PostgreSQL", "Docker", "Go", "Rust", "2021 - Present"):
        assert expected_term in anon_text

    assert result.identity_payload["full_name"] == "John Smith"
    assert "john@example.com" in result.identity_payload["emails"]
    assert "9876543210" in result.identity_payload["phones"]
    assert result.artifact["statistics"]["residual_pii_check_passed"] is True


def test_realistic_multipage_pdf_pii_and_offset_preservation():
    page1 = (
        "Jane Doe\n"
        "742 Evergreen Terrace, Apt 4B, Springfield, IL 62704\n"
        "Phone: +1 (415) 555-0192 | Email: jane.doe@example.com\n"
        "LinkedIn: https://www.linkedin.com/in/janedoe-dev\n"
        "GitHub: https://github.com/janedoe\n"
        "Portfolio: https://janedoe.dev\n"
        "DOB: 1995-08-14 | Nationality: Canadian\n"
        "\nExperience\n"
        "Software Engineer, CloudScale Inc (2020 - 2024)\n"
        "Built microservices with Python, React, Kubernetes, and AWS.\n"
    )
    page2 = (
        "Education\n"
        "B.Tech Computer Science, Custom Tech Academy, Class of 2018\n"
        "References: Available upon request from Jane Doe.\n"
    )
    full_text = f"{page1}\n\f\n{page2}"
    extracted = {
        "document_type": "pdf",
        "page_count": 2,
        "pages": [
            {"page_number": 1, "text": page1, "char_start": 0, "char_end": len(page1), "extraction_method": "pymupdf"},
            {
                "page_number": 2,
                "text": page2,
                "char_start": len(page1) + 3,
                "char_end": len(full_text),
                "extraction_method": "pymupdf",
            },
        ],
        "full_text": full_text,
    }
    config = RedactionConfig(
        mask_institutions=True,
        mask_graduation_years=True,
        mask_demographic_proxies=True,
        custom_institution_names=["Custom Tech Academy"],
        candidate_alias="CANDIDATE_042",
    )

    result = anonymization_service.anonymize_document(
        extracted,
        config=config,
        original_filename="Jane_Doe_Resume_2025.pdf",
    )
    artifact = result.artifact
    anon_text = artifact["full_text"]

    assert "Jane Doe" not in anon_text
    assert "jane.doe@example.com" not in anon_text
    assert "415" not in anon_text
    assert "Evergreen Terrace" not in anon_text
    assert "janedoe-dev" not in anon_text
    assert "github.com/janedoe" not in anon_text
    assert "janedoe.dev" not in anon_text
    assert "1995-08-14" not in anon_text
    assert "Canadian" not in anon_text
    assert "Custom Tech Academy" not in anon_text
    assert "2018" not in anon_text

    assert "CANDIDATE_042" in anon_text
    assert "[LINKEDIN_REDACTED]" in anon_text
    assert "[GITHUB_REDACTED]" in anon_text
    assert "[URL_REDACTED]" in anon_text
    assert "[DOB_REDACTED]" in anon_text
    assert "[INSTITUTION_REDACTED]" in anon_text
    assert "[YEAR_REDACTED]" in anon_text
    assert "2020 - 2024" in anon_text
    assert "React, Kubernetes, and AWS" in anon_text

    # Page boundaries and offsets must align exactly
    assert len(artifact["pages"]) == 2
    for p in artifact["pages"]:
        assert anon_text[p["char_start"] : p["char_end"]] == p["text"]

    # Bidirectional offset mapping back to original page 2 text
    snippet = "B.Tech Computer Science"
    anon_idx = anon_text.index(snippet)
    orig_idx = map_anon_to_orig_offset(artifact["offset_map"], anon_idx)
    assert full_text[orig_idx : orig_idx + len(snippet)] == snippet
    assert map_orig_to_anon_offset(artifact["offset_map"], orig_idx) == anon_idx

    # Anonymized artifact must never store raw PII values in redactions metadata
    serialized = json.dumps(artifact)
    assert "jane.doe@example.com" not in serialized
    assert "Jane Doe" not in serialized
    assert "Custom Tech Academy" not in serialized


def test_docx_sections_and_configurable_bias_toggles():
    sec1 = "Alex Mercer"
    sec2 = "Education"
    sec3 = "M.S. Data Science, Stanford University, 2021"
    full_text = "\n".join([sec1, sec2, sec3])
    extracted = {
        "document_type": "docx",
        "page_count": None,
        "sections": [
            {"text": sec1, "block_type": "paragraph", "section": None, "paragraph_index": 0, "char_start": 0, "char_end": len(sec1)},
            {"text": sec2, "block_type": "paragraph", "section": "Education", "paragraph_index": 1, "char_start": len(sec1) + 1, "char_end": len(sec1) + 1 + len(sec2)},
            {"text": sec3, "block_type": "paragraph", "section": "Education", "paragraph_index": 2, "char_start": len(sec1) + 2 + len(sec2), "char_end": len(full_text)},
        ],
        "full_text": full_text,
    }
    config = RedactionConfig(mask_institutions=False, mask_graduation_years=False, candidate_alias="CANDIDATE_009")
    result = anonymization_service.anonymize_document(extracted, config=config)

    assert "Alex Mercer" not in result.artifact["full_text"]
    assert "Stanford University" in result.artifact["full_text"]
    assert "2021" in result.artifact["full_text"]
    assert len(result.artifact["sections"]) == 3
    assert result.artifact["sections"][2]["section"] == "Education"


def test_aes_gcm_identity_encryption_roundtrip_and_aad_isolation():
    service = IdentityMappingService(encryption_key="0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", key_id="k1")
    resume_a = uuid.uuid4()
    resume_b = uuid.uuid4()
    payload = {"full_name": "John Smith", "emails": ["john@example.com"]}

    encrypted, key_id = service.encrypt_identity(resume_a, payload)
    assert key_id == "k1"
    assert "John Smith" not in encrypted
    assert "0123456789abcdef" not in encrypted

    decrypted = service.decrypt_identity(resume_a, encrypted, key_id)
    assert decrypted == payload

    # Ciphertext cannot be transplanted to a different resume_id
    with pytest.raises(IdentityEncryptionError):
        service.decrypt_identity(resume_b, encrypted, key_id)

    # Tampered ciphertext fails authentication tag verification
    envelope = json.loads(encrypted)
    envelope["ciphertext"] = "AAAA" + envelope["ciphertext"][4:]
    with pytest.raises(IdentityEncryptionError):
        service.decrypt_identity(resume_a, json.dumps(envelope), key_id)


def test_privacy_boundary_blocks_unredacted_or_incomplete_resumes(monkeypatch, tmp_path):
    from app.services.storage_service import storage

    monkeypatch.setattr(storage, "root", tmp_path)
    resume = SimpleNamespace(id=uuid.uuid4(), anonymization_status="pending", anonymized_text_path=None)
    with pytest.raises(PrivacyBoundaryError):
        assert_resume_anonymized_for_ai(resume)

    # Residual email inside supposedly anonymized text is rejected
    with pytest.raises(PrivacyBoundaryError):
        verify_anonymized_text("CANDIDATE_001 email leaked@example.com")

    # Known candidate name inside text is rejected
    with pytest.raises(PrivacyBoundaryError):
        verify_anonymized_text("Resume of John Smith", known_identity={"full_name": "John Smith"})


class InMemoryPrivacyDB:
    def __init__(self, users: list[User], batch: ResumeBatch, resume: Resume):
        self.records: list[object] = [*users, batch, resume]

    def add(self, obj):
        now = datetime.now(timezone.utc)
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now
        self.records.append(obj)

    def flush(self):
        return None

    def commit(self):
        return None

    def refresh(self, obj):
        return None

    def get(self, model, obj_id):
        return next((r for r in self.records if isinstance(r, model) and r.id == obj_id), None)

    def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        params = statement.compile().params
        matches = [r for r in self.records if isinstance(r, entity)]
        if entity is CandidateProfile:
            rid = params.get("resume_id_1")
            return next((r for r in matches if r.resume_id == rid), None)
        if entity is CandidateIdentityMapping:
            rid = params.get("resume_id_1")
            return next((r for r in matches if r.resume_id == rid), None)
        if entity is IdentityRevealApproval:
            rid = params.get("resume_id_1")
            uid = params.get("grantee_user_id_1")
            return next((r for r in matches if r.resume_id == rid and (r.grantee_user_id == uid or r.grantee_user_id is None)), None)
        if entity is ProcessingJob:
            rid = params.get("resume_id_1")
            step = params.get("step_1")
            return next((r for r in matches if r.resume_id == rid and r.step == step), None)
        return matches[0] if matches else None

    def scalars(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        params = statement.compile().params
        matches = [r for r in self.records if isinstance(r, entity)]
        if entity is AuditLog:
            rid = params.get("resume_id_1")
            matches = [r for r in matches if r.resume_id == rid]
        return SimpleNamespace(all=lambda: matches)


def test_identity_reveal_authorization_shortlist_override_and_audit_log(monkeypatch, tmp_path):
    monkeypatch.setattr(resume_routes.storage, "root", tmp_path)
    service = IdentityMappingService(encryption_key="a" * 32, key_id="test-v1")
    monkeypatch.setattr(resume_routes, "identity_mapping_service", service)

    recruiter = User(id=uuid.uuid4(), full_name="Recruiter", email="r@example.com", role="recruiter", is_active=True)
    other_recruiter = User(id=uuid.uuid4(), full_name="Other", email="o@example.com", role="recruiter", is_active=True)
    hiring_manager = User(id=uuid.uuid4(), full_name="HM", email="hm@example.com", role="hiring_manager", is_active=True)
    admin = User(id=uuid.uuid4(), full_name="Admin", email="a@example.com", role="admin", is_active=True)

    batch_id = uuid.uuid4()
    resume_id = uuid.uuid4()
    batch = ResumeBatch(id=batch_id, owner_id=recruiter.id, name="Batch", status="completed", total_files=1, completed_count=1, rejected_files=[])
    resume = Resume(
        id=resume_id,
        batch_id=batch_id,
        original_filename="John_Smith_Resume.pdf",
        storage_key=f"original/batches/{batch_id}/{resume_id}/original_file.pdf",
        file_hash="0" * 64,
        mime_type="application/pdf",
        file_extension=".pdf",
        file_size=100,
        status=ResumeStatus.completed,
        anonymization_status="completed",
        anonymization_version=ANONYMIZATION_VERSION,
        anonymized_text_path=resume_routes.storage.write_anonymized(
            batch_id,
            resume_id,
            {"anonymization_version": "1", "anonymization_completed": True, "full_text": "CANDIDATE_001", "statistics": {"total_redactions": 1, "residual_pii_check_passed": True}},
        ),
    )

    db = InMemoryPrivacyDB([recruiter, other_recruiter, hiring_manager, admin], batch, resume)
    service.upsert_mapping(db, resume_id, {"candidate_alias": "CANDIDATE_001", "full_name": "John Smith", "emails": ["john@example.com"]})

    active_user = {"current": recruiter}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: active_user["current"]

    try:
        with TestClient(app) as client:
            # 1. Anonymized text endpoint works for authorized owner
            anon_resp = client.get(f"/api/v1/resumes/{resume_id}/anonymized")
            assert anon_resp.status_code == 200
            assert anon_resp.json()["full_text"] == "CANDIDATE_001"

            # 2. Cannot reveal identity before candidate is shortlisted (without override)
            denied = client.get(f"/api/v1/resumes/{resume_id}/identity")
            assert denied.status_code == 403

            # 3. Non-owner recruiter gets 404
            active_user["current"] = other_recruiter
            assert client.get(f"/api/v1/resumes/{resume_id}/identity").status_code == 404

            # 4. Recruiter shortlists candidate -> reveal succeeds and writes audit log
            active_user["current"] = recruiter
            shortlist_resp = client.post(f"/api/v1/resumes/{resume_id}/shortlist", json={"shortlisted": True})
            assert shortlist_resp.status_code == 200
            assert shortlist_resp.json()["shortlisted"] is True

            reveal_resp = client.get(f"/api/v1/resumes/{resume_id}/identity")
            assert reveal_resp.status_code == 200
            body = reveal_resp.json()
            assert body["authorization_basis"] == "shortlisted"
            assert body["identity"]["full_name"] == "John Smith"

            # 5. Hiring manager owning batch still blocked without explicit approval, even if shortlisted
            batch.owner_id = hiring_manager.id
            active_user["current"] = hiring_manager
            assert client.get(f"/api/v1/resumes/{resume_id}/identity").status_code == 403

            # 6. Admin grants explicit approval to hiring manager -> reveal succeeds
            active_user["current"] = admin
            approve_resp = client.post(
                f"/api/v1/identity-approvals/{resume_id}",
                json={"grantee_user_id": str(hiring_manager.id), "reason": "Panel interview review"},
            )
            assert approve_resp.status_code == 201

            active_user["current"] = hiring_manager
            hm_reveal = client.get(f"/api/v1/resumes/{resume_id}/identity")
            assert hm_reveal.status_code == 200

            # 7. Audit logs capture denied, shortlisted, approval, and revealed events without leaking key
            active_user["current"] = admin
            logs_resp = client.get(f"/api/v1/identity-approvals/{resume_id}/audit-logs")
            assert logs_resp.status_code == 200
            actions = [entry["action"] for entry in logs_resp.json()]
            assert "identity_reveal_denied" in actions
            assert "candidate_shortlisted" in actions
            assert "identity_revealed" in actions
            assert "identity_reveal_approved" in actions
    finally:
        app.dependency_overrides.clear()


def test_celery_anonymize_resume_task_and_idempotency(monkeypatch, tmp_path):
    monkeypatch.setattr(resume_tasks.storage, "root", tmp_path)
    batch_id = uuid.uuid4()
    resume_id = uuid.uuid4()
    raw_text = "Alice Johnson\nalice@example.com\nPhone: 555-234-5678\nSkills: Python, FastAPI"
    extracted_key = resume_tasks.storage.write_extracted(
        batch_id,
        resume_id,
        {
            "processing_version": "1",
            "document_type": "pdf",
            "page_count": 1,
            "pages": [{"page_number": 1, "text": raw_text, "char_start": 0, "char_end": len(raw_text)}],
            "full_text": raw_text,
        },
    )

    recruiter = User(id=uuid.uuid4(), full_name="R", email="r@e.com", role="recruiter", is_active=True)
    batch = ResumeBatch(id=batch_id, owner_id=recruiter.id, name="B", status="completed", total_files=1, completed_count=1, rejected_files=[])
    resume = Resume(
        id=resume_id,
        batch_id=batch_id,
        original_filename="Alice_Johnson_CV.pdf",
        storage_key=f"original/batches/{batch_id}/{resume_id}/original_file.pdf",
        file_hash="1" * 64,
        mime_type="application/pdf",
        file_extension=".pdf",
        file_size=50,
        extracted_text_path=extracted_key,
        status=ResumeStatus.completed,
        anonymization_status="pending",
    )
    db = InMemoryPrivacyDB([recruiter], batch, resume)
    monkeypatch.setattr(resume_tasks, "SessionLocal", lambda: db)
    monkeypatch.setattr(resume_tasks, "identity_mapping_service", IdentityMappingService(encryption_key="b" * 32, key_id="task-k1"))

    class _Ctx:
        def __enter__(self):
            return db

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(resume_tasks, "SessionLocal", lambda: _Ctx())

    first = resume_tasks.anonymize_resume.apply(args=[str(resume_id)], throw=True).get()
    assert first["status"] == "completed"
    assert resume.anonymization_status == "completed"
    assert resume.anonymization_version == ANONYMIZATION_VERSION
    assert resume.anonymized_text_path is not None

    anon_payload = resume_tasks.storage.read_anonymized(resume.anonymized_text_path)
    assert "Alice Johnson" not in anon_payload["full_text"]
    assert "alice@example.com" not in anon_payload["full_text"]
    assert "Python, FastAPI" in anon_payload["full_text"]

    mapping = db.scalar(resume_tasks.select(CandidateIdentityMapping).where(CandidateIdentityMapping.resume_id == resume_id))
    assert mapping is not None
    profile = db.scalar(resume_tasks.select(CandidateProfile).where(CandidateProfile.resume_id == resume_id))
    assert profile is not None
    assert profile.anonymized_name.startswith("CANDIDATE_")
    job = db.scalar(resume_tasks.select(ProcessingJob).where(ProcessingJob.resume_id == resume_id, ProcessingJob.step == ANONYMIZATION_STEP))
    assert job is not None and job.status == ProcessingStatus.completed

    # Second run is idempotent
    second = resume_tasks.anonymize_resume.apply(args=[str(resume_id)], throw=True).get()
    assert second["status"] == "completed"
    assert second["idempotent"] is True


def test_presidio_location_in_header_requires_address_cue():
    detector = PIIDetector()
    skills = "Skills: SAS, R, Git/GitHub, Django, Flask, Tableau, UI/UX"
    assert detector._map_presidio_entity("LOCATION", "Tableau", skills.index("Tableau"), skills.index("Tableau") + len("Tableau"), len(skills), skills) is None

    address = "Location: Cambridge"
    assert detector._map_presidio_entity("LOCATION", "Cambridge", address.index("Cambridge"), len(address), len(address), address) == "ADDRESS"


def test_demographic_label_rule_does_not_match_age_inside_single_page_application():
    assert DEMOGRAPHIC_LABELED_REGEX.search("Single-page-Application (SPA)") is None
    match = DEMOGRAPHIC_LABELED_REGEX.search("\nAge: 35\nSkills: Python")
    assert match is not None
    assert match.group(1) == "35"
