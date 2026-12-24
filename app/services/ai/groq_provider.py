import json
import hashlib
import logging
import time

from groq import APIConnectionError, APIStatusError, APITimeoutError, InternalServerError, RateLimitError, Groq

from app.core.config import settings

logger = logging.getLogger(__name__)

class ProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False, retry_after: float | None = None, code: str = "provider_error"):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after
        self.code = code


class GroqProvider:
    def __init__(self, client=None):
        if client is None:
            key = settings.groq_api_key.get_secret_value() if settings.groq_api_key else ""
            if not key:
                raise ProviderError("GROQ_API_KEY is not configured", code="missing_api_key")
            client = Groq(api_key=key, base_url=settings.groq_api_base_url, timeout=settings.groq_timeout, max_retries=0)
        self.client = client

    def complete_json(self, *, system: str, user: str, operation: str) -> dict:
        started = time.monotonic()
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        response_schema = _resume_extraction_schema()
        if settings.app_env == "development":
            schema_bytes = json.dumps(response_schema, sort_keys=True, separators=(",", ":")).encode()
            logger.info(
                "local_groq_request_diagnostic operation=%s model=%s response_format=json_schema strict=true system_chars=%d user_chars=%d schema_bytes=%d schema_sha256=%s top_level_required=%s fact_value_field_count=%d",
                operation, settings.groq_model, len(system), len(user), len(schema_bytes),
                hashlib.sha256(schema_bytes).hexdigest(), response_schema.get("required", []),
                len(response_schema["properties"]["facts"]["items"]["properties"]["value"]["anyOf"]),
            )
        try:
            response = self.client.chat.completions.create(
                model=settings.groq_model,
                messages=messages,
                response_format={"type": "json_schema", "json_schema": {
                    "name": "resume_chunk_extraction",
                    "strict": True,
                    "schema": response_schema,
                }},
                temperature=0,
                reasoning_effort="low",
                max_completion_tokens=4096,
            )
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as exc:
                code = "rate_limit" if isinstance(exc, RateLimitError) else "provider_unavailable"
                logger.warning(
                    "Groq request failed: operation=%s model=%s error_code=%s error_type=%s",
                    operation, settings.groq_model, code, type(exc).__name__,
                )
                raise ProviderError(f"Groq request failed ({code})", retryable=True, retry_after=_retry_after(exc), code=code) from exc
        except APIStatusError as exc:
            body = getattr(exc, "body", None)
            details = body.get("error", body) if isinstance(body, dict) else {}
            details = details if isinstance(details, dict) else {}
            recovered = _recover_resume_fact_output(details, operation=operation)
            if recovered is not None:
                logger.warning(
                    "Groq resume response normalized: operation=%s model=%s recovered_fact_count=%d provider_code=%s",
                    operation, settings.groq_model, len(recovered["facts"]), details.get("code"),
                )
                return {
                    "data": recovered,
                    "model": settings.groq_model,
                    "input_tokens": None,
                    "output_tokens": None,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                }
            if settings.app_env == "development":
                failed_generation = details.get("failed_generation")
                logger.error(
                    "local_groq_rejection_diagnostic operation=%s model=%s status=%d error_code=%s provider_message=%s failed_generation_chars=%s response_format=json_schema strict=true",
                    operation, settings.groq_model, exc.status_code, details.get("code"),
                    str(details.get("message", ""))[:300],
                    len(failed_generation) if isinstance(failed_generation, str) else "unavailable",
                )
            self._raise_status_error(exc, operation, details)
        except Exception as exc:
            logger.exception(
                "Unexpected Groq client error: operation=%s model=%s error_type=%s",
                operation, settings.groq_model, type(exc).__name__,
            )
            raise ProviderError(f"Groq request failed ({type(exc).__name__})", code="provider_error") from exc
        content = response.choices[0].message.content or ""
        try:
            result = json.loads(content)
        except (ValueError, TypeError) as exc:
            raise ProviderError("Groq returned malformed JSON", retryable=True, code="invalid_json") from exc
        if not isinstance(result, dict):
            raise ProviderError("Groq response must be a JSON object", retryable=True, code="invalid_json")
        usage = getattr(response, "usage", None)
        return {"data": result, "model": settings.groq_model,
                "input_tokens": getattr(usage, "prompt_tokens", None),
                "output_tokens": getattr(usage, "completion_tokens", None),
                "latency_ms": int((time.monotonic() - started) * 1000)}

    @staticmethod
    def _raise_status_error(exc: APIStatusError, operation: str, details: dict) -> None:
        retryable = exc.status_code >= 500 or exc.status_code == 429
        code = f"http_{exc.status_code}"
        # Do not log the request, resume text, generated content, headers, or API key.
        message = details.get("message")
        if not isinstance(message, str):
            message = "provider returned no error message"
        logger.error(
            "Groq request rejected: operation=%s model=%s http_status=%s error_code=%s error_type=%s message=%s",
            operation, settings.groq_model, exc.status_code,
            details.get("code", code), details.get("type", type(exc).__name__), message[:500],
        )
        # Groq may include generated resume-derived text in its error body. Suppress
        # exception chaining so Celery tracebacks cannot print that payload.
        raise ProviderError(f"Groq request failed ({code})", retryable=retryable, retry_after=_retry_after(exc), code=code) from None


