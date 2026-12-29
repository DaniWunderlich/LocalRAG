"""Application-scoped clients and per-conversation locking for concurrent access."""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import Request

from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.queue import IndexQueue
from rag.models import Assistant, Conversation, KnowledgeBase, PromptTemplate
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.storage.conversations import ConversationStore
from rag.storage.documents import DocumentRegistry
from rag.storage.knowledge_bases import DEFAULT_KB_NAME, KnowledgeBaseStore
from rag.storage.profiles import ProfileStore
from rag.storage.sources import DocumentSourceStore, SyncHistoryStore, SyncRecordStore
from rag.sync.scheduler import SyncScheduler

logger = logging.getLogger(__name__)


@dataclass
class Services:
    """Share one registry and per-conversation locks within a single backend process.

    All retrieval and generation operations are lock-free. Only conversation
    mutations (message saves, title updates, deletions) use per-conversation
    locks so that concurrent requests to different conversations never block
    each other.
    """

    settings: Settings
    registry: DocumentRegistry
    ollama: OllamaClient
    qdrant: QdrantProvider
    queue: IndexQueue = field(default_factory=IndexQueue)
    chats: ConversationStore = field(init=False)
    assistants: ProfileStore[Assistant] = field(init=False)
    prompts: ProfileStore[PromptTemplate] = field(init=False)
    kb_store: KnowledgeBaseStore = field(init=False)
    source_store: DocumentSourceStore = field(init=False)
    sync_records: SyncRecordStore = field(init=False)
    sync_history: SyncHistoryStore = field(init=False)
    scheduler: SyncScheduler = field(default_factory=SyncScheduler, init=False)
    _conv_locks: dict[UUID, asyncio.Lock] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Keep chat transcripts, KB and source records on the configured volume."""
        self.chats = ConversationStore(self.registry.path)
        self.assistants = ProfileStore(self.registry.path / "assistants", Assistant)
        self.prompts = ProfileStore(self.registry.path / "prompts", PromptTemplate)
        self.kb_store = KnowledgeBaseStore(self.registry.path)
        self.source_store = DocumentSourceStore(self.registry.path)
        self.sync_records = SyncRecordStore(self.registry.path)
        self.sync_history = SyncHistoryStore(self.registry.path)

    def conversation_lock(self, conversation_id: UUID) -> asyncio.Lock:
        """Return the per-conversation lock, creating it on first access."""
        if conversation_id not in self._conv_locks:
            self._conv_locks[conversation_id] = asyncio.Lock()
        return self._conv_locks[conversation_id]

    def release_conversation_lock(self, conversation_id: UUID) -> None:
        """Discard a conversation's lock after the conversation is deleted."""
        self._conv_locks.pop(conversation_id, None)

    def document_ids_for_kbs(self, kb_ids: list[UUID]) -> set[UUID] | None:
        """Resolve KB IDs to indexed library document IDs, or None for all library docs."""
        if not kb_ids:
            return None
        return {
            meta.document_id
            for meta in self.registry.list()
            if meta.status == "indexed"
            and meta.in_library
            and bool(set(kb_ids) & set(meta.knowledge_base_ids))
        }

    def _ensure_default_kb(self) -> KnowledgeBase:
        """Create the Default Library KB if it does not exist yet."""
        kbs = self.kb_store.list()
        if kbs:
            return kbs[0]
        now = datetime.now(UTC)
        default_kb = KnowledgeBase(
            knowledge_base_id=uuid4(),
            name=DEFAULT_KB_NAME,
            description="Automatically created from the existing document library.",
            created_at=now,
            updated_at=now,
        )
        self.kb_store.save(default_kb)
        logger.info("default_kb_created", extra={"kb_id": str(default_kb.knowledge_base_id)})
        return default_kb

    def _migrate_library_documents(self, default_kb: KnowledgeBase) -> None:
        """Assign existing library documents without a KB to the default KB."""
        migrated = 0
        for meta in self.registry.list():
            if meta.in_library and not meta.knowledge_base_ids:
                self.registry.save(
                    meta.model_copy(update={"knowledge_base_ids": [default_kb.knowledge_base_id]})
                )
                migrated += 1
        if migrated:
            logger.info("kb_migration_completed", extra={"migrated_documents": migrated})

    async def remove_private_document(self, document_id: UUID, excluded_chat: UUID) -> None:
        """Remove unshared private originals; preserve any shared-library evidence."""
        meta = self.registry.get(document_id)
        if meta is None or meta.in_library:
            return
        if any(
            item.conversation_id != excluded_chat and document_id in item.document_ids
            for item in self.chats.all()
        ):
            return
        self.registry.save(meta.model_copy(update={"status": "deleting"}))
        await self.qdrant.delete_document(document_id)
        self.registry.file_path(document_id).unlink(missing_ok=True)
        self.registry.delete(document_id)

    async def delete_conversation(self, conversation: Conversation) -> None:
        """Retain a deletion marker until all unshared attachments are removed."""
        if any(
            (meta := self.registry.get(document_id)) is not None and not meta.in_library
            for document_id in conversation.document_ids
        ):
            # Missing references must never turn shared private files into apparent orphans.
            self.chats.all()
        self.chats.save(conversation.model_copy(update={"status": "deleting"}))
        for document_id in conversation.document_ids:
            await self.remove_private_document(document_id, conversation.conversation_id)
        self.chats.delete(conversation.conversation_id)

    def prune_missing_attachments(self) -> None:
        """Remove stale links after document deletion while retaining message snapshots."""
        for conversation in self.chats.all(strict=False):
            existing_ids = [
                document_id
                for document_id in conversation.document_ids
                if self.registry.get(document_id) is not None
            ]
            if existing_ids != conversation.document_ids and conversation.status == "active":
                self.chats.save(conversation.model_copy(update={"document_ids": existing_ids}))

    async def recover(self) -> None:
        """Hide interrupted operations, attempt safe cleanup, and migrate KB data."""
        for meta in self.registry.list():
            if meta.status == "processing":
                meta = meta.model_copy(
                    update={
                        "status": "failed",
                        "chunk_count": 0,
                        "error": "Indexing was interrupted. Re-upload the same file to retry.",
                    }
                )
                self.registry.save(meta)
            if meta.status in {"failed", "deleting"}:
                try:
                    await self.qdrant.delete_document(meta.document_id)
                    if meta.status == "deleting":
                        self.registry.file_path(meta.document_id).unlink(missing_ok=True)
                        self.registry.delete(meta.document_id)
                except AppError, OSError:
                    logger.warning(
                        "document_cleanup_pending", extra={"document_id": str(meta.document_id)}
                    )
        for conversation in self.chats.all(strict=False):
            if conversation.status == "deleting":
                try:
                    await self.delete_conversation(conversation)
                except AppError, OSError:
                    logger.warning("chat_cleanup_pending")
        self.prune_missing_attachments()
        default_kb = self._ensure_default_kb()
        self._migrate_library_documents(default_kb)

    async def start_queue_workers(self) -> None:
        """Start background indexing workers, re-enqueue interrupted jobs, and start sync scheduler."""
        from rag.ingestion.queue import AsyncIndexQueue  # noqa: PLC0415

        if isinstance(self.queue, AsyncIndexQueue):
            await self.queue.start(
                self.registry,
                self.ollama,
                self.qdrant,
                self.settings,
                self.settings.max_indexing_workers,
            )
            for meta in self.registry.list():
                if meta.status == "queued":
                    await self.queue.enqueue_id(meta.document_id)
                    logger.info("document_requeued", extra={"document_id": str(meta.document_id)})
        await self.scheduler.start(self)

    async def stop_queue_workers(self) -> None:
        """Shut down background indexing workers and sync scheduler."""
        await self.scheduler.stop()
        await self.queue.stop()


def get_services(request: Request) -> Services:
    """Resolve the application bundle through a replaceable FastAPI dependency."""
    services: Services = request.app.state.services
    return services
