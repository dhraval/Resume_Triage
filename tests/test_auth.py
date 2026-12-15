import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

from app.api.dependencies.auth import require_batch_access
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import RefreshToken, User
from app.services.auth_service import create_access_token, hash_password, rotate_refresh_token, verify_password
from fastapi import HTTPException


class AuthDB:
    def __init__(self, user):
        self.user = user
        self.tokens = []

    def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        params = statement.compile().params
        if entity is User:
            return self.user if params.get("lower_1") == self.user.email else None
        if entity is RefreshToken:
            digest = params.get("token_hash_1")
            return next((token for token in self.tokens if token.token_hash == digest), None)
        return None

    def add(self, obj):
        if isinstance(obj, RefreshToken):
            obj.id = obj.id or uuid.uuid4()
            obj.created_at = datetime.now(timezone.utc)
            obj.updated_at = obj.created_at
            self.tokens.append(obj)

    def flush(self):
        return None

    def commit(self):
        return None

    def get(self, model, object_id):
        if model is User and object_id == self.user.id:
            return self.user
        return None

    def execute(self, statement):
        now = datetime.now(timezone.utc)
        for token in self.tokens:
            if token.revoked_at is None:
                token.revoked_at = now
        return None


def user_fixture(active=True):
    now = datetime.now(timezone.utc)
    return User(id=uuid.uuid4(), full_name="Test Recruiter", email="recruiter@example.com", hashed_password=hash_password("correct horse battery staple"), role="recruiter", is_active=active, created_at=now, updated_at=now)


@pytest.fixture
def auth_client():
    user = user_fixture()
    db = AuthDB(user)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as client:
            yield client, db, user
    finally:
        app.dependency_overrides.clear()


def test_passwords_are_argon2_hashes_and_verify():
    encoded = hash_password("correct horse battery staple")
    assert encoded.startswith("$argon2")
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong", encoded)


def test_login_rejects_invalid_credentials(auth_client):
    client, _, _ = auth_client
    response = client.post("/api/v1/auth/login", data={"username": "recruiter@example.com", "password": "wrong"})
    assert response.status_code == 401


def test_recruiter_cannot_provision_users(auth_client):
    client, _, user = auth_client
    response = client.post(
        "/api/v1/auth/users",
        headers={"Authorization": f"Bearer {create_access_token(user)}"},
        json={"full_name": "Escalation", "email": "admin@example.com", "password": "a long secure password", "role": "admin"},
    )
    assert response.status_code == 403


def test_login_returns_access_token_and_httponly_refresh_cookie(auth_client):
    client, _, user = auth_client
    response = client.post("/api/v1/auth/login", data={"username": user.email, "password": "correct horse battery staple"})
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "recruiter"
    assert response.cookies.get(settings.refresh_cookie_name)
    assert "httponly" in response.headers["set-cookie"].lower()


def test_inactive_user_cannot_login(auth_client):
    client, _, user = auth_client
    user.is_active = False
    response = client.post("/api/v1/auth/login", data={"username": user.email, "password": "correct horse battery staple"})
    assert response.status_code == 403


def test_expired_access_token_is_rejected(monkeypatch, auth_client):
    client, _, user = auth_client
    monkeypatch.setattr(settings, "access_token_expire_minutes", -1)
    expired = create_access_token(user)
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401


def test_refresh_rotates_and_reuse_revokes_family(auth_client):
    client, _, user = auth_client
    login = client.post("/api/v1/auth/login", data={"username": user.email, "password": "correct horse battery staple"})
    old_refresh = login.cookies.get(settings.refresh_cookie_name)
    refreshed = client.post("/api/v1/auth/refresh", cookies={settings.refresh_cookie_name: old_refresh})
    assert refreshed.status_code == 200
    new_refresh = refreshed.cookies.get(settings.refresh_cookie_name)
    assert new_refresh and new_refresh != old_refresh
    reused = client.post("/api/v1/auth/refresh", cookies={settings.refresh_cookie_name: old_refresh})
    assert reused.status_code == 401
    after_reuse = client.post("/api/v1/auth/refresh", cookies={settings.refresh_cookie_name: new_refresh})
    assert after_reuse.status_code == 401


def test_resource_access_hides_other_users_batches():
    user = SimpleNamespace(id=uuid.uuid4(), role="recruiter")
    batch = SimpleNamespace(id=uuid.uuid4(), owner_id=uuid.uuid4())
    db = SimpleNamespace(get=lambda *_: batch)
    with pytest.raises(HTTPException) as error:
        require_batch_access(db, batch.id, user)
    assert error.value.status_code == 404


def test_jwt_rejects_wrong_signature():
    token = jwt.encode({"sub": str(uuid.uuid4()), "exp": 9999999999, "iat": 1}, "wrong-secret", algorithm="HS256")
    from app.services.auth_service import decode_access_token
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(token)
