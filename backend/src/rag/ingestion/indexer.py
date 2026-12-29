"""Index immutable originals with durable progress and compensating cleanup."""

import asyncio
import json
import logging
from datetime import UTC, datetime

from rag.errors import AppError
from rag.ingestion.advanced import parse_document
from rag.ingestion.chunker import chunk_pages
from rag.storage.documents import atomic_write

logger = logging.getLogger(__name__)


def document_dates(path, content_type):
    """Use embedded dates only when available; unknown dates stay unset."""
    try:
        if content_type == "application/pdf":
            from pypdf import PdfReader

            data = PdfReader(path).metadata
            created, modified = data.creation_date, data.modification_date
        elif content_type.endswith("wordprocessingml.document"):
            from docx import Document

            data = Document(path).core_properties
            created, modified = data.created, data.modified
        elif content_type.endswith("spreadsheetml.sheet"):
            from openpyxl import load_workbook

            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                created, modified = workbook.properties.created, workbook.properties.modified
            finally:
                workbook.close()
        elif content_type.endswith("presentationml.presentation"):
            from pptx import Presentation

            data = Presentation(path).core_properties
            created, modified = data.created, data.modified
        else:
            return {}
        return {
            key: value.replace(tzinfo=UTC) if value.tzinfo is None else value
            for key, value in (("created_at", created), ("modified_at", modified))
            if value is not None
        }
    except Exception:
        return {}


async def index_document(meta, registry, ollama, qdrant, settings):
    async with registry.document_lock(meta.document_id):
        current = registry.get(meta.document_id)
        if current is None or current.status == "deleting":
            raise AppError("Document is being removed.", 409, "document_deleting")
        if current.status == "indexed" and meta.status != "indexed":
            return current
        if current.status == "cancelled" and meta.status not in {"cancelled", "queued"}:
            raise AppError("Indexing was cancelled.", 409, "index_cancelled")
        task = asyncio.create_task(_index(current, registry, ollama, qdrant, settings))
        registry.index_tasks[meta.document_id] = task
        try:
            return await task
        finally:
            registry.index_tasks.pop(meta.document_id, None)


async def _index(meta, registry, ollama, qdrant, settings):
    def update(**fields):
        current = registry.get(meta.document_id)
        if current is None or current.status == "deleting":
            raise AppError("Document is being removed.", 409, "document_deleting")
        result = current.model_copy(update=fields)
        registry.save(result)
        return result

    try:
        update(status="processing", stage="parsing", progress=5, error=None)
        pages = await asyncio.to_thread(
            parse_document, registry.file_path(meta.document_id), meta.content_type, settings
        )
        dates = await asyncio.to_thread(
            document_dates, registry.file_path(meta.document_id), meta.content_type
        )
        cache = registry.path / "parsed"
        cache.mkdir(exist_ok=True)
        atomic_write(
            cache / f"{meta.document_id}.json",
            json.dumps(
                {
                    "sha256": meta.sha256,
                    "parser_provider": settings.parser_provider,
                    "pages": [page.model_dump() for page in pages],
                }
            ).encode(),
        )
        update(stage="chunking", progress=15, parser_provider=settings.parser_provider, **dates)
        chunks = await asyncio.to_thread(
            chunk_pages,
            pages,
            settings.rag_chunk_size,
            settings.rag_chunk_overlap,
            settings.chunking_strategy,
        )
        info = await ollama.model_info(settings.ollama_embedding_model, "embedding")
        await qdrant.delete_document(meta.document_id)
        can_create = not any(
            item.status == "indexed" for item in getattr(registry, "raw", registry).list()
        )
        for offset in range(0, len(chunks), 32):
            update(stage="embedding", progress=20 + int(75 * offset / max(len(chunks), 1)))
            batch = chunks[offset : offset + 32]
            vectors = await ollama.embed(info.name, [chunk.text for chunk in batch])
            if not await qdrant.ensure_collection(info, len(vectors[0]), create=can_create):
                raise AppError(
                    "The document index is missing. Rebuild it from the original documents.",
                    409,
                    "index_missing",
                )
            can_create = False
            await qdrant.upsert_chunks(meta, batch, vectors, info)
        current = await ollama.model_info(settings.ollama_embedding_model, "embedding")
        if current.digest != info.digest:
            raise AppError(
                "The embedding model changed during indexing. Retry the upload.",
                409,
                "embedding_mismatch",
            )
        result = update(
            status="indexed",
            stage="complete",
            progress=100,
            chunk_count=len(chunks),
            embedding_model=info.name,
            embedding_digest=info.digest,
            indexed_at=datetime.now(UTC),
        )
        logger.info(
            "document_indexed",
            extra={"document_id": str(meta.document_id), "chunk_count": len(chunks)},
        )
        return result
    except asyncio.CancelledError:
        message = None
        try:
            await qdrant.delete_document(meta.document_id)
        except AppError:
            message = (
                "Index cleanup is pending. Retry indexing or deletion when Qdrant is available."
            )
        finally:
            if registry.get(meta.document_id):
                update(
                    status="cancelled", stage="cancelled", progress=0, chunk_count=0, error=message
                )
        raise
    except Exception as exc:
        error = exc if isinstance(exc, AppError) else AppError("Document indexing failed.")
        cleanup_failed = False
        try:
            await qdrant.delete_document(meta.document_id)
        except AppError:
            cleanup_failed = True
        message = error.message
        if cleanup_failed:
            message += (
                " Index cleanup is pending; retry the upload or deletion when Qdrant is available."
            )
        if registry.get(meta.document_id) and registry.get(meta.document_id).status != "deleting":
            update(status="failed", stage="failed", progress=0, error=message, chunk_count=0)
        logger.warning(
            "document_indexing_failed",
            extra={
                "document_id": str(meta.document_id),
                "error_code": error.code,
                "cleanup_pending": cleanup_failed,
            },
        )
        raise error from exc
