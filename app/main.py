from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.redis import redis_client
from app.core.telemetry import configure_logging
from app.core.upload_limits import UploadBodyLimitMiddleware
from app.api.routes.resumes import router as resumes_router
from app.api.routes.auth import router as auth_router
from app.api.routes.identity_access import router as identity_access_router
from app.api.routes.job_descriptions import router as job_descriptions_router
from app.api.routes.extraction import router as extraction_router
from app.api.routes.candidates import router as candidates_router

configure_logging()
app = FastAPI(title=settings.app_name, version="0.1.0", debug=settings.debug)
app.add_middleware(
    UploadBodyLimitMiddleware,
    upload_path=f"{settings.api_v1_prefix}/resumes/upload",
    max_bytes=settings.max_batch_size_mb * 1024 * 1024 + settings.max_files_per_batch * 64 * 1024,
)
app.include_router(resumes_router, prefix=settings.api_v1_prefix)
app.include_router(auth_router, prefix=settings.api_v1_prefix)
app.include_router(identity_access_router, prefix=settings.api_v1_prefix)
app.include_router(job_descriptions_router, prefix=settings.api_v1_prefix)
app.include_router(extraction_router, prefix=settings.api_v1_prefix)
app.include_router(candidates_router, prefix=settings.api_v1_prefix)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", tags=["health"])
def readiness(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    try:
        redis_client.ping()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="redis unavailable") from exc
    return {"status": "ready"}
