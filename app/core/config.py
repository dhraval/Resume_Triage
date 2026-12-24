from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Resume Triage API"
    app_env: str = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    secret_key: SecretStr = SecretStr("development-only-change-me")
    jwt_secret_key: SecretStr = SecretStr("development-only-change-me-use-a-random-32-byte-secret")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=1, le=1440)
    refresh_token_expire_days: int = Field(default=14, ge=1, le=365)
    refresh_cookie_name: str = "resume_triage_refresh"
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: str = "strict"
    database_url: str = "postgresql+psycopg://postgres:1234@localhost:5433/resume_triage"
    redis_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    ai_provider: str = "groq"
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-20b"
    # The installed Groq SDK appends `/openai/v1/...` to this host.
    groq_api_base_url: str = "https://api.groq.com"
    groq_max_retries: int = Field(default=3, ge=0, le=10)
    groq_timeout: int = Field(default=60, ge=5, le=300)
    jd_extraction_enabled: bool = True
    resume_extraction_enabled: bool = True
    resume_extraction_chunk_size: int = Field(default=3000, ge=1000, le=30000)
    resume_extraction_chunk_overlap: int = Field(default=500, ge=0, le=5000)
    ai_extraction_version: str = Field(default="1", validation_alias=AliasChoices("EXTRACTION_VERSION", "AI_EXTRACTION_VERSION"))
    ai_max_resume_chars: int = Field(default=50000, ge=1000, le=500000)
    experience_calculation_version: str = "1"
    pii_encryption_key: SecretStr | None = None
    pii_encryption_key_id: str = "local-v1"
    pii_institution_names: str = ""
    pii_mask_institutions: bool = True
    pii_mask_graduation_years: bool = True
    pii_mask_demographic_proxies: bool = True
    pii_demographic_terms: str = ""
    pii_reveal_require_shortlist: bool = True
    openai_embedding_model: str = "text-embedding-3-small"
    openai_embedding_dimensions: int = Field(default=1536, ge=1, le=3072)
    max_file_size_mb: int = Field(default=20, ge=1, le=500)
    max_batch_size_mb: int = Field(default=200, ge=1, le=5000)
    max_files_per_batch: int = Field(default=100, ge=1, le=1000)
    max_zip_entries: int = Field(default=200, ge=1, le=5000)
    max_zip_uncompressed_size_mb: int = Field(default=500, ge=1, le=10000)
    max_zip_file_size_mb: int = Field(default=20, ge=1, le=500)
    ocr_enabled: bool = True
    ocr_min_text_chars: int = Field(default=100, ge=1, le=10000)
    ocr_min_image_coverage: float = Field(default=0.15, ge=0.0, le=1.0)
    resume_storage_path: str = "storage"
    resume_processing_timeout: int = Field(default=300, ge=30, le=3600)
    resume_max_retries: int = Field(default=3, ge=0, le=10)
    resume_status_poll_interval: int = Field(default=3, ge=1, le=60)
    celery_worker_concurrency: int = Field(default=2, ge=1, le=32)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
