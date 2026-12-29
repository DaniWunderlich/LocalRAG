"""Tests for extended document ingestion: new formats, background queue and preview."""

import io
from pathlib import Path

import pytest

from rag.ingestion.parser import DefaultParser, extract_text
from rag.ingestion.queue import AsyncIndexQueue, IndexQueue
from tests.conftest import Harness, pdf_bytes

# ── Parser tests ─────────────────────────────────────────────────────────────


def test_parser_protocol_is_satisfied_by_default_parser() -> None:
    from rag.ingestion.parser import DocumentParser

    parser = DefaultParser()
    assert isinstance(parser, DocumentParser)


def test_html_parser_extracts_visible_text(tmp_path: Path) -> None:
    html = tmp_path / "page.html"
    html.write_text(
        "<html><head><style>body{color:red}</style></head><body>"
        "<h1>Title</h1><p>Content here.</p>"
        "<script>alert('x')</script></body></html>",
        encoding="utf-8",
    )
    pages = DefaultParser().parse(html, "text/html")
    full = " ".join(p.text for p in pages)
    assert "Title" in full
    assert "Content here" in full
    assert "alert" not in full
    assert "color:red" not in full


def test_csv_parser_includes_header_and_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "data.csv"
    csv_path.write_text("Name,Value\nAlice,42\nBob,99", encoding="utf-8")
    pages = DefaultParser().parse(csv_path, "text/csv")
    text = pages[0].text
    assert "Name" in text and "Value" in text
    assert "Alice" in text


def test_pdf_extraction_uses_extract_text_wrapper(tmp_path: Path) -> None:
    pdf_path = tmp_path / "release.pdf"
    pdf_path.write_bytes(pdf_bytes("The release is on Friday."))
    pages = extract_text(pdf_path, "application/pdf")
    assert any("Friday" in p.text for p in pages)


def test_pdf_image_only_raises_extraction_failed(tmp_path: Path) -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    pdf_path = tmp_path / "blank.pdf"
    pdf_path.write_bytes(buf.getvalue())
    with pytest.raises(Exception) as exc:
        extract_text(pdf_path, "application/pdf")
    assert "image" in str(exc.value).lower() or "readable" in str(exc.value).lower()


# ── Queue tests ───────────────────────────────────────────────────────────────


def test_inline_queue_indexes_immediately(harness: Harness) -> None:
    """InlineQueue (the default) should return an indexed document synchronously."""
    assert isinstance(harness.services.queue, IndexQueue)
    assert not isinstance(harness.services.queue, AsyncIndexQueue)
    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("test.txt", b"The release is on Friday.", "text/plain")},
    )
    assert response.status_code == 201
    assert response.json()["status"] == "indexed"


def test_cancel_queued_job(harness: Harness) -> None:
    """With the inline queue, cancel returns 409 (not queued)."""
    response = harness.client.post(
        "/api/v1/documents", files={"file": ("q.txt", b"Some text.", "text/plain")}
    )
    doc_id = response.json()["document_id"]
    cancel = harness.client.delete(f"/api/v1/documents/{doc_id}/jobs")
    assert cancel.status_code in {204, 409}


def test_retry_failed_document(harness: Harness) -> None:
    """Retry re-indexes a failed document."""
    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("retry.txt", b"The release is on Friday.", "text/plain")},
    )
    doc_id = response.json()["document_id"]
    from uuid import UUID

    meta = harness.services.registry.get(UUID(doc_id))
    assert meta is not None
    harness.services.registry.save(
        meta.model_copy(update={"status": "failed", "error": "oops", "chunk_count": 0})
    )
    retry = harness.client.post(f"/api/v1/documents/{doc_id}/retry")
    assert retry.status_code == 202
    assert retry.json()["status"] == "indexed"


def test_retry_indexed_document_returns_409(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/documents", files={"file": ("ok.txt", b"The release is on Friday.", "text/plain")}
    )
    doc_id = response.json()["document_id"]
    retry = harness.client.post(f"/api/v1/documents/{doc_id}/retry")
    assert retry.status_code == 409


# ── Preview tests ─────────────────────────────────────────────────────────────


def test_get_document_text_returns_pages(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("release.txt", b"The release is on Friday.", "text/plain")},
    )
    doc_id = response.json()["document_id"]
    text = harness.client.get(f"/api/v1/documents/{doc_id}/text")
    assert text.status_code == 200
    body = text.json()
    assert body["filename"] == "release.txt"
    assert any("Friday" in p["text"] for p in body["pages"])
    assert body["total_chars"] > 0


def test_get_document_chunks_returns_indexed_chunks(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("release.txt", b"The release is on Friday.", "text/plain")},
    )
    doc_id = response.json()["document_id"]
    chunks = harness.client.get(f"/api/v1/documents/{doc_id}/chunks")
    assert chunks.status_code == 200
    assert isinstance(chunks.json(), list)
    assert len(chunks.json()) > 0


def test_get_chunks_on_unindexed_document_returns_409(harness: Harness) -> None:
    from uuid import UUID

    response = harness.client.post(
        "/api/v1/documents",
        files={"file": ("q.txt", b"Some content.", "text/plain")},
    )
    doc_id = response.json()["document_id"]
    meta = harness.services.registry.get(UUID(doc_id))
    assert meta is not None
    harness.services.registry.save(meta.model_copy(update={"status": "queued"}))
    chunks = harness.client.get(f"/api/v1/documents/{doc_id}/chunks")
    assert chunks.status_code == 409


# ── Format upload tests ───────────────────────────────────────────────────────


def test_html_upload_is_accepted(harness: Harness) -> None:
    html = b"<html><body><h1>Test</h1><p>Some content here.</p></body></html>"
    response = harness.client.post(
        "/api/v1/documents", files={"file": ("test.html", html, "text/html")}
    )
    assert response.status_code == 201
    assert response.json()["status"] == "indexed"


def test_csv_upload_is_accepted(harness: Harness) -> None:
    csv = b"Name,Value\nAlice,42\nBob,99\nCharlie,77"
    response = harness.client.post(
        "/api/v1/documents", files={"file": ("data.csv", csv, "text/csv")}
    )
    assert response.status_code == 201
    assert response.json()["status"] == "indexed"
