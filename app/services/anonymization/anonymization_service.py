from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.core.config import settings
from app.core.telemetry import log_event
from app.models import Resume
from app.services.anonymization.pii_detector import PIIDetector, PIISpan, pii_detector
from app.services.anonymization.redaction_rules import (
    DOB_REGEX,
    EMAIL_REGEX,
    GITHUB_REGEX,
    LINKEDIN_REGEX,
    PHONE_REGEX,
    RedactionConfig,
)
from app.services.storage_service import storage

logger = logging.getLogger(__name__)

ANONYMIZATION_VERSION = "1"
ANONYMIZATION_STEP = f"anonymization_v{ANONYMIZATION_VERSION}"


class PrivacyBoundaryError(RuntimeError):
    """Raised when an operation attempts to pass unverified or non-anonymized resume text to AI."""


@dataclass(frozen=True)
class AnonymizationResult:
    artifact: dict[str, Any]
    identity_payload: dict[str, Any]


def _clamp_spans_to_separators(text: str, spans: list[PIISpan]) -> list[PIISpan]:
    """Ensure no redaction span crosses page form-feed separators."""
    clamped: list[PIISpan] = []
    for span in spans:
        segment = text[span.start : span.end]
        if "\f" not in segment:
            clamped.append(span)
            continue
        # Trim before the form-feed if a span accidentally straddled a page boundary
        ff_index = segment.find("\f")
        new_end = span.start + ff_index
        while new_end > span.start and text[new_end - 1] in "\r\n ":
            new_end -= 1
        if new_end > span.start:
            clamped.append(
                PIISpan(
                    start=span.start,
                    end=new_end,
                    entity_type=span.entity_type,
                    text=text[span.start : new_end],
                    confidence=span.confidence,
                    detector=span.detector,
                    rule_name=span.rule_name,
                )
            )
    return clamped


def map_orig_to_anon_offset(offset_map: list[dict[str, Any]], orig_pos: int, *, is_end: bool = False) -> int:
    for segment in offset_map:
        o_start = segment["orig_start"]
        o_end = segment["orig_end"]
        a_start = segment["anon_start"]
        a_end = segment["anon_end"]
        if orig_pos < o_start or orig_pos > o_end:
            continue
        if segment["kind"] == "text":
            return a_start + (orig_pos - o_start)
        if orig_pos == o_start:
            return a_start
        if orig_pos == o_end:
            return a_end
        return a_end if is_end else a_start
    if offset_map and orig_pos >= offset_map[-1]["orig_end"]:
        return offset_map[-1]["anon_end"]
    return 0


def map_anon_to_orig_offset(offset_map: list[dict[str, Any]], anon_pos: int, *, is_end: bool = False) -> int:
    for segment in offset_map:
        o_start = segment["orig_start"]
        o_end = segment["orig_end"]
        a_start = segment["anon_start"]
        a_end = segment["anon_end"]
        if anon_pos < a_start or anon_pos > a_end:
            continue
        if segment["kind"] == "text":
            return o_start + (anon_pos - a_start)
        if anon_pos == a_start:
            return o_start
        if anon_pos == a_end:
            return o_end
        return o_end if is_end else o_start
    if offset_map and anon_pos >= offset_map[-1]["anon_end"]:
        return offset_map[-1]["orig_end"]
    return 0


def scan_residual_pii(text: str, *, known_identity: dict[str, Any] | None = None) -> list[str]:
    """Return categories of residual PII found in supposedly anonymized text."""
    findings: list[str] = []
    if EMAIL_REGEX.search(text):
        findings.append("EMAIL_ADDRESS")
    if LINKEDIN_REGEX.search(text):
        findings.append("LINKEDIN_URL")
    if GITHUB_REGEX.search(text):
        findings.append("GITHUB_URL")
    for match in PHONE_REGEX.finditer(text):
        if PIIDetector._is_valid_phone(match.group(0)):
            findings.append("PHONE_NUMBER")
            break
    if DOB_REGEX.search(text):
        findings.append("DATE_OF_BIRTH")

    if known_identity:
        lowered_text = text.lower()
        full_name = known_identity.get("full_name")
        if isinstance(full_name, str) and len(full_name.strip()) >= 4:
            if re.search(rf"\b{re.escape(full_name.strip())}\b", text, re.IGNORECASE):
                findings.append("CANDIDATE_NAME")
        for key, label in (("emails", "EMAIL_ADDRESS"), ("linkedin_urls", "LINKEDIN_URL"), ("github_urls", "GITHUB_URL")):
            for item in known_identity.get(key) or []:
                if isinstance(item, str) and item.strip() and item.strip().lower() in lowered_text:
                    findings.append(label)
                    break

    return sorted(set(findings))


