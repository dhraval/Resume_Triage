from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
import uuid
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import get_current_user, require_active_user, require_roles
from app.core.config import settings
from app.core.database import get_db
from app.models import User
from app.schemas.auth import AdminUserCreate, AdminUserUpdate, RegisterRequest, TokenResponse, UserRead
from app.services.auth_service import create_access_token, hash_password, issue_refresh_token, revoke_refresh_token, rotate_refresh_token, verify_password

router = APIRouter(prefix="/auth", tags=["authentication"])


def _set_refresh_cookie(response: Response, raw: str) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=raw,
        max_age=settings.refresh_token_expire_days * 86400,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=f"{settings.api_v1_prefix}/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(key=settings.refresh_cookie_name, httponly=True, secure=settings.refresh_cookie_secure, samesite=settings.refresh_cookie_samesite, path=f"{settings.api_v1_prefix}/auth")


def _new_recruiter(db: Session, full_name: str, email: str, password: str, role: str = "recruiter") -> User:
    canonical_email = email.strip().lower()
    if db.scalar(select(User.id).where(func.lower(User.email) == canonical_email)):
        raise HTTPException(status_code=409, detail="email already registered")
    user = User(full_name=full_name.strip(), email=canonical_email, hashed_password=hash_password(password), role=role, is_active=True)
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="email already registered") from exc
    db.refresh(user)
    return user


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> User:
    return _new_recruiter(db, payload.full_name, str(payload.email), payload.password)


@router.post("/users", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def admin_create_user(payload: AdminUserCreate, db: Session = Depends(get_db), _admin: User = Depends(require_roles("admin"))) -> User:
    return _new_recruiter(db, payload.full_name, str(payload.email), payload.password, payload.role)


@router.patch("/users/{user_id}", response_model=UserRead)
def admin_update_user(user_id: uuid.UUID, payload: AdminUserUpdate, db: Session = Depends(get_db), _admin: User = Depends(require_roles("admin"))) -> User:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="at least one field must be provided")
    if any(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="updated fields cannot be null")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    if "password" in changes:
        user.hashed_password = hash_password(changes.pop("password"))
    for key, value in changes.items():
        setattr(user, key, value)
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
def login(response: Response, form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)) -> TokenResponse:
    user = db.scalar(select(User).where(func.lower(User.email) == form.username.strip().lower()))
    if user is None or not verify_password(form.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="incorrect email or password", headers={"WWW-Authenticate": "Bearer"})
    if not user.is_active:
        raise HTTPException(status_code=403, detail="user account is inactive")
    raw_refresh, _ = issue_refresh_token(db, user)
    db.commit()
    _set_refresh_cookie(response, raw_refresh)
    return TokenResponse(access_token=create_access_token(user), expires_in=settings.access_token_expire_minutes * 60, user=user)


@router.post("/refresh", response_model=TokenResponse)
def refresh(request: Request, response: Response, db: Session = Depends(get_db)) -> TokenResponse:
    raw = request.cookies.get(settings.refresh_cookie_name)
    if not raw:
        raise HTTPException(status_code=401, detail="refresh token is required")
    user, rotated = rotate_refresh_token(db, raw)
    _set_refresh_cookie(response, rotated)
    return TokenResponse(access_token=create_access_token(user), expires_in=settings.access_token_expire_minutes * 60, user=user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db), _user: User = Depends(require_active_user)) -> Response:
    revoke_refresh_token(db, request.cookies.get(settings.refresh_cookie_name))
    _clear_refresh_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=UserRead)
def me(user: User = Depends(require_active_user)) -> User:
    return user
