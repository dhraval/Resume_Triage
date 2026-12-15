from pathlib import Path
from typing import Any

import pymupdf as fitz


class OCRService:
    def __init__(self) -> None:
        self._engine: Any | None = None

    def _get_engine(self):
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:
                raise RuntimeError("RapidOCR dependency is not installed") from exc
            self._engine = RapidOCR()
        return self._engine

    def extract_page(self, pdf_path: Path, page_index: int, staging_dir: Path) -> tuple[str, float | None]:
        image_path = staging_dir / f"ocr-{page_index + 1}.png"
        try:
            with fitz.open(pdf_path) as document:
                page = document.load_page(page_index)
                page.get_pixmap(dpi=200, alpha=False).save(image_path)
            result = self._get_engine()(str(image_path))
            rows = result[0] if isinstance(result, tuple) else result
            if not rows:
                return "", None
            text_parts: list[str] = []
            confidences: list[float] = []
            for row in rows:
                if len(row) >= 2 and row[1]:
                    text_parts.append(str(row[1]))
                    if len(row) >= 3:
                        try:
                            confidences.append(float(row[2]))
                        except (TypeError, ValueError):
                            pass
            confidence = sum(confidences) / len(confidences) if confidences else None
            return "\n".join(text_parts), confidence
        finally:
            image_path.unlink(missing_ok=True)


ocr_service = OCRService()
