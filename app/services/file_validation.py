import zipfile
from pathlib import Path, PurePath

from app.core.config import settings
from app.services.document_errors import InvalidResumeError

PDF_MIMES = {"application/pdf", "application/octet-stream", "binary/octet-stream"}
DOCX_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/zip",
    "application/octet-stream",
    "binary/octet-stream",
}
ZIP_MIMES = {"application/zip", "application/x-zip-compressed", "application/octet-stream", "binary/octet-stream"}


def safe_display_filename(filename: str) -> str:
    normalized = filename.replace("\\", "/")
    return PurePath(normalized).name[:500] or "unnamed"


def extension_for(filename: str) -> str:
    return Path(safe_display_filename(filename)).suffix.lower()


def validate_upload_content(path: Path, extension: str, content_type: str | None = None) -> str:
    mime = (content_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    try:
        with path.open("rb") as stream:
            prefix = stream.read(2048)
    except OSError as exc:
        raise InvalidResumeError("uploaded file could not be read") from exc

    if extension == ".pdf":
        if mime not in PDF_MIMES or b"%PDF-" not in prefix:
            raise InvalidResumeError("file extension, MIME type, and PDF content do not match")
        return "application/pdf"

    if extension == ".docx":
        if mime not in DOCX_MIMES or not zipfile.is_zipfile(path):
            raise InvalidResumeError("file extension, MIME type, and DOCX content do not match")
        try:
            with zipfile.ZipFile(path) as docx:
                entries = docx.infolist()
                if len(entries) > settings.max_zip_entries:
                    raise InvalidResumeError("DOCX contains too many archive entries")
                uncompressed_size = sum(info.file_size for info in entries)
                if uncompressed_size > settings.max_zip_uncompressed_size_mb * 1024 * 1024:
                    raise InvalidResumeError("DOCX exceeds the configured uncompressed size")
                max_entry = settings.max_zip_file_size_mb * 1024 * 1024
                for info in entries:
                    if info.file_size > max_entry:
                        raise InvalidResumeError("DOCX contains an oversized archive entry")
                    if info.file_size and (not info.compress_size or info.file_size / info.compress_size > 1000):
                        raise InvalidResumeError("DOCX has a suspicious compression ratio")
                names = {info.filename for info in entries}
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    raise InvalidResumeError("ZIP file is not a valid DOCX document")
                content_types = docx.read("[Content_Types].xml")
                if b"wordprocessingml.document.main+xml" not in content_types:
                    raise InvalidResumeError("DOCX main document content type is missing")
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            raise InvalidResumeError("DOCX file is corrupted") from exc
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    if extension == ".zip":
        if mime not in ZIP_MIMES or not zipfile.is_zipfile(path):
            raise InvalidResumeError("file extension, MIME type, and ZIP content do not match")
        return "application/zip"

    raise InvalidResumeError("only PDF, DOCX, and ZIP files are supported")
