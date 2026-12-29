"""Local filesystem synchronisation engine for document sources.

The engine scans a configured directory, compares discovered files against
previously synced records, and queues new or changed documents for indexing.
Deleted files are removed from the library (or kept, depending on on_delete).
"""

import asyncio
import fnmatch
import hashlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from rag.errors import AppError
from rag.ingestion.loader import CONTENT_TYPES
from rag.models import DocumentMeta, DocumentSource, SyncEvent, SyncRecord
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.storage.documents import DocumentRegistry, atomic_write
from rag.storage.knowledge_bases import KnowledgeBaseStore
from rag.storage.sources import SyncHistoryStore, SyncRecordStore

logger = logging.getLogger(__name__)

_SUPPORTED_EXTENSIONS = set(CONTENT_TYPES)


def _discover_files(root: Path, include: list[str], exclude: list[str]) -> list[Path]:
    """Return all supported files matching include and not matching exclude patterns."""
    if not root.is_dir():
        raise OSError(f"Source path is not a directory: {root}")
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        if path.suffix.lower() not in _SUPPORTED_EXTENSIONS:
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        if any(fnmatch.fnmatch(rel, pat) for pat in exclude):
            continue
        if include and not any(fnmatch.fnmatch(rel, pat) for pat in include):
            continue
        files.append(path)
    return files


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _ensure_kb_assignments(
    meta: DocumentMeta, kb_ids: list[UUID], registry: DocumentRegistry
) -> None:
    """Add any missing KB assignments without removing existing ones."""
    if not kb_ids:
        return
    missing = [k for k in kb_ids if k not in meta.knowledge_base_ids]
    if missing:
        registry.save(
            meta.model_copy(update={"knowledge_base_ids": list(meta.knowledge_base_ids) + missing})
        )


