"""Document upload, inspection, preview and deletion through the ingestion pipeline."""

import asyncio
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Response, UploadFile
from pydantic import BaseModel

from rag.errors import AppError
from rag.ingestion.loader import load_document
from rag.ingestion.parser import extract_text
from rag.models import DocumentMeta, PageContent
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])
Bundle = Annotated[Services, Depends(get_services)]
logger = logging.getLogger(__name__)


class DocumentText(BaseModel):
    """Extracted page content for document preview."""

    document_id: UUID
    filename: str
    pages: list[PageContent]
    total_chars: int


@router.post("", response_model=DocumentMeta, status_code=201)
async def upload_document(services: Bundle, file: Annotated[UploadFile, File()]) -> DocumentMeta:
    """Index via queue; assign to default KB. Identical uploads reuse existing records."""
    try:
        meta = await load_document(file, services.registry, services.settings)
        logger.info(
            "document_uploaded",
            extra={"document_id": str(meta.document_id), "size_bytes": meta.size_bytes},
        )
        if not meta.knowledge_base_ids:
            default_kb = services._ensure_default_kb()
            meta = meta.model_copy(update={"knowledge_base_ids": [default_kb.knowledge_base_id]})
            services.registry.save(meta)
        if meta.status == "indexed":
            return meta
        return await services.queue.enqueue(
            meta.document_id,
            services.registry,
            services.ollama,
            services.qdrant,
            services.settings,
        )
    finally:
        await file.close()


@router.get("", response_model=list[DocumentMeta])
async def list_documents(services: Bundle) -> list[DocumentMeta]:
    """Include failed and queued documents so users can retry or remove them."""
    return [meta for meta in services.registry.list() if meta.in_library]


@router.get("/{document_id}", response_model=DocumentMeta)
async def get_document(document_id: UUID, services: Bundle) -> DocumentMeta:
    """Look up a document without depending on the vector database."""
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    return meta


@router.post("/{document_id}/retry", response_model=DocumentMeta, status_code=202)
async def retry_document(document_id: UUID, services: Bundle) -> DocumentMeta:
    """Re-queue a failed or cancelled document for indexing."""
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    services.require_write(services.registry, document_id)
    if meta.status not in {"failed", "cancelled"}:
        raise AppError("Only failed or cancelled documents can be retried.", 409, "invalid_status")
    return await services.queue.enqueue(
        document_id,
        services.registry,
        services.ollama,
        services.qdrant,
        services.settings,
    )


@router.delete("/{document_id}/jobs", status_code=204)
async def cancel_indexing(document_id: UUID, services: Bundle) -> Response:
    """Cancel a queued indexing job. Has no effect if the job is already processing."""
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    services.require_write(services.registry, document_id)
    cancelled = await services.queue.cancel(document_id, services.registry)
    if not cancelled and meta.status != "cancelled":
        raise AppError("This document is not queued for indexing.", 409, "not_queued")
    return Response(status_code=204)


@router.get("/{document_id}/text", response_model=DocumentText)
async def get_document_text(document_id: UUID, services: Bundle) -> DocumentText:
    """Return the extracted page text for document preview."""
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    file_path = services.registry.file_path(document_id)
    if not file_path.exists():
        raise AppError("The original file is no longer available.", 404, "file_not_found")
    pages = await asyncio.to_thread(extract_text, file_path, meta.content_type)
    return DocumentText(
        document_id=document_id,
        filename=meta.filename,
        pages=pages,
        total_chars=sum(len(p.text) for p in pages),
    )


@router.get("/{document_id}/chunks")
async def get_document_chunks(document_id: UUID, services: Bundle) -> list[dict]:
    """Return all indexed chunks for a document from Qdrant."""
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    if meta.status != "indexed":
        raise AppError("Document is not yet indexed.", 409, "not_indexed")
    return await services.qdrant.fetch_document_chunks(document_id)


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: UUID, services: Bundle) -> Response:
    """Hide the document, remove vectors and original, then remove its metadata."""
    meta = await get_document(document_id, services)
    services.registry.save(meta.model_copy(update={"status": "deleting"}))
    await services.qdrant.delete_document(document_id)
    services.registry.file_path(document_id).unlink(missing_ok=True)
    services.registry.delete(document_id)
    services.prune_missing_attachments()
    logger.info("document_deleted", extra={"document_id": str(document_id)})
    return Response(status_code=204)
