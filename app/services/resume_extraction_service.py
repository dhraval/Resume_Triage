import hashlib
import json
import logging
import re

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import APIUsageMetric, CandidateFact, CandidateProfile, EmploymentHistory, Resume
from app.schemas.ai_extraction import ResumeChunkExtraction, ResumeFactClaim
from app.services.ai.provider_factory import get_provider
from app.services.anonymization.anonymization_service import PrivacyBoundaryError, assert_resume_anonymized_for_ai
from app.services.evidence_validation_service import validate_evidence

logger = logging.getLogger(__name__)
SYSTEM = """Extract only facts explicitly stated in this anonymized resume chunk. Never infer missing dates, skills, proficiency, or qualifications. Do not extract demographic or protected characteristics. For every fact include a short verbatim evidence quote copied exactly from this chunk.
The response MUST be one top-level JSON OBJECT, never a top-level JSON array. Return exactly this object shape: {"professional_summary": null, "current_job_title": null, "career_domain": null, "facts": []}. Put each extracted claim inside the facts array. Even when there are no facts, return the object with an empty facts array. Do not return only the facts array.
For every evidence.text, return only the shortest exact quote that supports the fact, with a maximum length of 500 characters. Never quote an entire employment section or chunk. For each employment fact, value must contain every key: job_title (string or null), company_name (string or null), start_date (string or null), end_date (string or null), is_current (boolean or null), responsibilities (array of strings), and technologies_used (array of strings). Preserve start_date and end_date exactly as written, including formats such as 'Jan 2020' and 'Present'. Do not normalize or calculate dates. Use null for missing dates and do not infer is_current unless the resume states it or uses an ongoing phrase such as Present/Current. Keep a separate employment fact for each distinct role and provide evidence from this chunk."""


