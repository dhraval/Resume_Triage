import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_active_user, require_roles
from app.core.celery_app import celery_app
from app.core.database import get_db
from app.core.config import settings
from app.models import JobDescription, User
from app.schemas.job_description import JDCreate, JDList, JDRead, JDRequirements, JDUpdate

router = APIRouter(prefix="/job-descriptions", tags=["job-descriptions"])


def _get_jd(db: Session, jd_id: uuid.UUID, user: User, *, write: bool = False) -> JobDescription:
    jd = db.get(JobDescription, jd_id)
    if jd is None or not jd.is_active or (user.role != "admin" and jd.owner_id != user.id):
        raise HTTPException(status_code=404, detail="job description not found")
    if write and user.role == "hiring_manager":
        raise HTTPException(status_code=403, detail="hiring managers have read-only access")
    return jd


@router.post("", response_model=JDRead, status_code=status.HTTP_201_CREATED)
def create_job_description(payload: JDCreate, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    jd = JobDescription(owner_id=user.id, **payload.model_dump())
    db.add(jd)
    db.commit()
    db.refresh(jd)
    return jd


@router.get("", response_model=JDList)
def list_job_descriptions(search: str | None = Query(default=None, max_length=250), jd_status: str | None = Query(default=None, alias="status", pattern="^(draft|active|closed)$"), limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    query = select(JobDescription).where(JobDescription.is_active.is_(True))
    if user.role != "admin":
        query = query.where(JobDescription.owner_id == user.id)
    if search:
        query = query.where(JobDescription.title.ilike(f"%{search}%"))
    if jd_status:
        query = query.where(JobDescription.status == jd_status)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(JobDescription.updated_at.desc()).limit(limit).offset(offset)).all()
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/{jd_id}", response_model=JDRead)
def get_job_description(jd_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    return _get_jd(db, jd_id, user)


@router.put("/{jd_id}", response_model=JDRead)
def update_job_description(jd_id: uuid.UUID, payload: JDUpdate, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    jd = _get_jd(db, jd_id, user, write=True)
    changes = payload.model_dump(exclude_unset=True)
    if "description" in changes and changes["description"] != jd.description:
        jd.extraction_status = "pending"
        jd.requirements_version = None
    for key, value in changes.items():
        setattr(jd, key, value)
    db.commit()
    db.refresh(jd)
    return jd


@router.delete("/{jd_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job_description(jd_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    jd = _get_jd(db, jd_id, user, write=True)
    jd.is_active = False
    jd.status = "closed"
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{jd_id}/extract", status_code=status.HTTP_202_ACCEPTED)
def queue_jd_extraction(jd_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter", "hiring_manager"))):
    jd = _get_jd(db, jd_id, user)
    if user.role == "hiring_manager":
        raise HTTPException(status_code=403, detail="hiring managers cannot trigger AI extraction")
    if not settings.jd_extraction_enabled:
        raise HTTPException(status_code=503, detail="job-description extraction is disabled")
    if jd.extraction_status == "processing":
        return {"job_description_id": str(jd.id), "status": "processing"}
    jd.extraction_status = "processing"
    db.commit()
    celery_app.send_task("app.tasks.extract_jd_requirements", args=[str(jd.id)], task_id=f"jd:{jd.id}:extract:{settings.ai_extraction_version}")
    return {"job_description_id": str(jd.id), "status": "processing"}


@router.get("/{jd_id}/requirements")
def get_requirements(jd_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)):
    jd = _get_jd(db, jd_id, user)
    return {"job_description_id": str(jd.id), "extraction_status": jd.extraction_status, "requirements": jd.requirements}


@router.put("/{jd_id}/requirements")
def update_requirements(jd_id: uuid.UUID, payload: JDRequirements, db: Session = Depends(get_db), user: User = Depends(require_roles("recruiter"))):
    jd = _get_jd(db, jd_id, user, write=True)
    jd.requirements = payload.model_dump(mode="json")
    jd.extraction_status = "completed"
    jd.requirements_version = f"manual:{settings.ai_extraction_version}"
    db.commit()
    return {"job_description_id": str(jd.id), "extraction_status": jd.extraction_status, "requirements": jd.requirements}
