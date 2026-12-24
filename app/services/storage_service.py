import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from app.core.config import settings

CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class StagedFile:
    path: Path
    size: int
    sha256: str


class StorageService:
    """Local storage adapter. Keys are relative opaque paths, suitable for an S3 adapter later."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or settings.resume_storage_path).expanduser().resolve()
        (self.root / ".staging").mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("storage key escapes storage root")
        return path

    def stage_stream(self, source: BinaryIO, max_bytes: int) -> StagedFile:
        staging = self.root / ".staging"
        staging.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        file_obj = tempfile.NamedTemporaryFile(dir=staging, prefix="upload-", suffix=".part", delete=False)
        path = Path(file_obj.name)
        try:
            with file_obj:
                while True:
                    chunk = source.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("file exceeds configured size limit")
                    digest.update(chunk)
                    file_obj.write(chunk)
            return StagedFile(path=path, size=size, sha256=digest.hexdigest())
        except Exception:
            path.unlink(missing_ok=True)
            raise

    async def stage_upload(self, upload, max_bytes: int) -> StagedFile:
        staging = self.root / ".staging"
        staging.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        fd, name = tempfile.mkstemp(dir=staging, prefix="upload-", suffix=".part")
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                while chunk := await upload.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("file exceeds configured size limit")
                    digest.update(chunk)
                    output.write(chunk)
            return StagedFile(path=path, size=size, sha256=digest.hexdigest())
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def save_original(self, staged: StagedFile, batch_id: UUID, resume_id: UUID, extension: str) -> str:
        key = f"original/batches/{batch_id}/{resume_id}/original_file{extension}"
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged.path, target)
        return key

    def _write_json(self, key: str, prefix: str, payload: dict) -> str:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(dir=target.parent, prefix=prefix, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_name, target)
        except Exception:
            Path(temporary_name).unlink(missing_ok=True)
            raise
        return key

    def _read_json(self, key: str) -> dict:
        with self._path(key).open("r", encoding="utf-8") as source:
            return json.load(source)

    def read_json(self, key: str) -> dict:
        return self._read_json(key)

    def write_json(self, key: str, payload: dict) -> str:
        return self._write_json(key, "ai-", payload)

    def write_extracted(self, batch_id: UUID, resume_id: UUID, payload: dict) -> str:
        key = f"extracted/batches/{batch_id}/{resume_id}/extracted_text.json"
        return self._write_json(key, "extract-", payload)

    def read_extracted(self, key: str) -> dict:
        return self._read_json(key)

    def write_anonymized(self, batch_id: UUID, resume_id: UUID, payload: dict) -> str:
        key = f"anonymized/batches/{batch_id}/{resume_id}/anonymized_text.json"
        return self._write_json(key, "anon-", payload)

    def read_anonymized(self, key: str) -> dict:
        return self._read_json(key)

    def open_original(self, key: str) -> Path:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError("stored resume file is missing")
        return path

    def exists(self, key: str | None) -> bool:
        return bool(key and self._path(key).is_file())

    def delete_key(self, key: str | None) -> None:
        if key:
            self._path(key).unlink(missing_ok=True)

    def delete_resume_directory(self, batch_id: UUID, resume_id: UUID) -> None:
        for key in (f"extracted/batches/{batch_id}/{resume_id}", f"anonymized/batches/{batch_id}/{resume_id}", f"ai-cache/resumes/{resume_id}"):
            directory = self._path(key)
            if directory.exists():
                import shutil
                shutil.rmtree(directory)


storage = StorageService()
