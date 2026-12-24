import uuid

import pytest
import httpx
from groq import RateLimitError, APIConnectionError, APIStatusError
from pydantic import ValidationError

from app.schemas.job_description import JDRequirements
from app.schemas.ai_extraction import ResumeFactClaim
from app.core.config import Settings
from app.services.ai.groq_provider import GroqProvider, ProviderError, _bound_fact_evidence
from app.services.evidence_validation_service import validate_evidence
from app.main import app
from app.services.anonymization.anonymization_service import PrivacyBoundaryError
from app.services.resume_extraction_service import _fact_supported_by_quote, build_chunks, extract_resume_profile
from app.services.jd_extraction_service import extract_jd_requirements


def test_jd_requirements_allow_unspecified_experience_and_separate_skills():
    result = JDRequirements.model_validate({"required_skills": [{"name": "Python", "mandatory": True}],
                                            "preferred_skills": [{"name": "Docker", "mandatory": False}]})
    assert result.minimum_experience_years is None
    assert result.maximum_experience_years is None
    assert result.required_skills[0].mandatory is True
    assert result.preferred_skills[0].mandatory is False


def test_jd_requirements_reject_inverted_experience_range():
    with pytest.raises(ValidationError):
        JDRequirements(minimum_experience_years=5, maximum_experience_years=2)


def test_jd_extraction_persists_validated_requirements_without_inventing_experience():
    class JD:
        id = uuid.uuid4()
        title = "Backend Engineer"
        description = "Python required; Docker preferred."
        requirements = {}
        extraction_status = "processing"
        extraction_model = None
        requirements_version = None

    class Provider:
        def complete_json(self, **kwargs):
            return {"data": {"job_title": None,
                             "required_skills": [{"name": "Python", "mandatory": False}],
                             "preferred_skills": [{"name": "Docker", "mandatory": True}],
                             "minimum_experience_years": None, "maximum_experience_years": None,
                             "education_requirements": [], "certifications": [], "responsibilities": [],
                             "qualifications": [], "preferred_qualifications": []},
                    "model": "mock-model", "input_tokens": 10, "output_tokens": 12, "latency_ms": 8}

    class FakeDB:
        added = []
        def add(self, item):
            self.added.append(item)
        def flush(self):
            return None

    jd, db = JD(), FakeDB()
    result = extract_jd_requirements(db, jd, provider=Provider())
    assert result["minimum_experience_years"] is None
    assert result["job_title"] == jd.title
    assert result["required_skills"][0]["mandatory"] is True
    assert result["preferred_skills"][0]["mandatory"] is False
    assert jd.extraction_status == "completed"
    assert len(db.added) == 1


def test_jd_extraction_rejects_empty_or_incomplete_model_result():
    from app.services.jd_extraction_service import REQUIRED_OUTPUT_KEYS

    class JD:
        title = "Backend Engineer"
        description = "Python is required and the role builds APIs."

    class Provider:
        def __init__(self, data):
            self.data = data
        def complete_json(self, **kwargs):
            return {"data": self.data, "model": "mock-model"}

    class FakeDB:
        added = []
        def add(self, item):
            self.added.append(item)

    complete_empty = {key: [] for key in REQUIRED_OUTPUT_KEYS}
    complete_empty.update({"job_title": None, "minimum_experience_years": None, "maximum_experience_years": None})
    with pytest.raises(ValueError, match="invalid job requirements"):
        extract_jd_requirements(FakeDB(), JD(), provider=Provider(complete_empty))
    with pytest.raises(ValueError, match="invalid job requirements"):
        extract_jd_requirements(FakeDB(), JD(), provider=Provider({"job_title": "Backend Engineer"}))


def test_chunking_retains_exact_offsets_and_page_numbers():
    text = "A" * 90 + " " + "B" * 90
    artifact = {"full_text": text, "pages": [{"page_number": 1, "char_start": 0, "char_end": 91},
                                                 {"page_number": 2, "char_start": 91, "char_end": len(text)}]}
    chunks = build_chunks(artifact, chunk_size=50, overlap=5)
    assert chunks
    assert all(text[item["start"]:item["end"]] == item["text"] for item in chunks)
    assert any(1 in chunk["page_numbers"] for chunk in chunks)
    assert any(2 in chunk["page_numbers"] for chunk in chunks)


def test_evidence_is_exact_and_offsets_are_backend_derived():
    source = "Intro\fBuilt APIs with Python."
    result = validate_evidence(source, "Built APIs with Python.", pages=[
        {"page_number": 1, "char_start": 0, "char_end": 5},
        {"page_number": 2, "char_start": 6, "char_end": len(source)},
    ], sections=[])
    assert result.status == "verified"
    assert source[result.start:result.end] == result.text
    assert result.page_number == 2


def test_invalid_evidence_is_rejected():
    result = validate_evidence("Python was used.", "Go was used.", pages=[], sections=[])
    assert result.status == "rejected"
    assert result.start is None