def _retry_after(exc) -> float | None:
    headers = getattr(exc, "response", None)
    headers = getattr(headers, "headers", {}) or {}
    try:
        return max(0.0, float(headers.get("retry-after")))
    except (TypeError, ValueError):
        return None


def _recover_resume_fact_output(details: dict, *, operation: str) -> dict | None:
    """Normalize recoverable Groq resume output while discarding unsupported claims.

    Groq includes the rejected candidate in failed_generation for this 400. It is
    handled in memory only, never logged, and still passes the caller's Pydantic,
    evidence, and privacy checks before anything is persisted.
    """
    if operation != "resume_profile" or details.get("code") != "json_validate_failed":
        return None
    generated = details.get("failed_generation")
    if not isinstance(generated, str):
        return None
    try:
        parsed = json.loads(generated)
    except (ValueError, TypeError):
        return None
    if isinstance(parsed, list):
        if not all(isinstance(item, dict) for item in parsed):
            return None
        return {"professional_summary": None, "current_job_title": None,
                "career_domain": None, "facts": _bound_fact_evidence(parsed)}
    if isinstance(parsed, dict) and isinstance(parsed.get("facts"), list):
        if not all(isinstance(item, dict) for item in parsed["facts"]):
            return None
        return {
            "professional_summary": parsed.get("professional_summary"),
            "current_job_title": parsed.get("current_job_title"),
            "career_domain": parsed.get("career_domain"),
            "facts": _bound_fact_evidence(parsed["facts"]),
        }
    return None


def _bound_fact_evidence(facts: list[dict], max_chars: int = 2000) -> list[dict]:
    """Keep evidence within the application schema; source validation still follows."""
    bounded = []
    for fact in facts:
        item = dict(fact)
        evidence = item.get("evidence")
        if not isinstance(evidence, dict) or not isinstance(evidence.get("text"), str) or not evidence["text"].strip():
            continue
        evidence = dict(evidence)
        evidence["text"] = evidence["text"][:max_chars]
        item["evidence"] = evidence
        bounded.append(item)
    return bounded


def _resume_extraction_schema() -> dict:
    nullable_string = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    employment_properties = {
        "job_title": nullable_string, "company_name": nullable_string,
        "start_date": nullable_string, "end_date": nullable_string,
        "is_current": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "responsibilities": {"type": "array", "items": {"type": "string"}},
        "technologies_used": {"type": "array", "items": {"type": "string"}},
    }
    general_properties = {
        "name": nullable_string, "value": nullable_string, "text": nullable_string,
        "category": nullable_string, "proficiency": nullable_string,
        "institution": nullable_string, "degree": nullable_string,
        "field_of_study": nullable_string, "certification_name": nullable_string,
        "issuer": nullable_string, "project_name": nullable_string,
        "description": nullable_string, "date": nullable_string, "url": nullable_string,
    }

    def object_value(properties: dict) -> dict:
        return {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}

    return {
        "type": "object",
        "properties": {
            "professional_summary": nullable_string,
            "current_job_title": nullable_string,
            "career_domain": nullable_string,
            "facts": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["skill", "employment", "education", "certification", "project", "award", "publication", "achievement", "activity", "summary", "current_job_title", "career_domain"]},
                    "value": {"anyOf": [object_value(general_properties), object_value(employment_properties)]},
                    "evidence": {"type": "object", "properties": {
                        "text": {"type": "string", "maxLength": 2000}, "chunk_id": nullable_string,
                    }, "required": ["text", "chunk_id"], "additionalProperties": False},
                }, "required": ["kind", "value", "evidence"], "additionalProperties": False,
            }},
        },
        "required": ["professional_summary", "current_job_title", "career_domain", "facts"],
        "additionalProperties": False,
    }
