import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_active_user, require_batch_access, require_resume_access
from app.core.database import get_db
from app.models import AuditLog, IdentityRevealApproval, Resume, User

router = APIRouter(prefix="/identity-approvals", tags=["identity access"])


class ApprovalRequest(BaseModel):
    grantee_user_id: uuid.UUID | None = None
    reason: str = Field(min_length=3, max_length=500)


@router.post("/{resume_id}", status_code=status.HTTP_201_CREATED)
def approve_identity_reveal(resume_id: uuid.UUID, payload: ApprovalRequest, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> dict:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    # Admins may approve globally; a recruiter can approve only for a batch they own.
    if user.role != "admin":
        require_batch_access(db, resume.batch_id, user, write=True)
    if payload.grantee_user_id is not None and db.get(User, payload.grantee_user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    approval = IdentityRevealApproval(resume_id=resume.id, approved_by_user_id=user.id, grantee_user_id=payload.grantee_user_id, reason=payload.reason)
    db.add(approval)
    db.flush()
    db.add(
        AuditLog(
            actor_user_id=user.id,
            resume_id=resume.id,
            action="identity_reveal_approved",
            details={"approval_id": str(approval.id), "grantee_user_id": str(payload.grantee_user_id) if payload.grantee_user_id else None},
        )
    )
    db.commit()
    db.refresh(approval)
    return {"approval_id": approval.id, "resume_id": resume.id, "grantee_user_id": approval.grantee_user_id, "approved_by_user_id": user.id, "approved_at": approval.approved_at}


@router.get("/{resume_id}/audit-logs")
def get_identity_audit_logs(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> list[dict]:
    resume = db.get(Resume, resume_id)
    if resume is None:
        raise HTTPException(status_code=404, detail="resume not found")
    if user.role != "admin":
        require_resume_access(db, resume, user, write=True)
    logs = db.scalars(
        select(AuditLog).where(AuditLog.resume_id == resume.id).order_by(AuditLog.created_at.desc())
    ).all()
    return [
        {
            "id": entry.id,
            "actor_user_id": entry.actor_user_id,
            "resume_id": entry.resume_id,
            "action": entry.action,
            "details": entry.details,
            "created_at": entry.created_at,
        }
        for entry in logs
    ]
