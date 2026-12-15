from pathlib import Path

import pymupdf as fitz

from app.services.document_errors import InvalidResumeError


class PDFService:
    def extract(self, path: Path) -> dict:
        try:
            document = fitz.open(path)
            if document.needs_pass:
                document.close()
                raise InvalidResumeError("password-protected PDFs are not supported")
            if document.page_count == 0:
                document.close()
                raise InvalidResumeError("PDF contains no pages")

            pages: list[dict] = []
            full_parts: list[str] = []
            char_offset = 0
            try:
                for index, page in enumerate(document):
                    text = page.get_text("text") or ""
                    image_area = 0.0
                    for image in page.get_images(full=True):
                        for rect in page.get_image_rects(image[0]):
                            visible = rect & page.rect
                            if not visible.is_empty:
                                image_area += visible.get_area()
                    image_coverage = min(1.0, image_area / page.rect.get_area()) if page.rect.get_area() else 0.0
                    if index:
                        char_offset += 3  # separator: newline, form feed, newline
                    start = char_offset
                    full_parts.append(text)
                    char_offset += len(text)
                    pages.append(
                        {
                            "page_number": index + 1,
                            "text": text,
                            "native_text": text,
                            "extraction_method": "pymupdf",
                            "image_coverage": image_coverage,
                            "char_start": start,
                            "char_end": char_offset,
                        }
                    )
            finally:
                document.close()
        except InvalidResumeError:
            raise
        except (fitz.FileDataError, fitz.EmptyFileError, RuntimeError, ValueError, OSError) as exc:
            raise InvalidResumeError("PDF is invalid or could not be opened") from exc

        return {
            "document_type": "pdf",
            "page_count": len(pages),
            "extraction_method": "pymupdf",
            "pages": pages,
            "full_text": "\n\f\n".join(full_parts),
            "ocr_pages": [],
        }


pdf_service = PDFService()
