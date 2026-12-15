from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import uuid
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_resume_access
from app.core.config import settings
from app.core.telemetry import log_event
from app.models import (
    AuditLog,
    CandidateIdentityMapping,
    CandidateProfile,
    IdentityRevealApproval,
    Resume,
    User,
)

logger = logging.getLogger(__name__)


class IdentityEncryptionError(RuntimeError):
    """Raised when PII encryption or decryption fails."""


def _derive_32_byte_key(raw_secret: str) -> bytes:
    cleaned = raw_secret.strip()
    if len(cleaned) < 16:
        raise IdentityEncryptionError("PII encryption key must be at least 16 characters")

    # 64 hex chars -> 32 raw bytes
    if len(cleaned) == 64:
        try:
            key = bytes.fromhex(cleaned)
            if len(key) == 32:
                return key
        except ValueError:
            pass

    # Base64 / urlsafe-base64 encoded 32-byte key
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(cleaned)
            if len(decoded) == 32:
                return decoded
        except (binascii.Error, ValueError):
            continue

    # Arbitrary passphrase -> HKDF-SHA256 to 32 bytes
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"resume-triage-pii-salt-v1",
        info=b"resume-triage-aes-gcm-key",
    )
    return hkdf.derive(cleaned.encode("utf-8"))


class IdentityMappingService:
    """Encrypts, stores, and access-controls candidate identity mappings."""

    def __init__(self, encryption_key: str | bytes | None = None, key_id: str | None = None) -> None:
        self._explicit_key = encryption_key
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        return self._key_id or settings.pii_encryption_key_id

    def _resolve_key(self) -> bytes:
        if self._explicit_key is not None:
            if isinstance(self._explicit_key, bytes):
                if len(self._explicit_key) != 32:
                    raise IdentityEncryptionError("explicit encryption key bytes must be 32 bytes")
                return self._explicit_key
            return _derive_32_byte_key(self._explicit_key)

        configured = settings.pii_encryption_key.get_secret_value() if settings.pii_encryption_key else ""
        if configured:
            return _derive_32_byte_key(configured)

        if settings.app_env.lower() == "production":
            raise IdentityEncryptionError("PII_ENCRYPTION_KEY must be configured in production")

        fallback_seed = settings.secret_key.get_secret_value()
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"resume-triage-dev-pii-salt-v1",
            info=b"resume-triage-dev-pii-aesgcm",
        )
        return hkdf.derive(fallback_seed.encode("utf-8"))

    @staticmethod
    def _aad(resume_id: uuid.UUID, key_id: str) -> bytes:
        return f"{resume_id}:{key_id}".encode("utf-8")

    def encrypt_identity(self, resume_id: uuid.UUID, identity_payload: dict[str, Any]) -> tuple[str, str]:
        key = self._resolve_key()
        key_id = self.key_id
        nonce = os.urandom(12)
        plaintext = json.dumps(identity_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, self._aad(resume_id, key_id))
        envelope = json.dumps(
            {
                "v": 1,
                "alg": "AES-256-GCM",
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
            },
            separators=(",", ":"),
        )
        return envelope, key_id

    def decrypt_identity(self, resume_id: uuid.UUID, encrypted_payload: str, key_id: str) -> dict[str, Any]:
        key = self._resolve_key()
        try:
            envelope = json.loads(encrypted_payload)
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, self._aad(resume_id, key_id))
            return json.loads(plaintext.decode("utf-8"))
        except (KeyError, ValueError, json.JSONDecodeError, InvalidTag) as exc:
            raise IdentityEncryptionError("failed to decrypt candidate identity mapping") from exc

    def upsert_mapping(
        self,
        db: Session,
        resume_id: uuid.UUID,
        identity_payload: dict[str, Any],
    ) -> CandidateIdentityMapping:
        encrypted_payload, key_id = self.encrypt_identity(resume_id, identity_payload)
        existing = db.scalar(
            select(CandidateIdentityMapping).where(CandidateIdentityMapping.resume_id == resume_id)
        )
        if existing is None:
            mapping = CandidateIdentityMapping(
                resume_id=resume_id,
                encrypted_payload=encrypted_payload,
                encryption_key_id=key_id,
            )
            db.add(mapping)
            db.flush()
            return mapping
        existing.encrypted_payload = encrypted_payload
        existing.encryption_key_id = key_id
        db.flush()
        return existing

    def reveal_identity(
        self,
        db: Session,
        resume: Resume,
        actor: User,
        *,
        override: bool = False,
    ) -> dict[str, Any]:
        require_resume_access(db, resume, actor)

        approval = db.scalar(
            select(IdentityRevealApproval).where(
                IdentityRevealApproval.resume_id == resume.id,
                or_(
                    IdentityRevealApproval.grantee_user_id == actor.id,
                    IdentityRevealApproval.grantee_user_id.is_(None),
                ),
            )
        )

        if actor.role == "hiring_manager" and approval is None:
            self._record_audit(
                db,
                actor_user_id=actor.id,
                resume_id=resume.id,
                action="identity_reveal_denied",
                details={"reason": "hiring_manager_requires_explicit_approval", "actor_role": actor.role},
            )
            db.commit()
            raise HTTPException(status_code=403, detail="identity reveal is restricted to authorized recruiters or approved users")

        profile = db.scalar(select(CandidateProfile).where(CandidateProfile.resume_id == resume.id))
        is_shortlisted = bool(profile is not None and profile.shortlisted)

        authorization_basis: str | None = None
        if not settings.pii_reveal_require_shortlist:
            authorization_basis = "configured_policy_override"
        elif is_shortlisted:
            authorization_basis = "shortlisted"
        elif approval is not None:
            authorization_basis = "explicit_approval_override"
        elif actor.role == "admin" and override:
            authorization_basis = "admin_override"

        if authorization_basis is None:
            self._record_audit(
                db,
                actor_user_id=actor.id,
                resume_id=resume.id,
                action="identity_reveal_denied",
                details={"reason": "candidate_not_shortlisted", "actor_role": actor.role},
            )
            db.commit()
            raise HTTPException(
                status_code=403,
                detail="candidate must be shortlisted before identity reveal unless an explicit override is approved",
            )

        mapping = db.scalar(
            select(CandidateIdentityMapping).where(CandidateIdentityMapping.resume_id == resume.id)
        )
        if mapping is None:
            raise HTTPException(status_code=404, detail="candidate identity mapping not found")

        identity = self.decrypt_identity(resume.id, mapping.encrypted_payload, mapping.encryption_key_id)

        audit = self._record_audit(
            db,
            actor_user_id=actor.id,
            resume_id=resume.id,
            action="identity_revealed",
            details={
                "authorization_basis": authorization_basis,
                "actor_role": actor.role,
                "encryption_key_id": mapping.encryption_key_id,
                "approval_id": str(approval.id) if approval is not None else None,
            },
        )
        db.commit()

        log_event(
            logger,
            logging.INFO,
            "candidate_identity_revealed",
            resume_id=str(resume.id),
            actor_user_id=str(actor.id),
            authorization_basis=authorization_basis,
            audit_log_id=str(audit.id),
        )
        return {
            "resume_id": resume.id,
            "candidate_alias": identity.get("candidate_alias") or (profile.anonymized_name if profile else "CANDIDATE_001"),
            "authorization_basis": authorization_basis,
            "audit_log_id": audit.id,
            "revealed_at": audit.created_at,
            "identity": identity,
        }

    @staticmethod
    def _record_audit(
        db: Session,
        *,
        actor_user_id: uuid.UUID | None,
        resume_id: uuid.UUID,
        action: str,
        details: dict[str, Any],
    ) -> AuditLog:
        audit = AuditLog(
            actor_user_id=actor_user_id,
            resume_id=resume_id,
            action=action,
            details=details,
        )
        db.add(audit)
        db.flush()
        return audit


identity_mapping_service = IdentityMappingService()
