import io
import shutil
import uuid
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from docx import Document
from PIL import Image

from app.core.config import settings
from app.services.docx_service import docx_service
from app.services.document_errors import InvalidResumeError, ZipSafetyError
from app.services.extraction_service import extraction_service
from app.services.file_validation import validate_upload_content
from app.services.ocr_service import ocr_service
from app.services.pdf_service import pdf_service
from app.services.storage_service import StorageService
from app.services.zip_service import ZipService


@pytest.fixture
def tmp_path():
    path = Path(__file__).parent / "_runtime" / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def make_pdf(path, pages: list[str | None]) -> None:
    pdf = fitz.open()
    for value in pages:
        page = pdf.new_page()
        if value:
            page.insert_text((72, 72), value)
    pdf.save(path)
    pdf.close()


def make_scanned_pdf(path, page_count: int = 1) -> None:
    image_bytes = io.BytesIO()
    Image.new("RGB", (500, 700), "white").save(image_bytes, format="PNG")
    pdf = fitz.open()
    for _ in range(page_count):
        page = pdf.new_page()
        page.insert_image(page.rect, stream=image_bytes.getvalue())
    pdf.save(path)
    pdf.close()


def make_mixed_pdf(path) -> None:
    image_bytes = io.BytesIO()
    Image.new("RGB", (500, 700), "white").save(image_bytes, format="PNG")
    pdf = fitz.open()
    pdf.new_page().insert_text((72, 72), "Readable text on page one")
    page = pdf.new_page()
    page.insert_image(page.rect, stream=image_bytes.getvalue())
    pdf.save(path)
    pdf.close()


def test_pdf_extraction_preserves_each_page_and_page_numbers(tmp_path):
    path = tmp_path / "multi.pdf"
    make_pdf(path, ["First page experience", "Second page education"])

    result = pdf_service.extract(path)

    assert result["page_count"] == 2
    assert [page["page_number"] for page in result["pages"]] == [1, 2]
    assert "First page" in result["pages"][0]["text"]
    assert "Second page" in result["pages"][1]["text"]
    assert "\f" in result["full_text"]


def test_empty_text_pdf_and_scanned_page_use_mocked_ocr(tmp_path, monkeypatch):
    path = tmp_path / "mixed.pdf"
    make_mixed_pdf(path)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_min_text_chars", 20)
    monkeypatch.setattr(settings, "ocr_min_image_coverage", 0.15)
    calls = []

    def fake_ocr(pdf_path, page_index, staging_dir):
        calls.append(page_index)
        return "Recognized scanned resume text", 0.93

    monkeypatch.setattr(ocr_service, "extract_page", fake_ocr)
    result = extraction_service.extract(path, ".pdf")

    assert calls == [1]
    assert result["extraction_method"] == "mixed"
    assert result["ocr_pages"] == [2]
    assert result["pages"][1]["native_text"] == ""
    assert result["pages"][1]["ocr_text"] == "Recognized scanned resume text"
    assert result["pages"][1]["ocr_confidence"] == pytest.approx(0.93)
    assert isinstance(result["extraction_duration_ms"], int)
    assert isinstance(result["ocr_duration_ms"], int)


def test_sparse_selectable_text_page_does_not_trigger_ocr(tmp_path, monkeypatch):
    path = tmp_path / "short-text.pdf"
    make_pdf(path, ["Short but selectable text"])
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_min_text_chars", 100)
    monkeypatch.setattr(settings, "ocr_min_image_coverage", 0.15)
    monkeypatch.setattr(ocr_service, "extract_page", lambda *args: (_ for _ in ()).throw(AssertionError("OCR should not run")))

    result = extraction_service.extract(path, ".pdf")

    assert result["extraction_method"] == "pymupdf"
    assert result["ocr_pages"] == []


def test_ocr_failure_is_recorded_per_page_without_failing_pdf(tmp_path, monkeypatch):
    path = tmp_path / "scanned.pdf"
    make_scanned_pdf(path)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_min_text_chars", 20)
    monkeypatch.setattr(settings, "ocr_min_image_coverage", 0.15)

    def failing_ocr(*args):
        raise RuntimeError("mock OCR failure")

    monkeypatch.setattr(ocr_service, "extract_page", failing_ocr)
    result = extraction_service.extract(path, ".pdf")

    assert result["extraction_method"] == "pymupdf"
    assert result["ocr_pages"] == [1]
    assert result["pages"][0]["ocr_error"] == "RuntimeError"


