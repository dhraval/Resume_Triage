from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider

from app.services.anonymization.redaction_rules import (
    ALLOWLISTED_TECH_DOMAINS,
    EDUCATION_DEGREE_LINE_REGEX,
    ENTITY_PRIORITY,
    PROTECTED_HEADINGS,
    PROTECTED_TECH_TERMS,
    YEAR_REGEX,
    RedactionConfig,
    build_regex_rules,
    is_protected_text,
)

logger = logging.getLogger(__name__)

NON_NAME_FILENAME_TOKENS: frozenset[str] = frozenset(
    {
        "resume",
        "curriculum",
        "vitae",
        "cv",
        "pdf",
        "docx",
        "doc",
        "final",
        "updated",
        "latest",
        "new",
        "draft",
        "copy",
        "version",
        "original",
        "candidate",
        "profile",
        "application",
        "cover",
        "letter",
        "gmail",
        "yahoo",
        "outlook",
        "hotmail",
        "proton",
        "icloud",
        "example",
        "mailinator",
    }
)

ROLE_WORDS_IN_HEADER: frozenset[str] = frozenset(
    {
        "engineer",
        "developer",
        "architect",
        "manager",
        "analyst",
        "scientist",
        "consultant",
        "director",
        "lead",
        "specialist",
        "administrator",
        "designer",
        "intern",
        "associate",
        "officer",
        "coordinator",
        "python",
        "backend",
        "frontend",
        "fullstack",
        "full-stack",
        "software",
        "data",
        "cloud",
        "devops",
        "senior",
        "junior",
        "staff",
        "principal",
    }
)

EDUCATION_SECTION_HEADERS: frozenset[str] = frozenset(
    {
        "education",
        "academic background",
        "academic qualifications",
        "educational qualifications",
        "education & certifications",
        "education and training",
    }
)

ADDRESS_CUE_REGEX = re.compile(
    r"\b(?:address|location|residence|city|state|country|zip|postal|pin|street|st\.|road|rd\.|ave|avenue|blvd|lane|drive)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PIISpan:
    start: int
    end: int
    entity_type: str
    text: str
    confidence: float
    detector: str
    rule_name: str


@lru_cache(maxsize=1)
def get_presidio_analyzer() -> AnalyzerEngine:
    configuration = {
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
        "ner_model_configuration": {
            "labels_to_ignore": [
                "CARDINAL",
                "ORDINAL",
                "QUANTITY",
                "PERCENT",
                "MONEY",
                "WORK_OF_ART",
                "EVENT",
                "LAW",
                "PRODUCT",
                "LANGUAGE",
            ]
        },
    }
    provider = NlpEngineProvider(nlp_configuration=configuration)
    nlp_engine = provider.create_engine()
    return AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=["en"])