async def sync_source(
    source: DocumentSource,
    registry: DocumentRegistry,
    sync_records: SyncRecordStore,
    sync_history: SyncHistoryStore,
    kb_store: KnowledgeBaseStore,
    ollama: OllamaClient,
    qdrant: QdrantProvider,
    settings: Settings,  # type: ignore[name-defined]  # noqa: F821
) -> SyncEvent:
    """Synchronise one source and return the event record."""
    from rag.config import Settings  # noqa: PLC0415
    from rag.ingestion.indexer import index_document  # noqa: PLC0415

    assert isinstance(settings, Settings)

    started = datetime.now(UTC)
    added = changed = deleted = skipped = failed = 0
    error_msg: str | None = None
    status: str = "ok"

    try:
        root = Path(source.path)
        files = await asyncio.to_thread(
            _discover_files, root, source.include_patterns, source.exclude_patterns
        )
        file_rel_paths: set[str] = set()

        for file_path in files:
            rel_path = str(file_path.relative_to(root)).replace("\\", "/")
            file_rel_paths.add(rel_path)

            try:
                sha256 = await asyncio.to_thread(_hash_file, file_path)
            except OSError as exc:
                logger.warning("sync_hash_failed", extra={"path": rel_path, "error": str(exc)})
                failed += 1
                continue

            existing = sync_records.get(source.source_id, rel_path)

            if existing is not None and existing.sha256 == sha256:
                meta = registry.get(existing.document_id)
                if meta is not None:
                    _ensure_kb_assignments(meta, source.knowledge_base_ids, registry)
                skipped += 1
                continue

            content_type = CONTENT_TYPES.get(file_path.suffix.lower())
            if content_type is None:
                skipped += 1
                continue

            try:
                file_data = await asyncio.to_thread(file_path.read_bytes)
            except OSError as exc:
                logger.warning("sync_read_failed", extra={"path": rel_path, "error": str(exc)})
                failed += 1
                continue

            # Remove old vectors if this is a changed file
            if existing is not None:
                old_meta = registry.get(existing.document_id)
                if old_meta is not None and old_meta.in_library:
                    try:
                        registry.save(old_meta.model_copy(update={"status": "deleting"}))
                        await qdrant.delete_document(existing.document_id)
                        registry.file_path(existing.document_id).unlink(missing_ok=True)
                        registry.delete(existing.document_id)
                    except Exception as exc:
                        logger.warning(
                            "sync_cleanup_failed",
                            extra={"path": rel_path, "error": str(exc)},
                        )
                sync_records.delete(source.source_id, rel_path)

            # Reuse existing indexed content when hash matches another record
            existing_by_hash = registry.find_by_hash(sha256)
            if existing_by_hash is not None and existing_by_hash.status == "indexed":
                _ensure_kb_assignments(existing_by_hash, source.knowledge_base_ids, registry)
                sync_records.save(
                    SyncRecord(
                        source_id=source.source_id,
                        relative_path=rel_path,
                        document_id=existing_by_hash.document_id,
                        sha256=sha256,
                        synced_at=datetime.now(UTC),
                    )
                )
                skipped += 1
                continue

            doc_id = uuid4()
            kb_ids = list(source.knowledge_base_ids)
            if not kb_ids:
                kbs = kb_store.list()
                if kbs:
                    kb_ids = [kbs[0].knowledge_base_id]

            meta = DocumentMeta(
                document_id=doc_id,
                filename=file_path.name,
                content_type=content_type,
                size_bytes=len(file_data),
                sha256=sha256,
                uploaded_at=datetime.now(UTC),
                in_library=True,
                knowledge_base_ids=kb_ids,
            )
            registry.save(meta)
            storage_path = registry.file_path(doc_id)
            try:
                await asyncio.to_thread(atomic_write, storage_path, file_data)
            except OSError as exc:
                registry.save(meta.model_copy(update={"status": "failed", "error": str(exc)}))
                failed += 1
                continue

            try:
                await index_document(meta, registry, ollama, qdrant, settings)
            except AppError as exc:
                logger.warning("sync_index_failed", extra={"path": rel_path, "error": exc.message})
                failed += 1
                continue

            sync_records.save(
                SyncRecord(
                    source_id=source.source_id,
                    relative_path=rel_path,
                    document_id=doc_id,
                    sha256=sha256,
                    synced_at=datetime.now(UTC),
                )
            )
            if existing is not None:
                changed += 1
            else:
                added += 1

        # Handle deleted files
        for existing_record in sync_records.list_for_source(source.source_id):
            if existing_record.relative_path not in file_rel_paths:
                if source.on_delete == "remove":
                    doc_meta = registry.get(existing_record.document_id)
                    if doc_meta is not None and doc_meta.in_library:
                        try:
                            registry.save(doc_meta.model_copy(update={"status": "deleting"}))
                            await qdrant.delete_document(existing_record.document_id)
                            registry.file_path(existing_record.document_id).unlink(missing_ok=True)
                            registry.delete(existing_record.document_id)
                        except Exception as exc:
                            logger.warning(
                                "sync_delete_failed",
                                extra={"path": existing_record.relative_path, "error": str(exc)},
                            )
                sync_records.delete(source.source_id, existing_record.relative_path)
                deleted += 1

    except Exception as exc:
        error_msg = str(exc)
        status = "error"
        logger.error(
            "sync_source_failed",
            extra={"source_id": str(source.source_id), "error": error_msg},
        )

    if failed > 0 and status == "ok":
        status = "partial"

    event = SyncEvent(
        source_id=source.source_id,
        started_at=started,
        finished_at=datetime.now(UTC),
        status=status,
        added=added,
        changed=changed,
        deleted=deleted,
        skipped=skipped,
        failed=failed,
        error=error_msg,
    )
    sync_history.append(event)
    logger.info(
        "sync_completed",
        extra={
            "source_id": str(source.source_id),
            "added": added,
            "changed": changed,
            "deleted": deleted,
            "skipped": skipped,
            "failed": failed,
            "status": status,
        },
    )
    return event