def verify_anonymized_text(text: str, *, known_identity: dict[str, Any] | None = None, resume_id: str | None = None) -> None:
    if not isinstance(text, str) or not text.strip():
        raise PrivacyBoundaryError("anonymized text is empty or missing")
    findings = scan_residual_pii(text, known_identity=known_identity)
    # Phase 4 makes a second, independent detector pass at the external-AI boundary.
    # This catches configured institutions, address/location entities, graduation years,
    # and person names that the lightweight residual regex scan does not cover.
    try:
        residual_spans = pii_detector.detect(text, RedactionConfig.from_settings())
    except Exception as exc:
        raise PrivacyBoundaryError("PII verification is unavailable; external AI access denied") from exc
    sensitive_types = {
        "CANDIDATE_NAME", "PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "ADDRESS",
        "LINKEDIN_URL", "GITHUB_URL", "PORTFOLIO_URL", "INSTITUTION",
        "GRADUATION_YEAR", "DATE_OF_BIRTH", "DEMOGRAPHIC_PROXY",
    }
    sensitive_spans = [span for span in residual_spans if span.entity_type in sensitive_types]
    findings.extend(span.entity_type for span in sensitive_spans)
    findings = sorted(set(findings))
    if findings:
        if settings.app_env == "development":
            # Offsets and detector metadata help locate false positives without
            # printing resume text, names, addresses, or other personal content.
            logger.warning(
                "local_privacy_boundary_diagnostic resume_id=%s regex_findings=%s residual_spans=%s",
                resume_id,
                scan_residual_pii(text, known_identity=known_identity),
                [{"type": span.entity_type, "start": span.start, "end": span.end,
                  "detector": span.detector, "rule": span.rule_name,
                  "confidence": round(float(span.confidence), 3)} for span in sensitive_spans],
            )
        raise PrivacyBoundaryError(f"residual PII detected in anonymized text: {', '.join(findings)}")


