from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from app.core.config import settings

ENTITY_PRIORITY: dict[str, int] = {
    "LINKEDIN_URL": 100,
    "GITHUB_URL": 100,
    "EMAIL_ADDRESS": 95,
    "DATE_OF_BIRTH": 90,
    "PHONE_NUMBER": 85,
    "PORTFOLIO_URL": 80,
    "ADDRESS": 75,
    "CANDIDATE_NAME": 70,
    "INSTITUTION": 65,
    "GRADUATION_YEAR": 60,
    "DEMOGRAPHIC_PROXY": 55,
    "PERSON": 50,
}

DEFAULT_PLACEHOLDERS: dict[str, str] = {
    "CANDIDATE_NAME": "{candidate_alias}",
    "PERSON": "[PERSON_REDACTED]",
    "EMAIL_ADDRESS": "[EMAIL_REDACTED]",
    "PHONE_NUMBER": "[PHONE_REDACTED]",
    "ADDRESS": "[ADDRESS_REDACTED]",
    "LINKEDIN_URL": "[LINKEDIN_REDACTED]",
    "GITHUB_URL": "[GITHUB_REDACTED]",
    "PORTFOLIO_URL": "[URL_REDACTED]",
    "INSTITUTION": "[INSTITUTION_REDACTED]",
    "GRADUATION_YEAR": "[YEAR_REDACTED]",
    "DATE_OF_BIRTH": "[DOB_REDACTED]",
    "DEMOGRAPHIC_PROXY": "[DEMOGRAPHIC_REDACTED]",
}

PROTECTED_TECH_TERMS: frozenset[str] = frozenset(
    {
        "python",
        "java",
        "javascript",
        "typescript",
        "go",
        "golang",
        "rust",
        "c",
        "c++",
        "c#",
        "ruby",
        "swift",
        "kotlin",
        "scala",
        "php",
        "perl",
        "r",
        "sql",
        "nosql",
        "html",
        "css",
        "sass",
        "tailwind",
        "react",
        "reactjs",
        "next.js",
        "nextjs",
        "angular",
        "vue",
        "svelte",
        "node.js",
        "nodejs",
        "express",
        "fastapi",
        "django",
        "flask",
        "spring",
        "spring boot",
        "laravel",
        "rails",
        "postgresql",
        "postgres",
        "pgvector",
        "mysql",
        "sqlite",
        "mongodb",
        "redis",
        "cassandra",
        "dynamodb",
        "elasticsearch",
        "snowflake",
        "bigquery",
        "kafka",
        "rabbitmq",
        "celery",
        "docker",
        "kubernetes",
        "helm",
        "terraform",
        "ansible",
        "jenkins",
        "github actions",
        "gitlab",
        "aws",
        "azure",
        "gcp",
        "google cloud",
        "linux",
        "unix",
        "bash",
        "powershell",
        "git",
        "rest",
        "restful",
        "graphql",
        "grpc",
        "microservices",
        "pytorch",
        "tensorflow",
        "keras",
        "scikit-learn",
        "sklearn",
        "pandas",
        "numpy",
        "scipy",
        "spacy",
        "presidio",
        "langchain",
        "llamaindex",
        "openai",
        "groq",
        "gemini",
        "openrouter",
        "pydantic",
        "sqlalchemy",
        "alembic",
        "pytest",
        "jest",
        "vitest",
        "playwright",
        "cypress",
        "vite",
        "webpack",
        "agile",
        "scrum",
        "kanban",
        "jira",
        "ci/cd",
        "oop",
        "tdd",
        "bdd",
        "llm",
        "rag",
        "nlp",
        "ocr",
        "rapidocr",
        "pymupdf",
        "api",
        "apis",
        "json",
        "yaml",
        "xml",
        "jwt",
        "oauth",
        "oauth2",
        "argon2",
        "aes",
        "aes-gcm",
        "tls",
        "ssl",
        "http",
        "https",
        "remote",
        "hybrid",
        "onsite",
        "present",
        "current",
        "currently working",
        "b.tech",
        "m.tech",
        "b.e",
        "b.sc",
        "m.sc",
        "b.s",
        "m.s",
        "b.a",
        "m.a",
        "mba",
        "phd",
        "ph.d",
        "bachelor",
        "bachelors",
        "master",
        "masters",
        "diploma",
        "senior",
        "junior",
        "lead",
        "staff",
        "principal",
        "intern",
        "engineer",
        "developer",
        "architect",
        "manager",
        "analyst",
        "scientist",
        "consultant",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
        "jan",
        "feb",
        "mar",
        "apr",
        "jun",
        "jul",
        "aug",
        "sep",
        "sept",
        "oct",
        "nov",
        "dec",
    }
)

