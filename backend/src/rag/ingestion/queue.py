"""Persistent background job queue for document indexing.

IndexQueue is the default: it processes jobs inline (synchronously) so that
existing tests and simple deployments work without configuration.

AsyncIndexQueue starts background worker tasks and processes jobs concurrently
up to max_workers.  It is used in the production lifespan.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from uuid import UUID

from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.indexer import index_document
from rag.models import DocumentMeta
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.storage.documents import DocumentRegistry

logger = logging.getLogger(__name__)


@dataclass
class IndexQueue:
    """Inline queue: each enqueue call processes the job before returning.

    Used by default in Services so that all existing tests stay synchronous.
    """

    _active: set[UUID] = field(default_factory=set, init=False)

    async def enqueue(
        self,
        document_id: UUID,
        registry: DocumentRegistry,
        ollama: OllamaClient,
        qdrant: QdrantProvider,
        settings: Settings,
        *,
        force: bool = False,
    ) -> DocumentMeta:
        """Index immediately and return the final metadata."""
        meta = registry.get(document_id)
        if meta is None:
            raise AppError("Document not found.", 404, "document_not_found")
        if meta.status == "indexed" and not force:
            return meta
        if document_id in self._active or document_id in registry.index_tasks:
            return meta
        processing = meta.model_copy(
            update={"status": "processing", "error": None, "chunk_count": 0}
        )
        registry.save(processing)
        self._active.add(document_id)
        try:
            return await index_document(processing, registry, ollama, qdrant, settings)
        finally:
            self._active.discard(document_id)

    async def cancel(self, document_id: UUID, registry: DocumentRegistry) -> bool:
        task = registry.index_tasks.get(document_id)
        if task is None:
            return False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        current = registry.get(document_id)
        if current and current.status in {"queued", "processing"}:
            registry.save(
                current.model_copy(
                    update={"status": "cancelled", "stage": "cancelled", "progress": 0}
                )
            )
        return True

    async def start(
        self,
        registry: DocumentRegistry,
        ollama: OllamaClient,
        qdrant: QdrantProvider,
        settings: Settings,
        max_workers: int = 2,
    ) -> None:
        """No-op for inline queue."""

    async def stop(self) -> None:
        """No-op for inline queue."""


@dataclass
class AsyncIndexQueue(IndexQueue):
    """Background queue: processes documents concurrently in separate asyncio tasks."""

    _queue: asyncio.Queue[UUID] = field(default_factory=asyncio.Queue, init=False)
    _cancelled: set[UUID] = field(default_factory=set, init=False)
    _workers: list[asyncio.Task[None]] = field(default_factory=list, init=False)
    _registry: DocumentRegistry | None = field(default=None, init=False)
    _ollama: OllamaClient | None = field(default=None, init=False)
    _qdrant: QdrantProvider | None = field(default=None, init=False)
    _settings: Settings | None = field(default=None, init=False)
    _scheduled: set[UUID] = field(default_factory=set, init=False)
    _running: dict[UUID, asyncio.Task] = field(default_factory=dict, init=False)

    async def enqueue(
        self,
        document_id: UUID,
        registry: DocumentRegistry,
        ollama: OllamaClient,
        qdrant: QdrantProvider,
        settings: Settings,
        *,
        force: bool = False,
    ) -> DocumentMeta:
        """Mark as queued and schedule for background processing."""
        meta = registry.get(document_id)
        if meta is None:
            raise AppError("Document not found.", 404, "document_not_found")
        if meta.status == "indexed" and not force:
            return meta
        if document_id in self._running or document_id in registry.index_tasks:
            return meta
        queued = meta.model_copy(
            update={
                "status": "queued",
                "stage": "queued",
                "progress": 0,
                "error": None,
                "chunk_count": 0,
            }
        )
        registry.save(queued)
        self._cancelled.discard(document_id)
        await self.enqueue_id(document_id)
        logger.info("document_queued", extra={"document_id": str(document_id)})
        return queued

    async def enqueue_id(self, document_id: UUID) -> None:
        """Re-enqueue a document ID without changing its registry status (used at recovery)."""
        if document_id not in self._scheduled:
            self._scheduled.add(document_id)
            await self._queue.put(document_id)

    async def cancel(self, document_id: UUID, registry: DocumentRegistry) -> bool:
        """Cancel a queued (not yet processing) job; return True if the job was queued."""
        meta = registry.get(document_id)
        if meta is None or meta.status not in {"queued", "processing"}:
            return False
        if document_id in self._running:
            task = self._running[document_id]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            current = registry.get(document_id)
            if current and current.status in {"queued", "processing"}:
                registry.save(
                    current.model_copy(
                        update={"status": "cancelled", "stage": "cancelled", "progress": 0}
                    )
                )
            return True
        if document_id in registry.index_tasks:
            return await super().cancel(document_id, registry)
        self._cancelled.add(document_id)
        registry.save(
            meta.model_copy(update={"status": "cancelled", "stage": "cancelled", "progress": 0})
        )
        logger.info("document_cancelled", extra={"document_id": str(document_id)})
        return True

    async def start(
        self,
        registry: DocumentRegistry,
        ollama: OllamaClient,
        qdrant: QdrantProvider,
        settings: Settings,
        max_workers: int = 2,
    ) -> None:
        """Start background worker tasks."""
        self._registry = registry
        self._ollama = ollama
        self._qdrant = qdrant
        self._settings = settings
        for i in range(max_workers):
            task = asyncio.create_task(self._worker(), name=f"index-worker-{i}")
            self._workers.append(task)
        logger.info("index_workers_started", extra={"count": max_workers})

    async def stop(self) -> None:
        """Cancel all worker tasks and wait for them to finish."""
        interrupted = set(self._running)
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        for key in interrupted:
            meta = self._registry.get(key)
            if meta and meta.status == "cancelled":
                self._registry.save(meta.model_copy(update={"status": "queued", "stage": "queued"}))
        logger.info("index_workers_stopped")

    async def _worker(self) -> None:
        """Consume jobs from the queue until cancelled."""
        assert self._registry and self._ollama and self._qdrant and self._settings
        while True:
            document_id = await self._queue.get()
            try:
                task = asyncio.create_task(self._process(document_id))
                self._running[document_id] = task
                try:
                    await task
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
            except Exception:
                pass  # errors are recorded in the registry by index_document
            finally:
                self._running.pop(document_id, None)
                self._scheduled.discard(document_id)
                self._queue.task_done()

    async def _process(self, document_id: UUID) -> None:
        assert self._registry and self._ollama and self._qdrant and self._settings
        if document_id in self._cancelled:
            self._cancelled.discard(document_id)
            return
        meta = self._registry.get(document_id)
        if meta is None or meta.status not in {"queued"}:
            return
        processing = meta.model_copy(update={"status": "processing", "error": None})
        self._registry.save(processing)
        await index_document(processing, self._registry, self._ollama, self._qdrant, self._settings)