class AnonymizationService:
    """Anonymizes extracted resume documents while preserving structure, offsets, and identity separation."""

    def __init__(self, detector: PIIDetector | None = None) -> None:
        self.detector = detector or pii_detector

    def anonymize_document(
        self,
        extracted_payload: dict[str, Any],
        *,
        config: RedactionConfig | None = None,
        original_filename: str | None = None,
        document_metadata: dict[str, Any] | None = None,
    ) -> AnonymizationResult:
        active_config = config or RedactionConfig.from_settings()
        original_text = extracted_payload.get("full_text")
        if not isinstance(original_text, str):
            raise ValueError("extracted document is missing full_text")

        detected = self.detector.detect(
            original_text,
            active_config,
            original_filename=original_filename,
            document_metadata=document_metadata,
        )
        spans = _clamp_spans_to_separators(original_text, detected)

        pages = extracted_payload.get("pages") or []
        sections = extracted_payload.get("sections") or []

        anon_parts: list[str] = []
        offset_map: list[dict[str, Any]] = []
        redactions: list[dict[str, Any]] = []
        counts_by_type: Counter[str] = Counter()

        identity_buckets: dict[str, list[str]] = {
            "candidate_names": [],
            "other_persons": [],
            "emails": [],
            "phones": [],
            "addresses": [],
            "linkedin_urls": [],
            "github_urls": [],
            "portfolio_urls": [],
            "institutions": [],
            "graduation_years": [],
            "dates_of_birth": [],
            "demographic_proxies": [],
        }
        bucket_map = {
            "CANDIDATE_NAME": "candidate_names",
            "PERSON": "other_persons",
            "EMAIL_ADDRESS": "emails",
            "PHONE_NUMBER": "phones",
            "ADDRESS": "addresses",
            "LINKEDIN_URL": "linkedin_urls",
            "GITHUB_URL": "github_urls",
            "PORTFOLIO_URL": "portfolio_urls",
            "INSTITUTION": "institutions",
            "GRADUATION_YEAR": "graduation_years",
            "DATE_OF_BIRTH": "dates_of_birth",
            "DEMOGRAPHIC_PROXY": "demographic_proxies",
        }

        orig_cursor = 0
        anon_cursor = 0

        for span in spans:
            if span.start > orig_cursor:
                plain = original_text[orig_cursor : span.start]
                anon_parts.append(plain)
                offset_map.append(
                    {
                        "kind": "text",
                        "orig_start": orig_cursor,
                        "orig_end": span.start,
                        "anon_start": anon_cursor,
                        "anon_end": anon_cursor + len(plain),
                    }
                )
                anon_cursor += len(plain)

            placeholder = active_config.placeholder_for(span.entity_type)
            anon_parts.append(placeholder)
            anon_end = anon_cursor + len(placeholder)
            offset_map.append(
                {
                    "kind": "redacted",
                    "entity_type": span.entity_type,
                    "placeholder": placeholder,
                    "orig_start": span.start,
                    "orig_end": span.end,
                    "anon_start": anon_cursor,
                    "anon_end": anon_end,
                }
            )

            page_number = self._page_for_offset(pages, span.start)
            section_name = self._section_for_offset(sections, span.start)
            redactions.append(
                {
                    "entity_type": span.entity_type,
                    "placeholder": placeholder,
                    "orig_start": span.start,
                    "orig_end": span.end,
                    "anon_start": anon_cursor,
                    "anon_end": anon_end,
                    "page_number": page_number,
                    "section": section_name,
                    "detector": span.detector,
                    "rule_name": span.rule_name,
                    "confidence": span.confidence,
                }
            )
            counts_by_type[span.entity_type] += 1

            bucket = bucket_map.get(span.entity_type)
            if bucket is not None:
                raw_val = span.text.strip()
                if raw_val and raw_val not in identity_buckets[bucket]:
                    identity_buckets[bucket].append(raw_val)

            anon_cursor = anon_end
            orig_cursor = span.end

        if orig_cursor < len(original_text):
            tail = original_text[orig_cursor:]
            anon_parts.append(tail)
            offset_map.append(
                {
                    "kind": "text",
                    "orig_start": orig_cursor,
                    "orig_end": len(original_text),
                    "anon_start": anon_cursor,
                    "anon_end": anon_cursor + len(tail),
                }
            )

        anon_full_text = "".join(anon_parts)
        if settings.app_env == "development":
            logger.info(
                "local_anonymization_diagnostic redaction_counts=%s residual_regex_findings=%s",
                dict(counts_by_type),
                scan_residual_pii(anon_full_text),
            )

        identity_payload: dict[str, Any] = {
            "candidate_alias": active_config.candidate_alias,
            "full_name": identity_buckets["candidate_names"][0] if identity_buckets["candidate_names"] else None,
            "name_variants": identity_buckets["candidate_names"],
            "emails": identity_buckets["emails"],
            "phones": identity_buckets["phones"],
            "addresses": identity_buckets["addresses"],
            "linkedin_urls": identity_buckets["linkedin_urls"],
            "github_urls": identity_buckets["github_urls"],
            "portfolio_urls": identity_buckets["portfolio_urls"],
            "institutions": identity_buckets["institutions"],
            "graduation_years": identity_buckets["graduation_years"],
            "dates_of_birth": identity_buckets["dates_of_birth"],
            "demographic_proxies": identity_buckets["demographic_proxies"],
            "other_persons": identity_buckets["other_persons"],
            "original_filename": original_filename,
        }

        residual_findings = scan_residual_pii(anon_full_text, known_identity=identity_payload)
        residual_ok = len(residual_findings) == 0

        anon_pages = []
        for page in pages:
            orig_start = int(page["char_start"])
            orig_end = int(page["char_end"])
            a_start = map_orig_to_anon_offset(offset_map, orig_start, is_end=False)
            a_end = map_orig_to_anon_offset(offset_map, orig_end, is_end=True)
            anon_pages.append(
                {
                    "page_number": page["page_number"],
                    "text": anon_full_text[a_start:a_end],
                    "char_start": a_start,
                    "char_end": a_end,
                    "orig_char_start": orig_start,
                    "orig_char_end": orig_end,
                    "extraction_method": page.get("extraction_method"),
                }
            )

        anon_sections = []
        for section in sections:
            orig_start = int(section["char_start"])
            orig_end = int(section["char_end"])
            a_start = map_orig_to_anon_offset(offset_map, orig_start, is_end=False)
            a_end = map_orig_to_anon_offset(offset_map, orig_end, is_end=True)
            anon_sections.append(
                {
                    "text": anon_full_text[a_start:a_end],
                    "block_type": section.get("block_type"),
                    "section": section.get("section"),
                    "paragraph_index": section.get("paragraph_index"),
                    "char_start": a_start,
                    "char_end": a_end,
                    "orig_char_start": orig_start,
                    "orig_char_end": orig_end,
                }
            )

        artifact: dict[str, Any] = {
            "anonymization_version": ANONYMIZATION_VERSION,
            "anonymization_completed": residual_ok,
            "candidate_alias": active_config.candidate_alias,
            "document_type": extracted_payload.get("document_type"),
            "page_count": extracted_payload.get("page_count"),
            "full_text": anon_full_text,
            "pages": anon_pages,
            "sections": anon_sections,
            "redactions": redactions,
            "offset_map": offset_map,
            "statistics": {
                "total_redactions": len(redactions),
                "counts_by_type": dict(counts_by_type),
                "original_char_count": len(original_text),
                "anonymized_char_count": len(anon_full_text),
                "residual_pii_check_passed": residual_ok,
                "residual_findings": residual_findings,
                "rules_applied": {
                    "mask_institutions": active_config.mask_institutions,
                    "mask_graduation_years": active_config.mask_graduation_years,
                    "mask_demographic_proxies": active_config.mask_demographic_proxies,
                },
            },
        }
        return AnonymizationResult(artifact=artifact, identity_payload=identity_payload)

    @staticmethod
    def _page_for_offset(pages: list[dict[str, Any]], offset: int) -> int | None:
        for page in pages:
            if page["char_start"] <= offset <= page["char_end"]:
                return int(page["page_number"])
        return None

    @staticmethod
    def _section_for_offset(sections: list[dict[str, Any]], offset: int) -> str | None:
        for section in sections:
            if section["char_start"] <= offset <= section["char_end"]:
                return section.get("section")
        return None


