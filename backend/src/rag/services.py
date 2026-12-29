"""Application-scoped clients and per-conversation locking for concurrent access."""

import asyncio
import logging
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import Request

from rag.accounts import AccountStore, Principal
from rag.auth_models import UserCreate
from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.queue import IndexQueue
from rag.models import Assistant, Conversation, KnowledgeBase, PromptTemplate
from rag.ownership import migrate_ownership
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.scope import OwnedChats, OwnedDocuments, OwnedStore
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
    accounts: AccountStore | None = field(default=None, init=False)
    principal: Principal | None = field(default=None, init=False)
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

    def initialize_auth(self) -> None:
        database = self.registry.path / "accounts.sqlite3"
        if not self.settings.auth_enabled:
            if (
                database.exists()
                and not self.settings.allow_local_mode_with_users
                and AccountStore(database).users()
            ):
                raise AppError(
                    "This installation has user accounts. Enable AUTH_ENABLED or explicitly allow local mode.",
                    409,
                    "auth_downgrade_blocked",
                )
            return
        self.accounts = AccountStore(database)
        if not self.accounts.users():
            try:
                admin = self.accounts.create(
                    UserCreate(
                        username=self.settings.auth_admin_username,
                        password=self.settings.auth_admin_password,
                        is_admin=True,
                    )
                )
            except ValueError:
                raise AppError(
                    "Set an initial administrator username and password (at least 15 characters) before enabling server mode.",
                    422,
                    "bootstrap_required",
                ) from None
            self.accounts.meta("legacy_owner", str(admin.user_id))
        migrate_ownership(self.registry.path, self.accounts)
        self.registry = DocumentRegistry(self.registry.path)
        self.kb_store = KnowledgeBaseStore(self.registry.path)
        self.source_store = DocumentSourceStore(self.registry.path)

    def for_principal(self, principal: Principal | None) -> Services:
        if not self.settings.auth_enabled or (
            principal is not None and principal.kind == "integration"
        ):
            return self
        if principal is None:
            raise AppError("Authentication is required.", 401, "unauthorized")
        view = copy(self)
        view.principal = principal
        view.kb_store = OwnedStore(self.kb_store, principal, "knowledge_base_id", shared=True)
        view.registry = OwnedDocuments(self.registry, principal, view.kb_store)
        view.chats = OwnedChats(self.chats, principal, "conversation_id")
        view.assistants = OwnedStore(self.assistants, principal, "profile_id")
        view.prompts = OwnedStore(self.prompts, principal, "profile_id")
        view.source_store = OwnedStore(self.source_store, principal, "source_id")
        return view

    def for_owner(self, owner_id: UUID) -> Services:
        if not self.settings.auth_enabled:
            return self
        user = self.accounts.user(owner_id) if self.accounts else None
        if not user or not user.enabled:
            raise AppError("Source owner is disabled or missing.", 403, "owner_disabled")
        return self.for_principal(Principal("user", user.user_id, user.is_admin))

    def require_write(self, store: object, key: UUID) -> None:
        if hasattr(store, "require_write"):
            store.require_write(key)

    def authorize_source_path(self, path: Path) -> None:
        if not self.settings.auth_enabled:
            return
        resolved, storage = path.resolve(), self.registry.path.resolve()
        if resolved.is_relative_to(storage) or storage.is_relative_to(resolved):
            raise AppError(
                "Internal application storage cannot be a document source.",
                403,
                "source_path_forbidden",
            )
        if self.principal and self.principal.kind == "operator":
            return
        user = (
            self.accounts.user(self.principal.user_id) if self.accounts and self.principal else None
        )
        if not user or not any(
            resolved.is_relative_to(Path(root).resolve())
            for root in user.source_roots
            if Path(root).is_absolute()
        ):
            raise AppError(
                "This source path is not assigned to your account.", 403, "source_path_forbidden"
            )

    def ensure_visible_sources(self, sources: list) -> None:
        if self.settings.auth_enabled and any(
            self.registry.get(source.document_id) is None for source in sources
        ):
            raise AppError(
                "Document access changed during generation. Retry.", 409, "access_changed"
            )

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

    def _ensure_default_kb(self, *, owner_id: UUID | None = None) -> KnowledgeBase:
        """Create the Default Library KB if it does not exist yet."""
        kbs = self.kb_store.list()
        owner = owner_id or (
            self.principal.user_id
            if self.principal
            else (UUID(self.accounts.meta("legacy_owner")) if self.accounts else None)
        )
        owned = [kb for kb in kbs if kb.owner_id == owner]
        if owned:
            return owned[0]
        now = datetime.now(UTC)
        default_kb = KnowledgeBase(
            knowledge_base_id=uuid4(),
            name=DEFAULT_KB_NAME,
            description="Automatically created from the existing document library.",
            created_at=now,
            updated_at=now,
            owner_id=owner,
        )
        self.kb_store.save(default_kb)
        logger.info("default_kb_created", extra={"kb_id": str(default_kb.knowledge_base_id)})
        return default_kb

    def _migrate_library_documents(self, default_kb: KnowledgeBase) -> None:
        """Assign existing library documents without a KB to the default KB."""
        migrated = 0
        for meta in self.registry.list():
            if meta.in_library and not meta.knowledge_base_ids:
                if meta.manual_knowledge_base_ids is not None:
                    valid = [
                        key for key in meta.manual_knowledge_base_ids if self.kb_store.get(key)
                    ]
                    if valid:
                        self.registry.save(meta.model_copy(update={"knowledge_base_ids": valid}))
                    continue
                kb = default_kb
                if self.settings.auth_enabled and meta.owner_id != default_kb.owner_id:
                    kb = self._ensure_default_kb(owner_id=meta.owner_id)
                self.registry.save(
                    meta.model_copy(update={"knowledge_base_ids": [kb.knowledge_base_id]})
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
        if meta.status in {"queued", "processing"} and not await self.queue.cancel(
            document_id, self.registry
        ):
            raise AppError(
                "Wait for attachment indexing before removing it.", 409, "indexing_active"
            )
        async with self.registry.document_lock(document_id):
            self.registry.save(meta.model_copy(update={"status": "deleting"}))
            await self.qdrant.delete_document(document_id)
            self.registry.file_path(document_id).unlink(missing_ok=True)
            (self.registry.path / "parsed" / f"{document_id}.json").unlink(missing_ok=True)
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
    if request.url.path.startswith("/health/"):
        return services
    return services.for_principal(getattr(request.state, "principal", None))