def test_groq_provider_marks_malformed_json_as_bounded_retryable_failure():
    class Fake:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    class Message:
                        content = "{invalid"
                    class Choice:
                        message = Message()
                    class Response:
                        choices = [Choice()]
                        usage = None
                    return Response()
    provider = GroqProvider(client=Fake())
    with pytest.raises(ProviderError) as exc:
        provider.complete_json(system="s", user="u", operation="test")
    assert exc.value.code == "invalid_json"
    assert exc.value.retryable is True


def test_groq_provider_uses_strict_schema_output():
    calls = []

    class Fake:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    calls.append(kwargs)
                    class Message:
                        content = '{"facts": [], "professional_summary": null, "current_job_title": null, "career_domain": null}'
                    class Choice:
                        message = Message()
                    class Response:
                        choices = [Choice()]
                        usage = None
                    return Response()

    result = GroqProvider(client=Fake()).complete_json(system="Return structured output", user="{}", operation="test")
    assert result["data"]["facts"] == []
    assert len(calls) == 1
    response_format = calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert calls[0]["reasoning_effort"] == "low"
    assert calls[0]["max_completion_tokens"] == 4096
    value_schema = response_format["json_schema"]["schema"]["properties"]["facts"]["items"]["properties"]["value"]
    assert len(value_schema["anyOf"]) == 2


def test_groq_provider_recovers_rejected_top_level_resume_fact_array():
    generated = '[{"kind":"skill","value":{"name":"Python"},"evidence":{"text":"Used Python","chunk_id":"chunk-0"}}]'
    response = httpx.Response(
        400,
        json={"error": {"message": "wrong root shape", "code": "json_validate_failed", "failed_generation": generated}},
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
    )

    class Fake:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    raise APIStatusError("bad request", response=response, body=response.json())

    result = GroqProvider(client=Fake()).complete_json(system="s", user="u", operation="resume_profile")
    assert result["data"]["professional_summary"] is None
    assert result["data"]["facts"][0]["kind"] == "skill"


def test_recovered_fact_evidence_is_bounded_to_schema_limit():
    long_quote = "A" * 2500
    facts = [{"kind": "employment", "value": {}, "evidence": {"text": long_quote}}]
    bounded = _bound_fact_evidence(facts)
    assert len(bounded[0]["evidence"]["text"]) == 2000
    assert facts[0]["evidence"]["text"] == long_quote


def test_recovery_drops_claims_without_evidence_instead_of_inventing_it():
    from app.services.ai.groq_provider import _recover_resume_fact_output

    details = {"code": "json_validate_failed", "failed_generation": '[{"kind":"skill","value":{"name":"Python"}},{"kind":"skill","value":{"name":"SQL"},"evidence":{"text":"Used SQL"}}]'}
    recovered = _recover_resume_fact_output(details, operation="resume_profile")
    assert recovered is not None
    assert [fact["value"]["name"] for fact in recovered["facts"]] == ["SQL"]


def test_recovery_keeps_valid_object_and_drops_fact_missing_evidence():
    from app.services.ai.groq_provider import _recover_resume_fact_output

    details = {"code": "json_validate_failed", "failed_generation": '{"professional_summary":null,"current_job_title":null,"career_domain":null,"facts":[{"kind":"skill","value":{"name":"Python"}},{"kind":"skill","value":{"name":"SQL"},"evidence":{"text":"Used SQL"}}]}'}
    recovered = _recover_resume_fact_output(details, operation="resume_profile")
    assert recovered is not None
    assert [fact["value"]["name"] for fact in recovered["facts"]] == ["SQL"]


def test_groq_provider_does_not_recover_array_for_other_operation():
    response = httpx.Response(
        400,
        json={"error": {"message": "wrong root shape", "code": "json_validate_failed", "failed_generation": "[]"}},
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
    )

    class Fake:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    raise APIStatusError("bad request", response=response, body=response.json())

    with pytest.raises(ProviderError):
        GroqProvider(client=Fake()).complete_json(system="s", user="u", operation="jd_requirements")


@pytest.mark.parametrize("provider_exception,expected_code", [
    (APIConnectionError(request=httpx.Request("POST", "https://api.groq.com")), "provider_unavailable"),
    (RateLimitError("rate limited", response=httpx.Response(429, headers={"retry-after": "2"}, request=httpx.Request("POST", "https://api.groq.com")), body={}), "rate_limit"),
])
def test_groq_provider_classifies_retryable_api_failures(provider_exception, expected_code):
    class Fake:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    raise provider_exception
    with pytest.raises(ProviderError) as exc:
        GroqProvider(client=Fake()).complete_json(system="s", user="u", operation="test")
    assert exc.value.code == expected_code
    assert exc.value.retryable is True
    if expected_code == "rate_limit":
        assert exc.value.retry_after == 2


def test_chunk_payload_does_not_include_document_metadata():
    chunks = build_chunks({"full_text": "Software engineer", "pages": [], "sections": [{"section": "Private Name", "text": "Software engineer"}]}, chunk_size=100)
    assert chunks == [{"chunk_id": "chunk-0", "start": 0, "end": 17, "page_numbers": [], "text": "Software engineer"}]


