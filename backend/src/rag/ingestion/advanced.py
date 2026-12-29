"""Bounded local OCR and explicitly selected Docling Serve extraction."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx
from pypdf import PdfReader

from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.parser import DefaultParser, _require_text, normalise
from rag.models import PageContent


def command(arguments: list[str], settings: Settings) -> bytes:
    try:
        return subprocess.run(
            arguments,
            check=True,
            capture_output=True,
            timeout=settings.ocr_timeout_seconds,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).stdout
    except FileNotFoundError:
        raise AppError(
            "Local OCR tools are unavailable. Install Tesseract and Poppler or configure Docling.",
            422,
            "ocr_unavailable",
        ) from None
    except subprocess.TimeoutExpired, subprocess.CalledProcessError:
        raise AppError("Local OCR failed or exceeded its time limit.", 422, "ocr_failed") from None


def image_text(path: Path, settings: Settings) -> list[PageContent]:
    from PIL import Image, ImageOps

    if not settings.ocr_enabled:
        raise AppError(
            "Enable local OCR or the Docling parser for image documents.", 422, "ocr_disabled"
        )
    pages = []
    try:
        with (
            Image.open(path) as image,
            tempfile.TemporaryDirectory(prefix="localrag-ocr-") as temporary,
        ):
            frames = getattr(image, "n_frames", 1)
            if frames > settings.ocr_max_pages:
                raise AppError("The image exceeds the configured OCR page limit.", 422, "ocr_limit")
            for index in range(frames):
                image.seek(index)
                if image.width * image.height > settings.ocr_max_pixels:
                    raise AppError(
                        "The image exceeds the configured OCR pixel limit.", 422, "ocr_limit"
                    )
                frame = ImageOps.exif_transpose(image).convert("RGB")
                frame.thumbnail((4000, 4000))
                prepared = Path(temporary) / "page.png"
                frame.save(prepared)
                text = normalise(
                    command(
                        [
                            settings.tesseract_command,
                            str(prepared),
                            "stdout",
                            "-l",
                            settings.ocr_languages,
                        ],
                        settings,
                    ).decode("utf-8")
                )
                if text:
                    pages.append(PageContent(page=index + 1, text=text))
    except AppError:
        raise
    except Exception:
        raise AppError("The image could not be decoded safely.", 422, "extraction_failed") from None
    return _require_text(pages)


class LocalParser:
    def __init__(self, settings: Settings):
        self.settings = settings

    def parse(self, path: Path, content_type: str) -> list[PageContent]:
        if content_type.startswith("image/"):
            return image_text(path, self.settings)
        if content_type != "application/pdf" or not self.settings.ocr_enabled:
            return DefaultParser().parse(path, content_type)
        try:
            reader = PdfReader(path)
            if reader.is_encrypted:
                raise AppError("Encrypted PDFs are not supported.", 422, "extraction_failed")
            if len(reader.pages) > self.settings.ocr_max_pages:
                raise AppError("The PDF exceeds the configured page limit.", 422, "ocr_limit")
            pages = []
            for number, page in enumerate(reader.pages, 1):
                text = normalise(page.extract_text() or "")
                if len(text.strip()) < 50 and len(page.images):
                    with tempfile.TemporaryDirectory(prefix="localrag-pdf-") as temporary:
                        prefix = Path(temporary) / "page"
                        command(
                            [
                                self.settings.pdf_render_command,
                                "-f",
                                str(number),
                                "-l",
                                str(number),
                                "-singlefile",
                                "-scale-to",
                                "4000",
                                "-png",
                                str(path),
                                str(prefix),
                            ],
                            self.settings,
                        )
                        text = "\n".join(
                            item.text
                            for item in image_text(prefix.with_suffix(".png"), self.settings)
                        )
                if text:
                    pages.append(PageContent(page=number, text=text))
            return _require_text(pages)
        except AppError:
            raise
        except Exception:
            raise AppError(
                "The PDF could not be parsed safely.", 422, "extraction_failed"
            ) from None


class DoclingParser:
    def __init__(self, settings: Settings):
        self.settings = settings

    def parse(self, path: Path, content_type: str) -> list[PageContent]:
        import mimetypes

        key = self.settings.docling_api_key.get_secret_value()
        try:
            with (
                httpx.Client(
                    base_url=str(self.settings.docling_url).rstrip("/"),
                    timeout=self.settings.docling_timeout_seconds,
                    trust_env=False,
                    headers={"X-Api-Key": key} if key else {},
                ) as client,
                path.open("rb") as file,
                client.stream(
                    "POST",
                    "/v1/convert/file",
                    files={
                        "files": (
                            "document" + (mimetypes.guess_extension(content_type) or ".bin"),
                            file,
                            content_type,
                        )
                    },
                    data={
                        "to_formats": "json",
                        "do_ocr": "true",
                        "image_export_mode": "placeholder",
                    },
                ) as response,
            ):
                response.raise_for_status()
                body = bytearray()
                for block in response.iter_bytes():
                    body.extend(block)
                    if len(body) > 64 * 1024**2:
                        raise AppError(
                            "The parser response exceeds the size limit.", 422, "parser_limit"
                        )
            result = json.loads(body)
            if result.get("status") != "success":
                raise AppError(
                    "Docling did not completely convert this document. The previous index was retained.",
                    422,
                    "docling_failed",
                )
            document = result["document"]["json_content"]
            if isinstance(document, str):
                document = json.loads(document)
            return self.pages(document)
        except AppError:
            raise
        except httpx.HTTPError, ValueError, KeyError, TypeError:
            raise AppError(
                "Docling is unavailable or returned invalid structured content.",
                422,
                "docling_unavailable",
            ) from None

    @staticmethod
    def pages(document: dict) -> list[PageContent]:
        pages, seen = [], set()
        section = None

        def visit(item):
            nonlocal section
            if "$ref" in item:
                reference = item["$ref"]
                if reference in seen:
                    return
                if len(seen) >= 100000:
                    raise AppError("Docling content exceeds the item limit.", 422, "parser_limit")
                seen.add(reference)
                parts = reference.split("/")
                if (
                    len(parts) != 3
                    or parts[0] != "#"
                    or parts[1] not in {"texts", "tables", "groups", "pictures"}
                ):
                    raise ValueError("Invalid document reference")
                item = document[parts[1]][int(parts[2])]
            text = item.get("text", "")
            if item.get("label") == "table":
                rows = item.get("data", {}).get("grid", [])
                text = "\n".join(
                    " | ".join(str(cell.get("text", "")) for cell in row) for row in rows
                )
            if item.get("label") in {"title", "section_header"}:
                section = text
            if text.strip():
                provenance = item.get("prov") or []
                page = provenance[0].get("page_no") if provenance else None
                if page is not None and (not isinstance(page, int) or page < 1):
                    raise ValueError("Invalid provenance")
                pages.append(PageContent(page=page, section=section, text=normalise(text)))
            for child in item.get("children", []):
                visit(child)

        body = document.get("body", {})
        if body.get("children"):
            visit(body)
        else:
            for kind in ("texts", "tables"):
                for item in document.get(kind, []):
                    visit(item)
        return _require_text(pages)


def parse_document(path: Path, content_type: str, settings: Settings) -> list[PageContent]:
    parser = (
        DoclingParser(settings) if settings.parser_provider == "docling" else LocalParser(settings)
    )
    return parser.parse(path, content_type)


def read_document(path, meta, settings):
    """Use exactly the parsed pages that produced this version's chunks."""
    cache = path.parent / "parsed" / f"{meta.document_id}.json"
    if cache.is_file():
        try:
            data = json.loads(cache.read_bytes())
            if data.get("sha256") == meta.sha256:
                return _require_text([PageContent.model_validate(page) for page in data["pages"]])
        except ValueError, KeyError, TypeError:
            pass
    return parse_document(path, meta.content_type, settings)
