"""Document upload, inspection, preview and deletion through the ingestion pipeline."""

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from rag.errors import AppError
from rag.ingestion.advanced import read_document
from rag.ingestion.loader import load_document
from rag.models import DocumentMeta, DocumentUpdate, PageContent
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
            meta = meta.model_copy(
                update={
                    "knowledge_base_ids": [default_kb.knowledge_base_id],
                    "manual_knowledge_base_ids": [default_kb.knowledge_base_id],
                }
            )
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
async def list_documents(
    services: Bundle,
    filename: str = "",
    tag: str | None = None,
    content_type: str | None = None,
    status: str | None = None,
    knowledge_base_id: UUID | None = None,
    source_id: UUID | None = None,
    imported_after: datetime | None = None,
    imported_before: datetime | None = None,
    min_bytes: int = Query(default=0, ge=0),
    max_bytes: int | None = Query(default=None, ge=0),
) -> list[DocumentMeta]:
    """Include failed and queued documents so users can retry or remove them."""
    if imported_after is not None and imported_after.tzinfo is None:
        imported_after = imported_after.replace(tzinfo=UTC)
    if imported_before is not None and imported_before.tzinfo is None:
        imported_before = imported_before.replace(tzinfo=UTC)
    return [
        meta
        for meta in services.registry.list()
        if meta.in_library
        and filename.casefold() in meta.filename.casefold()
        and (tag is None or tag.casefold() in {item.casefold() for item in meta.tags})
        and (content_type is None or meta.content_type == content_type)
        and (status is None or meta.status == status)
        and (knowledge_base_id is None or knowledge_base_id in meta.knowledge_base_ids)
        and (source_id is None or source_id in meta.source_ids)
        and (imported_after is None or meta.uploaded_at.timestamp() >= imported_after.timestamp())
        and (imported_before is None or meta.uploaded_at.timestamp() <= imported_before.timestamp())
        and meta.size_bytes >= min_bytes
        and (max_bytes is None or meta.size_bytes <= max_bytes)
    ]


@router.get("/stats")
async def document_statistics(services: Bundle) -> dict:
    documents = [meta for meta in services.registry.list() if meta.in_library]
    return {
        "documents": len(documents),
        "bytes": sum(meta.size_bytes for meta in documents),
        "chunks": sum(meta.chunk_count for meta in documents),
        "statuses": dict(Counter(meta.status for meta in documents)),
        "types": dict(Counter(meta.content_type for meta in documents)),
        "tags": dict(Counter(tag for meta in documents for tag in meta.tags)),
    }


@router.patch("/{document_id}", response_model=DocumentMeta)
async def update_document(document_id: UUID, payload: DocumentUpdate, services: Bundle):
    services.require_write(services.registry, document_id)
    meta = await get_document(document_id, services)
    updates = {}
    if payload.tags is not None:
        tags = [tag.strip() for tag in payload.tags]
        if any(not tag or len(tag) > 64 or any(ord(char) < 32 for char in tag) for tag in tags):
            raise AppError(
                "Tags need 1-64 characters without control characters.", 422, "invalid_tags"
            )
        updates["tags"] = list(dict((tag.casefold(), tag) for tag in tags).values())
    if payload.knowledge_base_ids is not None:
        for key in payload.knowledge_base_ids:
            services.require_write(services.kb_store, key)
            if services.kb_store.get(key) is None:
                raise AppError("Knowledge base not found.", 404, "kb_not_found")
        manual = list(dict.fromkeys(payload.knowledge_base_ids))
        contributed = [
            key
            for record in services.sync_records.list_for_document(document_id)
            for key in record.knowledge_base_ids
        ]
        updates.update(
            manual_knowledge_base_ids=manual,
            knowledge_base_ids=list(dict.fromkeys(manual + contributed)),
        )
    result = meta.model_copy(update=updates)
    services.registry.save(result)
    return result


@router.get("/{document_id}/original")
async def original_document(document_id: UUID, services: Bundle):
    meta = await get_document(document_id, services)
    path = services.registry.file_path(document_id)
    if not path.is_file():
        raise AppError("The original file is no longer available.", 404, "file_not_found")
    return FileResponse(
        path,
        filename=meta.filename,
        media_type=meta.content_type,
        content_disposition_type="inline"
        if meta.content_type in {"application/pdf", "image/png", "image/jpeg"}
        else "attachment",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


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
    pages = await asyncio.to_thread(read_document, file_path, meta, services.settings)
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
    services.require_write(services.registry, document_id)
    if meta.status in {"processing", "queued"} and not await services.queue.cancel(
        document_id, services.registry
    ):
        raise AppError("Wait for indexing before deleting this document.", 409, "indexing_active")
    async with services.registry.document_lock(document_id):
        services.registry.save(meta.model_copy(update={"status": "deleting"}))
        await services.qdrant.delete_document(document_id)
        services.registry.file_path(document_id).unlink(missing_ok=True)
        (services.registry.path / "parsed" / f"{document_id}.json").unlink(missing_ok=True)
        services.registry.delete(document_id)
    services.prune_missing_attachments()
    logger.info("document_deleted", extra={"document_id": str(document_id)})
    return Response(status_code=204)