def test_required_and_preferred_skill_buckets_enforce_mandatory_flag():
    result = JDRequirements.model_validate({"required_skills": [{"name": "Python", "mandatory": False}],
                                            "preferred_skills": [{"name": "Docker", "mandatory": True}]})
    assert result.required_skills[0].mandatory is True
    assert result.preferred_skills[0].mandatory is False


def test_fact_values_must_be_supported_by_cited_quote():
    assert _fact_supported_by_quote({"name": "Python", "category": "programming_language"}, "Used Python for APIs")
    assert not _fact_supported_by_quote({"name": "Rust"}, "Used Python for APIs")
    assert not _fact_supported_by_quote({"is_current": True}, "Employment ended in 2022")


def test_phase4_apis_are_registered():
    paths = set(app.openapi()["paths"])
    assert "/api/v1/job-descriptions" in paths
    assert "/api/v1/job-descriptions/{jd_id}/extract" in paths
    assert "/api/v1/resumes/{resume_id}/profile" in paths
    assert "/api/v1/resumes/batches/{batch_id}/extraction-status" in paths
    assert "/api/v1/candidates/{candidate_id}/experience" in paths


def test_phase4_extraction_version_environment_variable_is_loaded():
    assert Settings(_env_file=None, EXTRACTION_VERSION="test-version").ai_extraction_version == "test-version"


def test_groq_base_url_is_host_only_for_installed_sdk_path():
    assert Settings(_env_file=None).groq_api_base_url == "https://api.groq.com"


def test_phase4_employment_fact_requires_original_date_fields_and_evidence():
    record = ResumeFactClaim.model_validate({
        "kind": "employment",
        "value": {"job_title": "Developer", "company_name": None, "start_date": "Jan 2020", "end_date": "Present",
                  "is_current": True, "responsibilities": [], "technologies_used": []},
        "evidence": {"text": "Developer, Jan 2020 - Present"},
    })
    assert record.value["start_date"] == "Jan 2020"
    assert record.value["end_date"] == "Present"
    with pytest.raises(ValidationError):
        ResumeFactClaim.model_validate({"kind": "employment", "value": {"job_title": "Developer"}, "evidence": {"text": "Developer"}})


def test_resume_extraction_sends_only_anonymized_text(monkeypatch):
    import json
    import app.services.resume_extraction_service as service

    artifact = {"anonymization_completed": True, "full_text": "Python developer", "pages": [],
                "sections": [{"char_start": 0, "char_end": 16, "section": "private original name"}]}
    monkeypatch.setattr(service, "assert_resume_anonymized_for_ai", lambda _resume: artifact)
    monkeypatch.setattr(service, "_read_cache", lambda _key: None)
    monkeypatch.setattr(service, "_write_cache", lambda _key, _payload: None)

    class Provider:
        user_prompt = None
        def complete_json(self, *, system, user, operation):
            self.user_prompt = user
            return {"data": {"professional_summary": None, "current_job_title": None, "career_domain": None,
                             "facts": [{"kind": "skill", "value": {"name": "Python", "category": "language"},
                                        "evidence": {"text": "Python", "chunk_id": "chunk-0"}}]},
                    "model": "mock-model", "input_tokens": 5, "output_tokens": 4, "latency_ms": 3}

    class FakeDB:
        added = []
        def scalar(self, statement):
            return None
        def execute(self, statement):
            return None
        def add(self, obj):
            self.added.append(obj)
        def add_all(self, objs):
            self.added.extend(objs)
        def flush(self):
            return None

    resume = type("ResumeStub", (), {"id": uuid.uuid4(), "batch_id": uuid.uuid4(),
                                     "anonymized_text_path": None, "original_filename": "Person Name private.pdf",
                                     "ai_extraction_status": "queued", "ai_extraction_error": None})()
    resume.anonymized_text_path = f"anonymized/batches/{resume.batch_id}/{resume.id}/anonymized_text.json"
    provider, db = Provider(), FakeDB()
    profile = extract_resume_profile(db, resume, provider=provider)
    prompt = json.loads(provider.user_prompt)
    assert prompt["text"] == "Python developer"
    assert "Person Name" not in provider.user_prompt
    assert "private original name" not in provider.user_prompt
    fact = next(obj for obj in db.added if getattr(obj, "kind", None) == "skill")
    assert fact.verification_status == "verified"
    assert fact.text_snippet == "Python"
    assert profile.extraction_status == "completed"


def test_resume_extraction_fails_closed_when_anonymization_is_unavailable(monkeypatch):
    import app.services.resume_extraction_service as service

    def blocked(_resume):
        raise PrivacyBoundaryError("anonymization required")
    monkeypatch.setattr(service, "assert_resume_anonymized_for_ai", blocked)

    class Provider:
        called = False
        def complete_json(self, **kwargs):
            self.called = True
            return {}

    resume = type("ResumeStub", (), {"id": uuid.uuid4(), "batch_id": uuid.uuid4(),
                                     "anonymized_text_path": None})()
    resume.anonymized_text_path = f"anonymized/batches/{resume.batch_id}/{resume.id}/anonymized_text.json"
    provider = Provider()
    with pytest.raises(PrivacyBoundaryError):
        extract_resume_profile(object(), resume, provider=provider)
    assert provider.called is False
