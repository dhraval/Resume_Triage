from pathlib import Path

from docx import Document
from docx.document import Document as DocumentType
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.services.document_errors import InvalidResumeError


class DOCXService:
    def extract(self, path: Path) -> dict:
        try:
            document: DocumentType = Document(path)
            blocks: list[dict] = []
            full_parts: list[str] = []
            current_section: str | None = None
            paragraph_index = 0
            table_index = 0
            offset = 0

            for item in document.iter_inner_content():
                if isinstance(item, Paragraph):
                    value = item.text.strip()
                    if not value:
                        continue
                    style = getattr(item.style, "name", "") or ""
                    if style.lower().startswith("heading"):
                        current_section = value
                    blocks.append(
                        self._block(value, "paragraph", current_section, paragraph_index, offset)
                    )
                    full_parts.append(value)
                    offset += len(value) + 1
                    paragraph_index += 1
                    continue

                if isinstance(item, Table):
                    seen_cells: set[int] = set()
                    for row_index, row in enumerate(item.rows):
                        for cell_index, cell in enumerate(row.cells):
                            identity = id(cell._tc)
                            if identity in seen_cells:
                                continue
                            seen_cells.add(identity)
                            cell_text = "\n".join(p.text.strip() for p in cell.paragraphs if p.text.strip())
                            if not cell_text:
                                continue
                            blocks.append(
                                self._block(
                                    cell_text,
                                    "table_cell",
                                    current_section,
                                    paragraph_index,
                                    offset,
                                    table_index=table_index,
                                    row_index=row_index,
                                    cell_index=cell_index,
                                )
                            )
                            full_parts.append(cell_text)
                            offset += len(cell_text) + 1
                            paragraph_index += 1
                    table_index += 1
        except InvalidResumeError:
            raise
        except Exception as exc:
            raise InvalidResumeError("DOCX is corrupted or could not be opened") from exc

        return {
            "document_type": "docx",
            "page_count": None,
            "extraction_method": "python-docx",
            "sections": blocks,
            "full_text": "\n".join(full_parts),
        }

    @staticmethod
    def _block(
        value: str,
        block_type: str,
        section: str | None,
        paragraph_index: int,
        offset: int,
        **extra: int,
    ) -> dict:
        return {
            "text": value,
            "block_type": block_type,
            "section": section,
            "paragraph_index": paragraph_index,
            "char_start": offset,
            "char_end": offset + len(value),
            **extra,
        }


docx_service = DOCXService()