def test_corrupted_and_password_protected_pdfs_are_rejected(tmp_path):
    corrupted = tmp_path / "bad.pdf"
    corrupted.write_bytes(b"not a PDF")
    with pytest.raises(InvalidResumeError):
        pdf_service.extract(corrupted)

    encrypted = tmp_path / "encrypted.pdf"
    pdf = fitz.open()
    pdf.new_page()
    pdf.save(encrypted, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    pdf.close()
    with pytest.raises(InvalidResumeError, match="password-protected"):
        pdf_service.extract(encrypted)


def test_docx_extracts_headings_paragraphs_and_table_cells_in_order(tmp_path):
    path = tmp_path / "resume.docx"
    document = Document()
    document.add_heading("Experience", level=1)
    document.add_paragraph("Backend Engineer")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Python"
    table.cell(0, 1).text = "FastAPI"
    document.add_paragraph("")
    document.save(path)

    result = docx_service.extract(path)

    assert result["page_count"] is None
    assert result["sections"][0]["section"] == "Experience"
    assert "Backend Engineer" in result["full_text"]
    assert result["full_text"].index("Python") < result["full_text"].index("FastAPI")
    assert all("page_number" not in block for block in result["sections"])


def test_empty_and_invalid_docx_are_handled(tmp_path):
    empty = tmp_path / "empty.docx"
    Document().save(empty)
    assert docx_service.extract(empty)["full_text"] == ""

    invalid = tmp_path / "invalid.docx"
    invalid.write_bytes(b"not a DOCX")
    with pytest.raises(InvalidResumeError):
        docx_service.extract(invalid)


def make_zip(entries: list[tuple[str, bytes]], symlink: str | None = None) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, contents in entries:
            archive.writestr(name, contents)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            archive.writestr(info, "target")
    return data.getvalue()


def stage_zip(tmp_path, contents: bytes):
    file_storage = StorageService(tmp_path)
    staged = file_storage.stage_stream(io.BytesIO(contents), 1024 * 1024)
    return file_storage, staged


def test_zip_extracts_nested_supported_files_and_reports_unsupported(tmp_path):
    pdf = fitz.open()
    pdf.new_page().insert_text((72, 72), "candidate")
    pdf_bytes = pdf.tobytes()
    pdf.close()
    file_storage, staged = stage_zip(
        tmp_path,
        make_zip([("nested/candidate.pdf", pdf_bytes), ("notes.txt", b"ignored")]),
    )
    result = ZipService(file_storage).extract(staged)

    assert len(result.files) == 1
    assert result.files[0].filename == "candidate.pdf"
    assert result.files[0].staged.size == len(pdf_bytes)
    assert result.rejected == [{"filename": "notes.txt", "reason": "unsupported file type in ZIP"}]


@pytest.mark.parametrize("unsafe_name", ["../outside.pdf", "nested/../../outside.docx", "C:\\outside.pdf"])
def test_zip_slip_paths_are_rejected(tmp_path, unsafe_name):
    file_storage, staged = stage_zip(tmp_path, make_zip([(unsafe_name, b"data")]))
    with pytest.raises(ZipSafetyError, match="path traversal"):
        ZipService(file_storage).extract(staged)


def test_zip_symlinks_entry_limits_and_uncompressed_limits_are_rejected(tmp_path, monkeypatch):
    file_storage, staged = stage_zip(tmp_path, make_zip([], symlink="link.pdf"))
    with pytest.raises(ZipSafetyError, match="symbolic link"):
        ZipService(file_storage).extract(staged)

    file_storage, staged = stage_zip(tmp_path, make_zip([("a.txt", b"a"), ("b.txt", b"b")]))
    monkeypatch.setattr(settings, "max_zip_entries", 1)
    with pytest.raises(ZipSafetyError, match="entry count"):
        ZipService(file_storage).extract(staged)

    file_storage, staged = stage_zip(tmp_path, make_zip([("a.pdf", b"a" * 100)]))
    monkeypatch.setattr(settings, "max_zip_entries", 200)
    monkeypatch.setattr(settings, "max_zip_uncompressed_size_mb", 0)
    with pytest.raises(ZipSafetyError, match="uncompressed size"):
        ZipService(file_storage).extract(staged)

    file_storage, staged = stage_zip(tmp_path, make_zip([("a.pdf", b"a" * 100)]))
    monkeypatch.setattr(settings, "max_zip_uncompressed_size_mb", 500)
    with pytest.raises(ZipSafetyError, match="uncompressed size"):
        ZipService(file_storage).extract(staged, max_uncompressed_size=50)


def test_upload_content_validation_checks_mime_and_signature(tmp_path):
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    assert validate_upload_content(pdf, ".pdf", "application/pdf") == "application/pdf"
    with pytest.raises(InvalidResumeError, match="MIME"):
        validate_upload_content(pdf, ".pdf", "text/plain")
