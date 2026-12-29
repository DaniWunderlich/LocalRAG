"""Real local OCR in the backend image and the structured Docling HTTP contract."""

import io
import shutil
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter

from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.advanced import DoclingParser, parse_document
from tests.conftest import pdf_bytes


def scanned_page():
    image = Image.new("RGB", (1700, 800), "white")
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 56)
    draw = ImageDraw.Draw(image)
    draw.text((80, 100), "Project CERES-73", fill="black", font=font)
    draw.text((80, 240), "The release is on Friday.", fill="black", font=font)
    draw.text((80, 380), "Owner: Ada Keller.", fill="black", font=font)
    return image


@pytest.mark.skipif(
    not (
        shutil.which("tesseract")
        and shutil.which("pdftoppm")
        and Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").exists()
    ),
    reason="Run in the OCR-enabled Linux backend test image",
)
def test_real_ocr_mixed_pdf_and_private_image_preserve_page_sources(harness):
    h = harness
    image = scanned_page()
    scan = io.BytesIO()
    image.save(scan, format="PDF", resolution=150)
    writer = PdfWriter()
    writer.append(io.BytesIO(pdf_bytes("Monday workshop")))
    writer.append(io.BytesIO(scan.getvalue()))
    mixed = io.BytesIO()
    writer.write(mixed)
    response = h.client.post(
        "/api/v1/documents", files={"file": ("mixed.pdf", mixed.getvalue(), "application/pdf")}
    )
    assert response.status_code == 201 and response.json()["status"] == "indexed", response.text
    key = response.json()["document_id"]
    pages = h.client.get(f"/api/v1/documents/{key}/text").json()["pages"]
    assert pages[0]["page"] == 1 and "Monday" in pages[0]["text"]
    assert pages[1]["page"] == 2 and "Friday" in pages[1]["text"]
    chunks = h.client.get(f"/api/v1/documents/{key}/chunks").json()
    assert any(chunk["page"] == 2 and "Friday" in chunk["text"] for chunk in chunks)
    png = io.BytesIO()
    image.save(png, format="PNG")
    chat = h.client.post("/api/v1/conversations", json={"model": "chat:test"}).json()[
        "conversation_id"
    ]
    response = h.client.post(
        f"/api/v1/conversations/{chat}/documents",
        files={"file": ("scan.png", png.getvalue(), "image/png")},
    )
    assert response.status_code == 201 and response.json()["status"] == "indexed", response.text
    original = h.client.get(f"/api/v1/documents/{response.json()['document_id']}/original")
    assert original.content == png.getvalue()


def test_ocr_limits_and_disabled_mode_fail_before_external_process(tmp_path):
    path = tmp_path / "large.png"
    Image.new("RGB", (1100, 1100), "white").save(path)
    settings = Settings(_env_file=None, ocr_max_pixels=1000000)
    with patch("rag.ingestion.advanced.command") as command, pytest.raises(AppError) as error:
        parse_document(path, "image/png", settings)
    assert error.value.code == "ocr_limit"
    command.assert_not_called()
    with pytest.raises(AppError) as error:
        parse_document(path, "image/png", settings.model_copy(update={"ocr_enabled": False}))
    assert error.value.code == "ocr_disabled"


def test_docling_upload_contract_tables_reading_order_and_page_provenance(tmp_path):
    path = tmp_path / "document.pdf"
    path.write_bytes(b"synthetic-private-upload")
    document = {
        "body": {
            "children": [{"$ref": "#/texts/0"}, {"$ref": "#/tables/0"}, {"$ref": "#/texts/1"}]
        },
        "texts": [
            {"label": "section_header", "text": "Maintenance", "prov": [{"page_no": 2}]},
            {"label": "text", "text": "Friday release", "prov": [{"page_no": 3}]},
        ],
        "tables": [
            {
                "label": "table",
                "prov": [{"page_no": 2}],
                "data": {
                    "grid": [
                        [{"text": "Product"}, {"text": "Limit"}],
                        [{"text": "ARC-19"}, {"text": "275"}],
                    ]
                },
            }
        ],
    }

    def respond(request):
        assert request.url.path == "/v1/convert/file"
        assert request.headers["X-Api-Key"] == "synthetic-parser-key"
        assert b'name="files"' in request.content and b"synthetic-private-upload" in request.content
        assert b'name="to_formats"' in request.content and b"json" in request.content
        return httpx.Response(
            200, json={"status": "success", "document": {"json_content": document}}
        )

    client = httpx.Client
    with patch(
        "rag.ingestion.advanced.httpx.Client",
        side_effect=lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)),
    ):
        pages = DoclingParser(
            Settings(_env_file=None, docling_api_key="synthetic-parser-key")
        ).parse(path, "application/pdf")
    assert [page.page for page in pages] == [2, 2, 3]
    assert pages[1].section == "Maintenance" and "ARC-19 | 275" in pages[1].text


@pytest.mark.parametrize("status", ["partial_success", "failure"])
def test_docling_partial_conversion_and_upstream_bodies_are_not_accepted(tmp_path, status):
    path = tmp_path / "input.pdf"
    path.write_bytes(b"synthetic")
    client = httpx.Client

    def respond(request):
        return httpx.Response(
            200,
            json={
                "status": status,
                "errors": ["PRIVATE-UPSTREAM-DETAIL"],
                "document": {"json_content": {}},
            },
        )

    with (
        patch(
            "rag.ingestion.advanced.httpx.Client",
            side_effect=lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)),
        ),
        pytest.raises(AppError) as error,
    ):
        DoclingParser(Settings(_env_file=None)).parse(path, "application/pdf")
    assert "PRIVATE-UPSTREAM-DETAIL" not in str(error.value)
