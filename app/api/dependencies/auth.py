import uuid
from collections.abc import Callable

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models import IdentityRevealApproval, Resume, ResumeBatch, User
from app.services.auth_service import decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    try:
        user_id = uuid.UUID(decode_access_token(token)["sub"])
    except (ValueError, KeyError, TypeError, jwt.PyJWTError):
        raise HTTPException(status_code=401, detail="invalid or expired access token", headers={"WWW-Authenticate": "Bearer"})
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or expired access token", headers={"WWW-Authenticate": "Bearer"})
    return user


def require_active_user(user: User = Depends(get_current_user)) -> User:
    if not user.is_active:
        raise HTTPException(status_code=403, detail="user account is inactive")
    return user


def require_roles(*roles: str) -> Callable:
    def dependency(user: User = Depends(require_active_user)) -> User:
        if user.role != "admin" and user.role not in roles:
            raise HTTPException(status_code=403, detail="insufficient role permissions")
        return user
    return dependency


def require_batch_access(db: Session, batch_id: uuid.UUID, user: User, *, write: bool = False) -> ResumeBatch:
    batch = db.get(ResumeBatch, batch_id)
    if batch is None or (user.role != "admin" and batch.owner_id != user.id):
        raise HTTPException(status_code=404, detail="batch not found")
    if write and user.role == "hiring_manager":
        raise HTTPException(status_code=403, detail="hiring managers have read-only access")
    return batch


def require_resume_access(db: Session, resume: Resume, user: User, *, write: bool = False) -> ResumeBatch:
    return require_batch_access(db, resume.batch_id, user, write=write)


def require_identity_reveal(resume_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(require_active_user)) -> User:
    if user.role == "admin":
        return user
    approval = db.scalar(select(IdentityRevealApproval).where(
        IdentityRevealApproval.resume_id == resume_id,
        or_(IdentityRevealApproval.grantee_user_id == user.id, IdentityRevealApproval.grantee_user_id.is_(None)),
    ))
    if approval is None:
        raise HTTPException(status_code=403, detail="candidate identity reveal requires explicit approval")
    return user