class PIIDetector:
    """Detects PII and configurable bias proxies using Microsoft Presidio and custom regex rules."""

    def __init__(self, analyzer: AnalyzerEngine | None = None) -> None:
        self._analyzer = analyzer

    @property
    def analyzer(self) -> AnalyzerEngine:
        if self._analyzer is None:
            self._analyzer = get_presidio_analyzer()
        return self._analyzer

    def detect(
        self,
        text: str,
        config: RedactionConfig | None = None,
        *,
        original_filename: str | None = None,
        document_metadata: dict[str, Any] | None = None,
    ) -> list[PIISpan]:
        if not text:
            return []
        active_config = config or RedactionConfig.from_settings()
        candidates: list[PIISpan] = []

        line_bounds = self._line_bounds(text)
        header_end_offset = line_bounds[min(11, len(line_bounds) - 1)][1] if line_bounds else len(text)

        # 1. Regex-based detection
        for rule in build_regex_rules(active_config):
            for match in rule.pattern.finditer(text):
                start, end = match.span(rule.group)
                if start < 0 or end <= start:
                    continue
                matched = text[start:end]
                if rule.entity_type == "PORTFOLIO_URL":
                    cleaned_end = self._trim_trailing_url_punctuation(text, start, end)
                    end = cleaned_end
                    matched = text[start:end]
                    if rule.name == "general_url" and self._is_allowlisted_url(matched):
                        continue
                if rule.entity_type == "PHONE_NUMBER" and not self._is_valid_phone(matched):
                    continue
                if rule.entity_type in {"CANDIDATE_NAME", "INSTITUTION"} and is_protected_text(matched):
                    continue
                candidates.append(
                    PIISpan(
                        start=start,
                        end=end,
                        entity_type=rule.entity_type,
                        text=matched,
                        confidence=rule.confidence,
                        detector="regex",
                        rule_name=rule.name,
                    )
                )

        # 2. Context-aware Education section detection (graduation years + well-known acronyms)
        if active_config.mask_graduation_years or active_config.mask_institutions:
            candidates.extend(self._detect_education_context(text, line_bounds, active_config))

        # 3. Microsoft Presidio NER detection
        presidio_entities = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "URL", "LOCATION"]
        if active_config.mask_demographic_proxies:
            presidio_entities.append("NRP")

        presidio_results = self.analyzer.analyze(
            text=text,
            language="en",
            entities=presidio_entities,
        )
        for result in presidio_results:
            if result.score < active_config.min_presidio_score:
                continue
            matched = text[result.start : result.end]
            if is_protected_text(matched):
                continue
            mapped_type = self._map_presidio_entity(
                result.entity_type,
                matched,
                result.start,
                result.end,
                header_end_offset,
                text,
            )
            if mapped_type is None:
                continue
            if mapped_type == "PHONE_NUMBER" and not self._is_valid_phone(matched):
                continue
            if mapped_type == "PORTFOLIO_URL" and self._is_allowlisted_url(matched):
                continue
            candidates.append(
                PIISpan(
                    start=result.start,
                    end=result.end,
                    entity_type=mapped_type,
                    text=matched,
                    confidence=round(float(result.score), 3),
                    detector="presidio",
                    rule_name=f"presidio_{result.entity_type.lower()}",
                )
            )

        # 4. Header candidate name heuristic + cross-reference propagation
        header_name = self._detect_header_name(text, line_bounds)
        if header_name is not None:
            candidates.append(header_name)

        primary_name = self._choose_primary_candidate_name(candidates, header_end_offset)
        hint_tokens = self._collect_identity_hints(
            candidates,
            primary_name=primary_name,
            original_filename=original_filename,
            document_metadata=document_metadata,
        )
        if primary_name:
            candidates.extend(self._propagate_name_matches(text, primary_name, "candidate_name_propagation"))
        for hint_phrase in hint_tokens:
            candidates.extend(self._propagate_name_matches(text, hint_phrase, "identity_hint_propagation"))

        # Promote top-of-resume PERSON matching primary_name to CANDIDATE_NAME
        promoted: list[PIISpan] = []
        primary_norm = primary_name.lower() if primary_name else None
        for span in candidates:
            if span.entity_type == "PERSON" and primary_norm and span.text.strip().lower() == primary_norm:
                promoted.append(
                    PIISpan(
                        start=span.start,
                        end=span.end,
                        entity_type="CANDIDATE_NAME",
                        text=span.text,
                        confidence=max(span.confidence, 0.9),
                        detector=span.detector,
                        rule_name=span.rule_name,
                    )
                )
            else:
                promoted.append(span)

        return self._resolve_overlaps(promoted)

    @staticmethod
    def _line_bounds(text: str) -> list[tuple[int, int, str]]:
        bounds: list[tuple[int, int, str]] = []
        offset = 0
        for line in text.splitlines(keepends=True):
            stripped = line.rstrip("\r\n")
            bounds.append((offset, offset + len(stripped), stripped))
            offset += len(line)
        return bounds

    @staticmethod
    def _trim_trailing_url_punctuation(text: str, start: int, end: int) -> int:
        while end > start and text[end - 1] in ".,;:)]}>'\"":
            end -= 1
        return end

    @staticmethod
    def _is_allowlisted_url(value: str) -> bool:
        lower = value.lower()
        return any(domain in lower for domain in ALLOWLISTED_TECH_DOMAINS)

    @staticmethod
    def _is_valid_phone(value: str) -> bool:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 7 or len(digits) > 15:
            return False
        # Avoid matching employment year ranges like "2019-2023" or "2020 - 2024"
        if re.fullmatch(r"\s*(?:19|20)\d{2}\s*[-–—/]\s*(?:19|20)\d{2}\s*", value):
            return False
        if len(digits) == 8 and digits[:2] in {"19", "20"} and digits[4:6] in {"19", "20"}:
            return False
        return True

    def _map_presidio_entity(
        self,
        entity_type: str,
        matched: str,
        start: int,
        end: int,
        header_end_offset: int,
        full_text: str,
    ) -> str | None:
        if entity_type == "PERSON":
            # Reject single common tech/month tokens, field labels followed by ':', or numbers
            cleaned = matched.strip()
            if len(cleaned) < 3 or any(ch.isdigit() for ch in cleaned):
                return None
            if end < len(full_text) and full_text[end : end + 2].lstrip().startswith(":"):
                return None
            if any(word.lower() in ROLE_WORDS_IN_HEADER for word in cleaned.split()):
                return None
            if start <= header_end_offset:
                return "CANDIDATE_NAME"
            return "PERSON"
        if entity_type == "EMAIL_ADDRESS":
            return "EMAIL_ADDRESS"
        if entity_type == "PHONE_NUMBER":
            return "PHONE_NUMBER"
        if entity_type == "URL":
            lower = matched.lower()
            if "linkedin.com" in lower:
                return "LINKEDIN_URL"
            if "github.com" in lower:
                return "GITHUB_URL"
            return "PORTFOLIO_URL"
        if entity_type == "LOCATION":
            line_start = full_text.rfind("\n", 0, start) + 1
            line_end = full_text.find("\n", start)
            if line_end == -1:
                line_end = len(full_text)
            line_text = full_text[line_start:line_end]
            # A location-like token near the top of a resume is not enough to
            # classify it as an address: skill sections often contain place names
            # (for example product/technology names recognized by spaCy). Require
            # an address cue on the same line. Explicit city/postal patterns are
            # handled independently by the regex rules.
            if ADDRESS_CUE_REGEX.search(line_text):
                if len(matched.strip()) >= 3 and not is_protected_text(matched):
                    return "ADDRESS"
            return None
        if entity_type == "NRP":
            if len(matched.strip()) >= 3 and not is_protected_text(matched):
                return "DEMOGRAPHIC_PROXY"
            return None
        return None

    def _detect_education_context(
        self,
        text: str,
        line_bounds: list[tuple[int, int, str]],
        config: RedactionConfig,
    ) -> list[PIISpan]:
        spans: list[PIISpan] = []
        in_education_section = False
        standalone_acronyms = re.compile(r"\b(?:MIT|IIT|NIT|IIM|BITS|Stanford|Harvard|Oxford|Cambridge)\b")

        for line_start, _line_end, line in line_bounds:
            normalized_heading = re.sub(r"[:\-_]+$", "", line.strip().lower()).strip()
            if normalized_heading in EDUCATION_SECTION_HEADERS:
                in_education_section = True
                continue
            if normalized_heading in PROTECTED_HEADINGS and normalized_heading not in EDUCATION_SECTION_HEADERS:
                in_education_section = False
                continue

            is_edu_line = in_education_section or bool(EDUCATION_DEGREE_LINE_REGEX.search(line))
            if not is_edu_line:
                continue

            if config.mask_graduation_years:
                for match in YEAR_REGEX.finditer(line):
                    year_start = line_start + match.start(1)
                    year_end = line_start + match.end(1)
                    spans.append(
                        PIISpan(
                            start=year_start,
                            end=year_end,
                            entity_type="GRADUATION_YEAR",
                            text=match.group(1),
                            confidence=0.9,
                            detector="regex",
                            rule_name="education_section_year",
                        )
                    )

            if config.mask_institutions:
                for match in standalone_acronyms.finditer(line):
                    inst_start = line_start + match.start()
                    inst_end = line_start + match.end()
                    spans.append(
                        PIISpan(
                            start=inst_start,
                            end=inst_end,
                            entity_type="INSTITUTION",
                            text=match.group(0),
                            confidence=0.88,
                            detector="regex",
                            rule_name="education_section_institution",
                        )
                    )
        return spans

    def _detect_header_name(self, text: str, line_bounds: list[tuple[int, int, str]]) -> PIISpan | None:
        name_pattern = re.compile(r"^[A-Za-z][A-Za-z.'\-]{1,24}(?:\s+[A-Za-z][A-Za-z.'\-]{1,24}){1,3}$")
        checked_non_empty = 0
        for line_start, line_end, line in line_bounds:
            stripped = line.strip()
            if not stripped:
                continue
            checked_non_empty += 1
            if checked_non_empty > 4:
                break
            if any(ch in stripped for ch in ("@", "|", "/", ":", "http", "www.")) or any(ch.isdigit() for ch in stripped):
                continue
            if is_protected_text(stripped):
                continue
            words = stripped.split()
            if any(w.lower().strip(".,") in ROLE_WORDS_IN_HEADER or w.lower().strip(".,") in PROTECTED_HEADINGS for w in words):
                continue
            if name_pattern.match(stripped) and all(w[0].isupper() for w in words if w):
                lead_ws = len(line) - len(line.lstrip())
                start = line_start + lead_ws
                end = start + len(stripped)
                return PIISpan(
                    start=start,
                    end=end,
                    entity_type="CANDIDATE_NAME",
                    text=text[start:end],
                    confidence=0.92,
                    detector="heuristic",
                    rule_name="resume_header_name",
                )
        return None

    @staticmethod
    def _choose_primary_candidate_name(spans: list[PIISpan], header_end_offset: int) -> str | None:
        candidate_spans = [
            s for s in spans if s.entity_type in {"CANDIDATE_NAME", "PERSON"} and s.start <= header_end_offset
        ]
        if not candidate_spans:
            return None
        candidate_spans.sort(
            key=lambda s: (
                1 if s.entity_type == "CANDIDATE_NAME" else 0,
                s.confidence,
                -s.start,
            ),
            reverse=True,
        )
        best = candidate_spans[0].text.strip()
        return best if len(best) >= 3 else None

    @staticmethod
    def _collect_identity_hints(
        spans: list[PIISpan],
        *,
        primary_name: str | None,
        original_filename: str | None,
        document_metadata: dict[str, Any] | None,
    ) -> list[str]:
        hints: set[str] = set()
        if document_metadata:
            for key in ("author", "creator", "title"):
                val = document_metadata.get(key)
                if isinstance(val, str):
                    cleaned = val.strip()
                    if 4 <= len(cleaned) <= 60 and not is_protected_text(cleaned) and " " in cleaned:
                        hints.add(cleaned)

        if original_filename:
            stem = Path(original_filename).stem
            tokens = [
                tok
                for tok in re.split(r"[_\-\s.]+", stem)
                if len(tok) >= 3 and tok.isalpha() and tok.lower() not in NON_NAME_FILENAME_TOKENS and not is_protected_text(tok)
            ]
            if len(tokens) >= 2:
                hints.add(" ".join(tokens[:2]))
                hints.add(" ".join(tokens[:3]))

        for span in spans:
            if span.entity_type == "EMAIL_ADDRESS" and "@" in span.text:
                local = span.text.split("@", 1)[0]
                tokens = [
                    tok
                    for tok in re.split(r"[._\-]+", local)
                    if len(tok) >= 3 and tok.isalpha() and tok.lower() not in NON_NAME_FILENAME_TOKENS and not is_protected_text(tok)
                ]
                if len(tokens) >= 2:
                    hints.add(" ".join(tokens[:2]))

        if primary_name:
            hints.discard(primary_name)
        return sorted(hints)

    @staticmethod
    def _propagate_name_matches(text: str, phrase: str, rule_name: str) -> list[PIISpan]:
        cleaned = " ".join(phrase.strip().split())
        if len(cleaned) < 4 or is_protected_text(cleaned):
            return []
        pattern = re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE)
        matches: list[PIISpan] = []
        for match in pattern.finditer(text):
            matches.append(
                PIISpan(
                    start=match.start(),
                    end=match.end(),
                    entity_type="CANDIDATE_NAME",
                    text=match.group(0),
                    confidence=0.92,
                    detector="heuristic",
                    rule_name=rule_name,
                )
            )
        return matches

    @staticmethod
    def _resolve_overlaps(spans: list[PIISpan]) -> list[PIISpan]:
        if not spans:
            return []
        ranked = sorted(
            spans,
            key=lambda s: (
                ENTITY_PRIORITY.get(s.entity_type, 10),
                s.end - s.start,
                s.confidence,
                -s.start,
            ),
            reverse=True,
        )
        kept: list[PIISpan] = []
        for candidate in ranked:
            if any(not (candidate.end <= existing.start or candidate.start >= existing.end) for existing in kept):
                continue
            kept.append(candidate)
        kept.sort(key=lambda s: (s.start, s.end))
        return kept


pii_detector = PIIDetector()
