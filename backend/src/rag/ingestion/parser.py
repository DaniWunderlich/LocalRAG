"""Extract local document text with pluggable parser providers."""

import csv
import io
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol, runtime_checkable
from zipfile import ZipFile

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from rag.errors import AppError
from rag.models import PageContent

# ── Helpers ────────────────────────────────────────────────────────────────


def normalise(text: str) -> str:
    """Standardise line endings and horizontal whitespace, retaining paragraphs."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[^\S\n]+", " ", text)).strip()


class _HTMLTextExtractor(HTMLParser):
    """Collect visible text from HTML, skipping script/style blocks."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = False
        self._block_tags = {
            "p",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "li",
            "td",
            "th",
            "tr",
            "br",
            "section",
            "article",
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip = True
        if tag in self._block_tags:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def get_text(self) -> str:
        return normalise("".join(self._parts))


# ── Parser Protocol ─────────────────────────────────────────────────────────


@runtime_checkable
class DocumentParser(Protocol):
    """Interface for document text extraction providers."""

    def parse(self, file_path: Path, content_type: str) -> list[PageContent]:
        """Return one PageContent per logical page or section; never empty."""
        ...


# ── Default parser ──────────────────────────────────────────────────────────


class DefaultParser:
    """Built-in text extraction via pypdf, python-docx and stdlib parsers."""

    def parse(self, file_path: Path, content_type: str) -> list[PageContent]:
        try:
            return self._extract(file_path, content_type)
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "The document could not be read. Check its format and encoding.",
                422,
                "extraction_failed",
            ) from exc

    def _extract(self, file_path: Path, content_type: str) -> list[PageContent]:
        if content_type == "application/pdf":
            return _parse_pdf(file_path)
        if content_type.endswith("wordprocessingml.document"):
            return _parse_docx(file_path)
        if content_type == "text/html":
            return _parse_html(file_path)
        if content_type == "text/csv":
            return _parse_csv(file_path)
        if content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return _parse_xlsx(file_path)
        if (
            content_type
            == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ):
            return _parse_pptx(file_path)
        return _parse_text(file_path, content_type)


# ── Format-specific parsers ─────────────────────────────────────────────────


def _parse_pdf(path: Path) -> list[PageContent]:
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise AppError("Encrypted PDFs are not supported.", 422, "extraction_failed")
    pages: list[PageContent] = []
    image_only = 0
    for index, page in enumerate(reader.pages, 1):
        text = normalise(page.extract_text() or "")
        if text:
            pages.append(PageContent(page=index, text=text))
        else:
            image_only += 1
    if not pages:
        hint = (
            f"All {image_only} page(s) appear to be image-based. "
            "Enable the Docling parser for OCR support."
            if image_only
            else "No readable text was found."
        )
        raise AppError(hint, 422, "extraction_failed")
    if image_only:
        pages.append(
            PageContent(
                text=f"Note: {image_only} of {image_only + len(pages)} page(s) "
                "contain only images and were skipped. Enable the Docling parser for OCR."
            )
        )
    return pages


def _parse_docx(path: Path) -> list[PageContent]:
    with ZipFile(path) as archive:
        if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
            raise AppError("The expanded DOCX is too large.", 422, "extraction_failed")
    pages: list[PageContent] = []
    section: str | None = None
    for block in Document(str(path)).iter_inner_content():
        if isinstance(block, Paragraph):
            text = normalise(block.text)
            if block.style is not None and block.style.name.startswith("Heading"):
                section = text
        elif isinstance(block, Table):
            text = normalise(
                "\n".join(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            )
        else:
            continue
        pages.append(PageContent(section=section, text=text))
    return _merge_sections(_require_text(pages))


def _parse_html(path: Path) -> list[PageContent]:
    extractor = _HTMLTextExtractor()
    extractor.feed(path.read_text(encoding="utf-8-sig"))
    text = extractor.get_text()
    pages: list[PageContent] = []
    for paragraph in text.split("\n\n"):
        p = normalise(paragraph)
        if p:
            pages.append(PageContent(text=p))
    return _require_text(pages)


def _parse_csv(path: Path) -> list[PageContent]:
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        raise AppError("The CSV file is empty.", 422, "extraction_failed")
    header = " | ".join(rows[0])
    body = "\n".join(" | ".join(row) for row in rows[1:])
    return [PageContent(text=normalise(f"{header}\n{body}"))]


def _parse_xlsx(path: Path) -> list[PageContent]:
    try:
        from openpyxl import load_workbook  # noqa: PLC0415
    except ImportError as exc:
        raise AppError(
            "openpyxl is required to parse XLSX files.", 422, "extraction_failed"
        ) from exc
    wb = load_workbook(path, read_only=True, data_only=True)
    pages: list[PageContent] = []
    for sheet in wb.worksheets:
        rows = [[str(cell.value or "") for cell in row] for row in sheet.iter_rows()]
        if not rows:
            continue
        text = normalise("\n".join(" | ".join(row) for row in rows))
        if text:
            pages.append(PageContent(section=sheet.title, text=text))
    return _require_text(pages)


def _parse_pptx(path: Path) -> list[PageContent]:
    try:
        from pptx import Presentation  # noqa: PLC0415
    except ImportError as exc:
        raise AppError(
            "python-pptx is required to parse PPTX files.", 422, "extraction_failed"
        ) from exc
    prs = Presentation(str(path))
    pages: list[PageContent] = []
    for slide_num, slide in enumerate(prs.slides, 1):
        parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    t = normalise("".join(run.text for run in para.runs))
                    if t:
                        parts.append(t)
        if parts:
            pages.append(PageContent(page=slide_num, text="\n".join(parts)))
    return _require_text(pages)


def _parse_text(path: Path, content_type: str) -> list[PageContent]:
    text = normalise(path.read_text(encoding="utf-8-sig"))
    pages: list[PageContent] = []
    section: str | None = None
    for paragraph in text.split("\n\n"):
        if content_type == "text/markdown":
            heading = re.match(r"^#{1,6}\s+(.+)", paragraph)
            if heading:
                section = heading.group(1)
        pages.append(PageContent(section=section, text=paragraph))
    return _merge_sections(_require_text(pages))


def _require_text(pages: list[PageContent]) -> list[PageContent]:
    filled = [p for p in pages if p.text.strip()]
    if not filled:
        raise AppError(
            "No readable text was found in this document.",
            422,
            "extraction_failed",
        )
    return filled


def _merge_sections(pages: list[PageContent]) -> list[PageContent]:
    merged: list[PageContent] = []
    for page in pages:
        if merged and merged[-1].section == page.section:
            merged[-1] = merged[-1].model_copy(
                update={"text": merged[-1].text + "\n\n" + page.text}
            )
        else:
            merged.append(page)
    return merged


# ── Backward-compatible entry point ─────────────────────────────────────────

_default_parser = DefaultParser()


def extract_text(file_path: Path, content_type: str) -> list[PageContent]:
    """Backward-compatible wrapper; prefer instantiating DefaultParser directly."""
    return _default_parser.parse(file_path, content_type)
