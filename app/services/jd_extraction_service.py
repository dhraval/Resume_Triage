import logging
import json

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import APIUsageMetric, JobDescription
from app.schemas.job_description import JDRequirements
from app.services.ai.provider_factory import get_provider

logger = logging.getLogger(__name__)
SYSTEM = """You extract job requirements. Read all of the supplied job title and description, then return exactly one JSON object (not markdown and not wrapped in another object) with every key below:
{
  "job_title": string or null,
  "required_skills": [{"name": string, "importance": "high"|"medium"|"low", "mandatory": true}],
  "preferred_skills": [{"name": string, "importance": "high"|"medium"|"low", "mandatory": false}],
  "minimum_experience_years": number or null,
  "maximum_experience_years": number or null,
  "education_requirements": [string],
  "certifications": [string],
  "responsibilities": [string],
  "qualifications": [string],
  "preferred_qualifications": [string]
}
Extract only information explicitly present in the source; never infer or invent. The source has dedicated required and preferred sections: populate those fields from their corresponding sections. Do not leave a category empty when the source explicitly has matching content. Put mandatory requirements only in required_skills and optional/desirable requirements only in preferred_skills. Keep experience values null unless years are explicitly specified; for '4+ years', minimum is 4 and maximum is null. Preserve alternatives such as 'FastAPI or Django' as an alternative requirement. Responsibilities are duties the role performs; qualifications are candidate prerequisites. Importance is high for explicit required/core criteria, medium for ordinary criteria, and low only when clearly minor. Use empty arrays only when that category is absent."""
REQUIRED_OUTPUT_KEYS = {
    "job_title", "required_skills", "preferred_skills", "minimum_experience_years",
    "maximum_experience_years", "education_requirements", "certifications",
    "responsibilities", "qualifications", "preferred_qualifications",
}


def has_substantive_requirements(payload: dict | None) -> bool:
    payload = payload or {}
    list_fields = (
        "required_skills", "preferred_skills", "education_requirements", "certifications",
        "responsibilities", "qualifications", "preferred_qualifications",
    )
    return any(payload.get(field) for field in list_fields) or any(
        payload.get(field) is not None for field in ("minimum_experience_years", "maximum_experience_years")
    )


def extract_jd_requirements(db: Session, jd: JobDescription, provider=None) -> dict:
    if not settings.jd_extraction_enabled:
        raise ValueError("job-description extraction is disabled")
    provider = provider or get_provider()
    user_input = json.dumps({
        "job_title": jd.title,
        "job_description": jd.description,
        "required_output_schema": JDRequirements.model_json_schema(),
    }, ensure_ascii=False)
    response = provider.complete_json(system=SYSTEM, user=user_input, operation="jd_requirements")
    try:
        raw_data = response["data"]
        if not isinstance(raw_data, dict) or not REQUIRED_OUTPUT_KEYS.issubset(raw_data):
            raise ValueError("Groq response omitted required JD fields")
        requirements = JDRequirements.model_validate(raw_data)
        if not has_substantive_requirements(requirements.model_dump(mode="json")):
            raise ValueError("Groq response contained no extracted JD requirements")
    except (ValidationError, KeyError, TypeError, ValueError) as exc:
        raw_data = response.get("data") if isinstance(response, dict) else None
        missing = sorted(REQUIRED_OUTPUT_KEYS - set(raw_data)) if isinstance(raw_data, dict) else sorted(REQUIRED_OUTPUT_KEYS)
        logger.warning(
            "jd_extraction_output_invalid jd_id=%s reason=%s response_keys=%s missing_fields=%s",
            getattr(jd, "id", "unknown"),
            "no_substantive_requirements" if isinstance(exc, ValueError) and "no extracted" in str(exc) else type(exc).__name__,
            sorted(raw_data.keys()) if isinstance(raw_data, dict) else [],
            missing,
        )
        db.add(APIUsageMetric(provider="groq", model_name=response.get("model", settings.groq_model), operation="jd_requirements", latency_ms=response.get("latency_ms"), succeeded=False, error_code="invalid_output"))
        raise ValueError("Groq returned invalid job requirements") from exc
    payload = requirements.model_dump(mode="json")
    # Model output cannot replace the recruiter-authored title without explicit text.
    if not payload.get("job_title"):
        payload["job_title"] = jd.title
    jd.requirements = payload
    jd.extraction_status = "completed"
    jd.extraction_model = response.get("model", settings.groq_model)
    jd.requirements_version = settings.ai_extraction_version
    db.add(APIUsageMetric(provider="groq", model_name=jd.extraction_model, operation="jd_requirements", input_tokens=response.get("input_tokens"), output_tokens=response.get("output_tokens"), latency_ms=response.get("latency_ms"), succeeded=True))
    db.flush()
    return payload