def assert_resume_anonymized_for_ai(resume: Resume, *, known_identity: dict[str, Any] | None = None) -> dict[str, Any]:
    """Enforce the strict privacy boundary before any external AI or embedding call."""
    if resume.anonymization_status != "completed" or not resume.anonymized_text_path:
        log_event(
            logger,
            logging.WARNING,
            "privacy_boundary_blocked",
            resume_id=str(resume.id),
            anonymization_status=resume.anonymization_status,
            reason="anonymization_not_completed",
        )
        raise PrivacyBoundaryError("resume anonymization has not completed; external AI access denied")

    if not storage.exists(resume.anonymized_text_path):
        log_event(
            logger,
            logging.WARNING,
            "privacy_boundary_blocked",
            resume_id=str(resume.id),
            reason="anonymized_artifact_missing",
        )
        raise PrivacyBoundaryError("anonymized resume artifact is missing; external AI access denied")

    artifact = storage.read_anonymized(resume.anonymized_text_path)
    if not artifact.get("anonymization_completed"):
        raise PrivacyBoundaryError("anonymized artifact indicates incomplete anonymization")
    stats = artifact.get("statistics") or {}
    if not stats.get("residual_pii_check_passed"):
        raise PrivacyBoundaryError("anonymized artifact failed residual PII verification")

    verify_anonymized_text(artifact.get("full_text", ""), known_identity=known_identity, resume_id=str(resume.id))
    return artifact


anonymization_service = AnonymizationService()
