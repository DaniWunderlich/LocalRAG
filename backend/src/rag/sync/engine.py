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
from uuid import uuid4

from rag.errors import AppError
from rag.ingestion.loader import CONTENT_TYPES
from rag.models import DocumentMeta, SyncEvent, SyncRecord
from rag.storage.documents import atomic_write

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


def read_original(path, root, limit):
    if not path.resolve().is_relative_to(root.resolve()):
        raise AppError("A source file left its approved directory.", 403, "source_path_forbidden")
    with path.open("rb") as file:
        before = __import__("os").fstat(file.fileno())
        if before.st_size > limit:
            raise AppError("A source file exceeds the upload size limit.", 413, "file_too_large")
        data = file.read(limit + 1)
        after = __import__("os").fstat(file.fileno())
    if len(data) > limit:
        raise AppError("A source file exceeds the upload size limit.", 413, "file_too_large")
    if not data or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
        raise AppError(
            "A source file changed while being read or is empty. Retry synchronization.",
            409,
            "source_changed",
        )
    return data, after


async def sync_source(
    source, registry, sync_records, sync_history, kb_store, ollama, qdrant, settings
):
    """Index a replacement before moving its binding; never destroy shared versions."""
    from rag.ingestion.indexer import index_document
    from rag.sync.references import reconcile_document

    started = datetime.now(UTC)
    counts = dict(added=0, changed=0, deleted=0, skipped=0, failed=0)
    error, status = None, "ok"
    try:
        root = Path(source.path)
        files = await asyncio.to_thread(
            _discover_files, root, source.include_patterns, source.exclude_patterns
        )
        discovered = set()
        for path in files:
            relative = path.relative_to(root).as_posix()
            discovered.add(relative)
            try:
                data, stat = await asyncio.to_thread(
                    read_original, path, root, settings.max_upload_bytes
                )
                sha = hashlib.sha256(data).hexdigest()
                owner = getattr(getattr(registry, "principal", None), "user_id", "local")
                async with registry.content_lock(f"{owner}:{sha}"):
                    old = sync_records.get(source.source_id, relative)
                    old_meta = registry.get(old.document_id) if old else None
                    kb_ids = source.knowledge_base_ids
                    if not kb_ids:
                        kb_ids = [kb.knowledge_base_id for kb in kb_store.list()[:1]]
                    for key in kb_ids:
                        if hasattr(kb_store, "require_write"):
                            kb_store.require_write(key)
                    meta = registry.find_by_hash(sha)
                    if old and old.sha256 == sha and old_meta and old_meta.status == "indexed":
                        meta = old_meta
                    reused = meta is not None and meta.status == "indexed"
                    version = (
                        old.version + 1 if old and old.sha256 != sha else old.version if old else 1
                    )
                    if not reused:
                        if meta is None or meta.status == "deleting":
                            meta = DocumentMeta(
                                document_id=uuid4(),
                                filename=path.name,
                                content_type=CONTENT_TYPES[path.suffix.lower()],
                                size_bytes=len(data),
                                sha256=sha,
                                uploaded_at=datetime.now(UTC),
                                modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
                                created_at=datetime.fromtimestamp(stat.st_birthtime, UTC)
                                if hasattr(stat, "st_birthtime")
                                else None,
                                knowledge_base_ids=kb_ids,
                                manual_knowledge_base_ids=[],
                                source_managed=True,
                                version=version,
                                supersedes=old.document_id if old else None,
                            )
                            registry.save(meta)
                            atomic_write(registry.file_path(meta.document_id), data)
                        try:
                            await index_document(meta, registry, ollama, qdrant, settings)
                        except asyncio.CancelledError:
                            if asyncio.current_task().cancelling():
                                raise
                            raise AppError(
                                "Indexing was cancelled. The previous source binding was retained.",
                                409,
                                "index_cancelled",
                            ) from None
                        meta = registry.get(meta.document_id)
                    record = SyncRecord(
                        source_id=source.source_id,
                        relative_path=relative,
                        document_id=meta.document_id,
                        sha256=sha,
                        synced_at=datetime.now(UTC),
                        knowledge_base_ids=kb_ids,
                        version=version,
                        previous_document_id=old.document_id
                        if old and old.document_id != meta.document_id
                        else old.previous_document_id
                        if old
                        else None,
                    )
                    sync_records.save(record)
                    try:
                        await reconcile_document(
                            meta.document_id, registry, sync_records, kb_store, qdrant
                        )
                    except Exception:
                        if old:
                            sync_records.save(old)
                        else:
                            sync_records.delete(source.source_id, relative)
                        raise
                    if (
                        record.previous_document_id
                        and record.previous_document_id != meta.document_id
                    ):
                        await reconcile_document(
                            record.previous_document_id, registry, sync_records, kb_store, qdrant
                        )
                    if old and old.sha256 != sha:
                        counts["changed"] += 1
                    elif reused:
                        counts["skipped"] += 1
                    else:
                        counts["added"] += 1
            except Exception as exc:
                counts["failed"] += 1
                error = (
                    exc.message
                    if isinstance(exc, AppError)
                    else "A source file could not be synchronized. Check its permissions and storage."
                )
                logger.warning("sync_file_failed", extra={"error_type": type(exc).__name__})
        for old in sync_records.list_for_source(source.source_id):
            if old.relative_path not in discovered:
                try:
                    sync_records.delete(source.source_id, old.relative_path)
                    await reconcile_document(
                        old.document_id,
                        registry,
                        sync_records,
                        kb_store,
                        qdrant,
                        keep=source.on_delete == "keep",
                    )
                    counts["deleted"] += 1
                except Exception as exc:
                    counts["failed"] += 1
                    error = (
                        exc.message
                        if isinstance(exc, AppError)
                        else "A removed source file could not be cleaned up. Its original was retained."
                    )
    except Exception as exc:
        error = (
            exc.message
            if isinstance(exc, AppError)
            else "The source directory could not be scanned. Check its path and permissions."
        )
        status = "error"
        logger.warning("sync_source_failed", extra={"error_type": type(exc).__name__})
    if counts["failed"] and status == "ok":
        status = "partial"
    event = SyncEvent(
        source_id=source.source_id,
        started_at=started,
        finished_at=datetime.now(UTC),
        status=status,
        error=error,
        **counts,
    )
    sync_history.append(event)
    return event
