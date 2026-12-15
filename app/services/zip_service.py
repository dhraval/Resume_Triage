import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.core.config import settings
from app.services.document_errors import ZipSafetyError
from app.services.storage_service import StagedFile, StorageService, storage

SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
WINDOWS_DRIVE = re.compile(r"^[a-zA-Z]:")


@dataclass(frozen=True)
class ZipEntryFile:
    filename: str
    extension: str
    staged: StagedFile


@dataclass(frozen=True)
class ZipExtraction:
    files: list[ZipEntryFile]
    rejected: list[dict[str, str]]
    uncompressed_size: int


class ZipService:
    def __init__(self, file_storage: StorageService = storage) -> None:
        self.storage = file_storage

    @staticmethod
    def _validate_path(name: str) -> str:
        normalized = name.replace("\\", "/")
        path = PurePosixPath(normalized)
        if path.is_absolute() or WINDOWS_DRIVE.match(normalized) or any(part == ".." for part in path.parts):
            raise ZipSafetyError("ZIP contains a path traversal entry")
        if not path.parts or normalized.startswith("/"):
            raise ZipSafetyError("ZIP contains an unsafe absolute path")
        return path.name

    def extract(self, archive_file: StagedFile, max_uncompressed_size: int | None = None) -> ZipExtraction:
        if not zipfile.is_zipfile(archive_file.path):
            raise ZipSafetyError("uploaded archive is not a valid ZIP file")

        accepted: list[ZipEntryFile] = []
        rejected: list[dict[str, str]] = []
        try:
            with zipfile.ZipFile(archive_file.path) as archive:
                entries = archive.infolist()
                if len(entries) > settings.max_zip_entries:
                    raise ZipSafetyError("ZIP archive exceeds the configured entry count")

                uncompressed_total = 0
                max_total = settings.max_zip_uncompressed_size_mb * 1024 * 1024
                if max_uncompressed_size is not None:
                    max_total = min(max_total, max_uncompressed_size)
                max_entry = min(settings.max_zip_file_size_mb, settings.max_file_size_mb) * 1024 * 1024
                for info in entries:
                    if info.is_dir():
                        continue
                    basename = self._validate_path(info.filename)
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise ZipSafetyError("ZIP archive contains a symbolic link")
                    if info.flag_bits & 0x1:
                        raise ZipSafetyError("encrypted ZIP entries are not supported")

                    uncompressed_total += info.file_size
                    if uncompressed_total > max_total:
                        raise ZipSafetyError("ZIP archive exceeds the configured uncompressed size")
                    if info.file_size > max_entry:
                        rejected.append({"filename": basename, "reason": "archive entry exceeds individual file size limit"})
                        continue

                    extension = PurePosixPath(basename).suffix.lower()
                    if extension not in SUPPORTED_EXTENSIONS:
                        rejected.append({"filename": basename, "reason": "unsupported file type in ZIP"})
                        continue

                    if info.file_size and not info.compress_size:
                        raise ZipSafetyError("ZIP archive contains a suspicious compression entry")
                    if info.compress_size and info.file_size / info.compress_size > 1000:
                        raise ZipSafetyError("ZIP archive has a suspicious compression ratio")

                    try:
                        with archive.open(info, "r") as source:
                            staged = self.storage.stage_stream(source, max_entry)
                    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
                        raise ZipSafetyError(f"could not safely read ZIP entry {basename}") from exc
                    if staged.size != info.file_size:
                        staged.path.unlink(missing_ok=True)
                        raise ZipSafetyError("ZIP entry size did not match its directory metadata")
                    accepted.append(ZipEntryFile(filename=basename, extension=extension, staged=staged))
        except ZipSafetyError:
            for item in accepted:
                item.staged.path.unlink(missing_ok=True)
            raise
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            for item in accepted:
                item.staged.path.unlink(missing_ok=True)
            raise ZipSafetyError("ZIP archive is corrupt or could not be read") from exc

        return ZipExtraction(files=accepted, rejected=rejected, uncompressed_size=uncompressed_total)


zip_service = ZipService()