def build_chunks(artifact: dict, chunk_size: int | None = None, overlap: int | None = None) -> list[dict]:
    text = artifact.get("full_text")
    if not isinstance(text, str):
        raise PrivacyBoundaryError("anonymized artifact has no full text")
    chunk_size = chunk_size or settings.resume_extraction_chunk_size
    overlap = overlap if overlap is not None else settings.resume_extraction_chunk_overlap
    if len(text) > settings.ai_max_resume_chars:
        raise ValueError("anonymized resume exceeds configured extraction character limit")
    # Prefer page ranges. Split very large pages at whitespace while retaining exact global offsets.
    ranges = []
    pages = sorted(artifact.get("pages") or [], key=lambda p: int(p.get("char_start", 0)))
    if pages:
        for page in pages:
            start, end = int(page.get("char_start", 0)), int(page.get("char_end", 0))
            while end - start > chunk_size:
                stop = text.rfind(" ", start + chunk_size // 2, start + chunk_size)
                stop = stop if stop > start else start + chunk_size
                ranges.append((start, stop))
                start = max(start + 1, stop - overlap)
            if end > start:
                ranges.append((start, end))
    else:
        start = 0
        while start < len(text):
            stop = min(len(text), start + chunk_size)
            if stop < len(text):
                boundary = text.rfind(" ", start + chunk_size // 2, stop)
                if boundary > start:
                    stop = boundary
            ranges.append((start, stop))
            if stop >= len(text):
                break
            start = max(start + 1, stop - overlap)
    chunks = []
    for index, (start, end) in enumerate(ranges):
        # Do not include filenames, original section labels, or identity metadata in the prompt.
        page_numbers = [p.get("page_number") for p in pages if int(p.get("char_start", -1)) < end and int(p.get("char_end", -1)) > start]
        cid = f"chunk-{index}"
        chunks.append({"chunk_id": cid, "start": start, "end": end, "page_numbers": page_numbers, "text": text[start:end]})
    return chunks


def extract_resume_profile(db: Session, resume: Resume, provider=None) -> CandidateProfile:
    if not settings.resume_extraction_enabled:
        raise ValueError("resume extraction is disabled")
    # Enforce the exact generated per-resume key; never follow an arbitrary DB path.
    expected_key = f"anonymized/batches/{resume.batch_id}/{resume.id}/anonymized_text.json"
    if resume.anonymized_text_path != expected_key:
        raise PrivacyBoundaryError("anonymized artifact key does not match this resume")
    artifact = assert_resume_anonymized_for_ai(resume)
    text = artifact.get("full_text", "")
    chunks = build_chunks(artifact)
    if settings.app_env == "development":
        logger.info(
            "local_resume_extraction_diagnostic resume_id=%s stage=privacy_check_passed anonymized_chars=%d chunk_count=%d model=%s",
            resume.id, len(text), len(chunks), settings.groq_model,
        )
    provider = provider or get_provider()
    claims = []
    summaries = []
    usage_metrics = []
    top_values = {"current_job_title": [], "career_domain": []}
    for chunk in chunks:
        cache_key = hashlib.sha256((settings.ai_extraction_version + "\0" + settings.groq_model + "\0" + chunk["text"]).encode()).hexdigest()
        cache_path = f"ai-cache/resumes/{resume.id}/{settings.ai_extraction_version}/{cache_key}.json"
        cached = _read_cache(cache_path)
        if cached is None:
            prompt = json.dumps({"chunk_id": chunk["chunk_id"], "text": chunk["text"]}, ensure_ascii=False)
            if settings.app_env == "development":
                logger.info(
                    "local_resume_extraction_diagnostic resume_id=%s stage=provider_request chunk_id=%s chunk_chars=%d",
                    resume.id, chunk["chunk_id"], len(chunk["text"]),
                )
            response = provider.complete_json(system=SYSTEM, user=prompt, operation="resume_profile")
            try:
                result = ResumeChunkExtraction.model_validate(response["data"])
            except (ValidationError, KeyError, TypeError) as exc:
                db.add(APIUsageMetric(provider="groq", model_name=response.get("model", settings.groq_model), operation="resume_profile", latency_ms=response.get("latency_ms"), succeeded=False, error_code="invalid_output"))
                raise ValueError("Groq returned invalid candidate profile data") from exc
            if settings.app_env == "development":
                logger.info(
                    "local_resume_extraction_diagnostic resume_id=%s stage=chunk_validated chunk_id=%s fact_count=%d",
                    resume.id, chunk["chunk_id"], len(result.facts),
                )
            cached = {"data": result.model_dump(mode="json"), "model": response.get("model", settings.groq_model), "input_tokens": response.get("input_tokens"), "output_tokens": response.get("output_tokens"), "latency_ms": response.get("latency_ms")}
            usage_metrics.append(APIUsageMetric(provider="groq", model_name=cached["model"], operation="resume_profile", input_tokens=cached["input_tokens"], output_tokens=cached["output_tokens"], latency_ms=cached["latency_ms"], succeeded=True))
            _write_cache(cache_path, cached)
        result = ResumeChunkExtraction.model_validate(cached["data"])
        if result.professional_summary:
            summaries.append(result.professional_summary)
            if result.professional_summary in chunk["text"]:
                summary_evidence = validate_evidence(text, result.professional_summary, pages=artifact.get("pages") or [], sections=artifact.get("sections") or [])
                claims.append((ResumeFactClaim(kind="summary", value={"text": result.professional_summary}, evidence={"text": result.professional_summary, "chunk_id": chunk["chunk_id"]}), summary_evidence))
        for field in top_values:
            value = getattr(result, field)
            if value and value in chunk["text"] and value not in top_values[field]:
                top_values[field].append(value)
                field_evidence = validate_evidence(text, value, pages=artifact.get("pages") or [], sections=artifact.get("sections") or [])
                claims.append((ResumeFactClaim(kind=field, value={"value": value}, evidence={"text": value, "chunk_id": chunk["chunk_id"]}), field_evidence))
        for claim in result.facts:
            # Evidence must occur within the very chunk associated with the call.
            local = chunk["text"].find(claim.evidence.text)
            if local < 0:
                claims.append((claim, None))
            else:
                absolute_start = chunk["start"] + local
                evidence = validate_evidence(text, claim.evidence.text, pages=artifact.get("pages") or [], sections=artifact.get("sections") or [])
                # Overlap could find an earlier duplicate; anchor to this exact chunk occurrence.
                evidence = evidence.__class__(evidence.text, absolute_start, absolute_start + len(claim.evidence.text),
                    next((int(p["page_number"]) for p in artifact.get("pages", []) if int(p.get("char_start", -1)) <= absolute_start and absolute_start + len(claim.evidence.text) <= int(p.get("char_end", -1)) and p.get("page_number") is not None), None), None,
                    "verified" if absolute_start >= 0 and text[absolute_start:absolute_start + len(claim.evidence.text)] == claim.evidence.text else "rejected")
                if evidence.status == "verified" and any(int(s.get("char_start", -1)) <= absolute_start and absolute_start + len(claim.evidence.text) <= int(s.get("char_end", -1)) for s in artifact.get("sections", [])):
                    evidence = evidence.__class__(evidence.text, evidence.start, evidence.end, evidence.page_number, "document section", evidence.status)
                claims.append((claim, evidence))
    # Do not hold a DB transaction/connection during Groq calls. Persist call metrics with profile data.
    db.add_all(usage_metrics)
    profile = db.scalar(select(CandidateProfile).where(CandidateProfile.resume_id == resume.id).with_for_update())
    if profile is None:
        profile = CandidateProfile(resume_id=resume.id, anonymized_name=f"CANDIDATE_{str(resume.id).split('-')[0].upper()}", extracted_data={})
        db.add(profile)
        db.flush()
    db.execute(delete(EmploymentHistory).where(EmploymentHistory.profile_id == profile.id))
    db.execute(delete(CandidateFact).where(CandidateFact.profile_id == profile.id))
    # Deterministic deduplication of skills only; other fact categories remain separate records.
    seen_skills = set()
    seen_fact_hashes = set()
    for claim, evidence in claims:
        value = claim.value
        if claim.kind == "skill":
            name = str(value.get("name", "")).strip().casefold()
            if name and name in seen_skills:
                continue
            if name:
                seen_skills.add(name)
        status = evidence.status if evidence else "rejected"
        if evidence and evidence.status == "verified" and not _fact_supported_by_quote(value, evidence.text):
            status = "unverified"
        snippet = evidence.text if evidence else claim.evidence.text[:2000]
        content_hash = hashlib.sha256((claim.kind + "\0" + json.dumps(value, sort_keys=True, ensure_ascii=False) + "\0" + snippet).encode()).hexdigest()
        if content_hash in seen_fact_hashes:
            continue
        seen_fact_hashes.add(content_hash)
        db.add(CandidateFact(profile_id=profile.id, resume_id=resume.id, kind=claim.kind, value=value,
            page_number=evidence.page_number if evidence else None, section=evidence.section if evidence else None, text_snippet=snippet,
            char_start=evidence.start if evidence else None, char_end=evidence.end if evidence else None,
            extraction_method="groq", verification_status=status, content_hash=content_hash))
    # Summary itself is retained only if a verbatim citation supports it; otherwise mark missing.
    summary = next((s for s in summaries if s and s in text), None)
    profile.summary = summary
    # A scalar model claim is retained only when the exact string occurs in anonymized source.
    profile.current_job_title = top_values["current_job_title"][0] if top_values["current_job_title"] else None
    profile.career_domain = top_values["career_domain"][0] if top_values["career_domain"] else None
    profile.extracted_data = {"missing_fields": [name for name, value in (("professional_summary", summary), ("current_job_title", profile.current_job_title), ("career_domain", profile.career_domain)) if not value]}
    profile.extraction_version = settings.ai_extraction_version
    profile.extraction_model = settings.groq_model
    profile.extraction_status = "completed"
    profile.experience_calculation_status = "pending"
    profile.experience_source_hash = None
    profile.experience_calculated_at = None
    profile.total_experience_days = None
    profile.total_experience_years = None
    profile.total_experience_months = None
    profile.experience_months = None
    profile.display_experience = None
    profile.valid_employment_records = 0
    profile.invalid_employment_records = 0
    profile.uncertain_employment_records = 0
    profile.merged_periods = []
    profile.career_gaps = []
    resume.ai_extraction_status = "completed"
    resume.ai_extraction_error = None
    db.flush()
    return profile


def _read_cache(key):
    from app.services.storage_service import storage
    try:
        return storage.read_json(key)
    except (FileNotFoundError, ValueError):
        return None


def _write_cache(key, value):
    from app.services.storage_service import storage
    storage.write_json(key, value)


def _fact_supported_by_quote(value, quote: str) -> bool:
    """Require asserted values to be literal in their citation; classification labels are metadata."""
    metadata_keys = {"category", "skill_type", "verification_status", "chunk_id"}
    if isinstance(value, dict):
        for key, item in value.items():
            if key in metadata_keys:
                continue
            if key in {"is_current", "current"} and isinstance(item, bool):
                if item:
                    if not re.search(r"\b(current|currently|present|ongoing|now)\b", quote, re.IGNORECASE):
                        return False
                else:
                    end_value = value.get("end_date") if isinstance(value, dict) else None
                    if not isinstance(end_value, str) or not end_value.strip() or end_value.casefold() not in quote.casefold():
                        return False
                continue
            if not _fact_supported_by_quote(item, quote):
                return False
        return True
    if isinstance(value, list):
        return all(_fact_supported_by_quote(item, quote) for item in value)
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, (int, float)):
        return str(value) in quote
    if isinstance(value, str):
        cleaned = value.strip()
        return not cleaned or cleaned.casefold() in quote.casefold()
    return False


