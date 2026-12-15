import uuid
import time
from pathlib import Path

from app.core.config import settings
from app.services.docx_service import docx_service
from app.services.document_errors import InvalidResumeError
from app.services.ocr_service import ocr_service
from app.services.pdf_service import pdf_service
from app.services.storage_service import storage


class ExtractionService:
    def extract(self, path: Path, extension: str) -> dict:
        extraction_started = time.perf_counter()
        extension = extension.lower()
        if extension == ".docx":
            result = docx_service.extract(path)
            result["ocr_duration_ms"] = 0
            result["extraction_duration_ms"] = int((time.perf_counter() - extraction_started) * 1000)
            return result
        if extension != ".pdf":
            raise InvalidResumeError("unsupported resume extension")

        document = pdf_service.extract(path)
        ocr_pages: list[int] = []
        ocr_duration_ms = 0
        if settings.ocr_enabled:
            staging_root = storage.root / ".staging"
            staging_root.mkdir(parents=True, exist_ok=True)
            staging_dir = staging_root / f"ocr-{uuid.uuid4().hex}"
            staging_dir.mkdir(parents=True, exist_ok=False)
            try:
                for page in document["pages"]:
                    native_text = page["native_text"]
                    if (
                        len(native_text.strip()) >= settings.ocr_min_text_chars
                        or page["image_coverage"] < settings.ocr_min_image_coverage
                    ):
                        continue
                    page_index = page["page_number"] - 1
                    ocr_pages.append(page["page_number"])
                    ocr_started = time.perf_counter()
                    try:
                        text, confidence = ocr_service.extract_page(path, page_index, staging_dir)
                        page["ocr_text"] = text
                        page["ocr_confidence"] = confidence
                        if text.strip():
                            page["text"] = text
                            page["extraction_method"] = "rapidocr"
                    except Exception as exc:
                        # Keep processing other pages and retain the native text, if any.
                        page["ocr_error"] = type(exc).__name__
                    finally:
                        page_ocr_ms = int((time.perf_counter() - ocr_started) * 1000)
                        page["ocr_duration_ms"] = page_ocr_ms
                        ocr_duration_ms += page_ocr_ms
            finally:
                try:
                    staging_dir.rmdir()
                except OSError:
                    pass

        used_methods = {page["extraction_method"] for page in document["pages"] if page["text"].strip()}
        if "rapidocr" not in used_methods:
            method = "pymupdf"
        elif used_methods == {"rapidocr"}:
            method = "rapidocr"
        else:
            method = "mixed"

        parts: list[str] = []
        offset = 0
        for index, page in enumerate(document["pages"]):
            if index:
                offset += 3
            page["char_start"] = offset
            parts.append(page["text"])
            offset += len(page["text"])
            page["char_end"] = offset
        document["full_text"] = "\n\f\n".join(parts)
        document["ocr_pages"] = ocr_pages
        document["extraction_method"] = method
        document["ocr_duration_ms"] = ocr_duration_ms
        document["extraction_duration_ms"] = int((time.perf_counter() - extraction_started) * 1000)
        return document


extraction_service = ExtractionService()