PROTECTED_HEADINGS: frozenset[str] = frozenset(
    {
        "summary",
        "professional summary",
        "profile",
        "objective",
        "career objective",
        "experience",
        "work experience",
        "professional experience",
        "employment history",
        "education",
        "academic background",
        "skills",
        "technical skills",
        "core competencies",
        "projects",
        "key projects",
        "certifications",
        "licenses & certifications",
        "awards",
        "achievements",
        "publications",
        "languages",
        "interests",
        "references",
        "contact",
        "contact information",
        "personal details",
        "resume",
        "curriculum vitae",
        "cv",
        "email",
        "e-mail",
        "phone",
        "mobile",
        "telephone",
        "address",
        "linkedin",
        "github",
        "portfolio",
        "website",
        "dob",
        "nationality",
        "gender",
    }
)

ALLOWLISTED_TECH_DOMAINS: tuple[str, ...] = (
    "python.org",
    "docs.python.org",
    "reactjs.org",
    "react.dev",
    "fastapi.tiangolo.com",
    "postgresql.org",
    "kubernetes.io",
    "docker.com",
    "aws.amazon.com",
    "cloud.google.com",
    "azure.microsoft.com",
    "arxiv.org",
    "pypi.org",
    "npmjs.com",
)

EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
LINKEDIN_REGEX = re.compile(
    r"(?:https?://)?(?:[a-z]{2,3}\.|www\.)?linkedin\.com/(?:in|pub|profile)/[A-Za-z0-9\-_%]+/?",
    re.IGNORECASE,
)
GITHUB_REGEX = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9](?:[A-Za-z0-9\-]){0,38}(?:/[A-Za-z0-9\-_.]+)?/?",
    re.IGNORECASE,
)
LABELED_PORTFOLIO_REGEX = re.compile(
    r"(?:Portfolio|Website|Personal\s+(?:Site|Website)|Blog|Homepage)\s*[:\-]\s*(https?://[^\s,;)\]]+|(?:www\.)?[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+(?:/[^\s,;)\]]*)?)",
    re.IGNORECASE,
)
GENERAL_URL_REGEX = re.compile(
    r"(?:https?://[^\s,;)\]]+|\bwww\.[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+(?:/[^\s,;)\]]*)?)",
    re.IGNORECASE,
)
LABELED_PHONE_REGEX = re.compile(
    r"(?:Phone|Mobile|Mob|Tel|Telephone|Cell|Contact(?:\s+No\.?)?|Ph)\s*[:\-]?\s*(\+?[\d][\d\s\-().]{7,18}\d)",
    re.IGNORECASE,
)
PHONE_REGEX = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.\-]?\(?\d{2,5}\)?[\s.\-]?\d{3,5}[\s.\-]?\d{3,5}|\(\d{3}\)[\s.\-]?\d{3}[\s.\-]?\d{4}|\b\d{3}[\s.\-]\d{3}[\s.\-]\d{4}\b|\b[6-9]\d{9}\b|\b\d{5}[\s.\-]\d{5}\b)(?!\d)"
)
DOB_REGEX = re.compile(
    r"(?:DOB|D\.O\.B\.|Date\s+of\s+Birth|Birth\s*Date|Born(?:\s+on)?)\s*[:\-]?\s*([A-Za-z0-9,\-/.\s]{4,28}?\d{2,4})(?=\s*(?:$|\n|\||;))",
    re.IGNORECASE,
)
LABELED_ADDRESS_REGEX = re.compile(
    r"(?:Address|Street\s+Address|Residence|Home\s+Address|Mailing\s+Address)\s*[:\-]\s*([^\n]+)",
    re.IGNORECASE,
)
STREET_ADDRESS_REGEX = re.compile(
    r"\b\d{1,5}\s+(?:[A-Za-z0-9.\-]+\s+){1,4}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Parkway|Pkwy|Circle|Cir|Place|Pl|Terrace|Ter|Trail|Trl|Square|Sq|Plaza|Loop|Crescent|Cres|Alley|Walk|Row|Nagar|Colony|Sector|Phase|Layout)\.?(?:[,\s]+(?:Apt|Apartment|Suite|Ste|Unit|Floor|#)\s*[A-Za-z0-9\-]+)?(?:[,\s]+[A-Za-z .\-]+(?:,\s*[A-Z]{2}\s*\d{5}(?:-\d{4})?|[-,\s]+\d{5,6})?)?\b",
    re.IGNORECASE,
)
CITY_POSTAL_REGEX = re.compile(
    r"\b[A-Z][a-zA-Z.\-]+(?:\s+[A-Z][a-zA-Z.\-]+){0,2},\s*(?:[A-Z]{2}\s+\d{5}(?:-\d{4})?|[A-Za-z ]{2,25}[-,\s]+\d{6})\b"
)
EXPLICIT_GRAD_YEAR_REGEX = re.compile(
    r"(?:Class\s+of|Graduated(?:\s+(?:from\s+[^\n,]+?\s+)?in)?|Graduation(?:\s+(?:Year|Date))?\s*[:\-]?|Expected\s+Graduation\s*[:\-]?|Passed\s+out\s+in)\s*(?:[A-Za-z]+\s+)?((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
EDUCATION_DEGREE_LINE_REGEX = re.compile(
    r"\b(?:B\.?Tech|M\.?Tech|B\.?E\.?|M\.?E\.?|B\.?Sc\.?|M\.?Sc\.?|B\.?S\.?|M\.?S\.?|B\.?A\.?|M\.?A\.?|MBA|Ph\.?D\.?|Bachelor(?:'s)?|Master(?:'s)?|Associate|Diploma|Degree|GPA|CGPA|Graduated|University|College|Institute)\b",
    re.IGNORECASE,
)
YEAR_REGEX = re.compile(r"\b((?:19|20)\d{2})\b")
INSTITUTION_OF_REGEX = re.compile(
    r"\b(?:University|College|Institute|School|Academy|Polytechnic)\s+of\s+[A-Z][A-Za-z&.\-]+(?:\s+[A-Z][A-Za-z&.\-]+){0,4}\b"
)
INSTITUTION_SUFFIX_REGEX = re.compile(
    r"\b(?:(?:(?!(?:From|At|In|By|To|And|Or|The|Graduated|Studied|Earned|Completed|With|For)\b)[A-Z][A-Za-z&.\-]+)\s+){1,5}(?:University|College|Institute\s+of\s+Technology|Institute\s+of\s+Management|Institute\s+of\s+Science|Polytechnic|State\s+University|Community\s+College)\b"
)
INSTITUTION_ACRONYM_REGEX = re.compile(
    r"\b(?:IIT|NIT|IIIT|IIM|BITS|MIT|NITK)\s+[A-Z][A-Za-z\-]+(?:\s+[A-Z][A-Za-z\-]+)?\b"
)
DEMOGRAPHIC_LABELED_REGEX = re.compile(
    r"(?:^|[\n|;])\s*(?:Gender|Sex|Marital\s+Status|Nationality|Citizenship|Religion|Ethnicity|Race|Age|Visa\s+Status|Father(?:'s)?\s+Name|Mother(?:'s)?\s+Name)\s*[:\-]\s*([^\n|;]+)",
    re.IGNORECASE,
)
NAME_LABELED_REGEX = re.compile(
    r"(?:^|\n)\s*(?:Name|Candidate\s+Name|Full\s+Name)\s*[:\-]\s*([A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){1,3})\b"
)


def _split_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class RedactionConfig(BaseModel):
    mask_institutions: bool = True
    mask_graduation_years: bool = True
    mask_demographic_proxies: bool = True
    custom_institution_names: list[str] = Field(default_factory=list)
    custom_demographic_terms: list[str] = Field(default_factory=list)
    candidate_alias: str = Field(default="CANDIDATE_001", min_length=3, max_length=64)
    min_presidio_score: float = Field(default=0.45, ge=0.0, le=1.0)

    @classmethod
    def from_settings(cls, candidate_alias: str = "CANDIDATE_001") -> "RedactionConfig":
        return cls(
            mask_institutions=settings.pii_mask_institutions,
            mask_graduation_years=settings.pii_mask_graduation_years,
            mask_demographic_proxies=settings.pii_mask_demographic_proxies,
            custom_institution_names=_split_csv(settings.pii_institution_names),
            custom_demographic_terms=_split_csv(settings.pii_demographic_terms),
            candidate_alias=candidate_alias,
        )

    def placeholder_for(self, entity_type: str) -> str:
        template = DEFAULT_PLACEHOLDERS.get(entity_type, f"[{entity_type}_REDACTED]")
        return template.format(candidate_alias=self.candidate_alias)


@dataclass(frozen=True)
class RegexRule:
    name: str
    entity_type: str
    pattern: re.Pattern[str]
    group: int = 0
    confidence: float = 0.9


def build_regex_rules(config: RedactionConfig) -> list[RegexRule]:
    rules: list[RegexRule] = [
        RegexRule("linkedin_url", "LINKEDIN_URL", LINKEDIN_REGEX, confidence=0.98),
        RegexRule("github_url", "GITHUB_URL", GITHUB_REGEX, confidence=0.98),
        RegexRule("email_address", "EMAIL_ADDRESS", EMAIL_REGEX, confidence=0.98),
        RegexRule("labeled_portfolio_url", "PORTFOLIO_URL", LABELED_PORTFOLIO_REGEX, group=1, confidence=0.95),
        RegexRule("general_url", "PORTFOLIO_URL", GENERAL_URL_REGEX, confidence=0.85),
        RegexRule("date_of_birth", "DATE_OF_BIRTH", DOB_REGEX, group=1, confidence=0.95),
        RegexRule("labeled_phone", "PHONE_NUMBER", LABELED_PHONE_REGEX, group=1, confidence=0.95),
        RegexRule("phone_number", "PHONE_NUMBER", PHONE_REGEX, confidence=0.88),
        RegexRule("labeled_address", "ADDRESS", LABELED_ADDRESS_REGEX, group=1, confidence=0.92),
        RegexRule("street_address", "ADDRESS", STREET_ADDRESS_REGEX, confidence=0.9),
        RegexRule("city_postal_address", "ADDRESS", CITY_POSTAL_REGEX, confidence=0.88),
        RegexRule("labeled_name", "CANDIDATE_NAME", NAME_LABELED_REGEX, group=1, confidence=0.95),
    ]

    if config.mask_institutions:
        for index, institution in enumerate(config.custom_institution_names):
            escaped = re.escape(institution)
            rules.append(
                RegexRule(
                    f"custom_institution_{index}",
                    "INSTITUTION",
                    re.compile(rf"\b{escaped}\b", re.IGNORECASE),
                    confidence=0.96,
                )
            )
        rules.extend(
            [
                RegexRule("institution_of", "INSTITUTION", INSTITUTION_OF_REGEX, confidence=0.88),
                RegexRule("institution_suffix", "INSTITUTION", INSTITUTION_SUFFIX_REGEX, confidence=0.88),
                RegexRule("institution_acronym", "INSTITUTION", INSTITUTION_ACRONYM_REGEX, confidence=0.88),
            ]
        )

    if config.mask_graduation_years:
        rules.append(
            RegexRule("explicit_graduation_year", "GRADUATION_YEAR", EXPLICIT_GRAD_YEAR_REGEX, group=1, confidence=0.94)
        )

    if config.mask_demographic_proxies:
        rules.append(
            RegexRule("labeled_demographic_proxy", "DEMOGRAPHIC_PROXY", DEMOGRAPHIC_LABELED_REGEX, group=1, confidence=0.92)
        )
        for index, term in enumerate(config.custom_demographic_terms):
            escaped = re.escape(term)
            rules.append(
                RegexRule(
                    f"custom_demographic_{index}",
                    "DEMOGRAPHIC_PROXY",
                    re.compile(rf"\b{escaped}\b", re.IGNORECASE),
                    confidence=0.92,
                )
            )

    return rules


def is_protected_text(value: str) -> bool:
    normalized = " ".join(value.strip().lower().split())
    if not normalized:
        return True
    if normalized in PROTECTED_TECH_TERMS or normalized in PROTECTED_HEADINGS:
        return True
    # Single short uppercase acronyms like SQL, AWS, API, GCP, CSS, HTML
    if value.strip().isupper() and len(value.strip()) <= 5 and normalized in PROTECTED_TECH_TERMS:
        return True
    return False
