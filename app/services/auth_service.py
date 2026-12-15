import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import RefreshToken, User

_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        return _password_hasher.verify(encoded, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "role": user.role, "iat": now, "exp": now + timedelta(minutes=settings.access_token_expire_minutes), "jti": str(uuid.uuid4())}, settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    return jwt.decode(token, settings.jwt_secret_key.get_secret_value(), algorithms=[settings.jwt_algorithm], options={"require": ["exp", "sub", "iat"]})


def _token_digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_refresh_token(db: Session, user: User, family_id: uuid.UUID | None = None) -> tuple[str, RefreshToken]:
    raw = secrets.token_urlsafe(48)
    row = RefreshToken(user_id=user.id, token_hash=_token_digest(raw), family_id=family_id or uuid.uuid4(), expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days))
    db.add(row)
    db.flush()
    return raw, row


def rotate_refresh_token(db: Session, raw: str) -> tuple[User, str]:
    now = datetime.now(timezone.utc)
    old = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == _token_digest(raw)).with_for_update())
    if old is None:
        raise HTTPException(status_code=401, detail="invalid refresh token")
    if old.revoked_at is not None:
        db.execute(update(RefreshToken).where(RefreshToken.family_id == old.family_id, RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
        db.commit()
        raise HTTPException(status_code=401, detail="refresh token reuse detected; token family revoked")
    if old.expires_at <= now:
        old.revoked_at = now
        db.commit()
        raise HTTPException(status_code=401, detail="refresh token expired")
    user = db.get(User, old.user_id)
    if user is None or not user.is_active:
        old.revoked_at = now
        db.commit()
        raise HTTPException(status_code=401, detail="user is unavailable")
    old.revoked_at = now
    raw_next, next_row = issue_refresh_token(db, user, old.family_id)
    old.replaced_by_id = next_row.id
    db.commit()
    return user, raw_next


def revoke_refresh_token(db: Session, raw: str | None) -> None:
    if not raw:
        return
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == _token_digest(raw)).with_for_update())
    if row is not None and row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()
