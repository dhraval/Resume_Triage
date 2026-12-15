"""Administrative commands. Run with ``python -m app.cli create-admin``."""
import getpass
import sys

from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.models import User
from app.services.auth_service import hash_password


def create_admin() -> None:
    full_name = input("Full name: ").strip()
    email = input("Email: ").strip().lower()
    password = getpass.getpass("Password (minimum 12 characters): ")
    if len(password) < 12:
        raise SystemExit("Password must be at least 12 characters")
    with SessionLocal() as db:
        existing = db.scalar(select(User).where(func.lower(User.email) == email))
        if existing:
            if existing.hashed_password is not None:
                raise SystemExit("That email already has a password; refusing to overwrite it")
            # Safe bootstrap for legacy Phase 1 accounts that predate password hashes.
            existing.full_name = full_name
            existing.hashed_password = hash_password(password)
            existing.role = "admin"
            existing.is_active = True
        else:
            db.add(User(full_name=full_name, email=email, hashed_password=hash_password(password), role="admin", is_active=True))
        db.commit()
    print("Admin account created.")


if __name__ == "__main__":
    if sys.argv[1:] != ["create-admin"]:
        raise SystemExit("Usage: python -m app.cli create-admin")
    create_admin()
