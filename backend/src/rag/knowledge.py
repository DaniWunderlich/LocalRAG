"""Shared, deny-by-default integration operations for REST and MCP."""

import asyncio
from uuid import UUID

from rag.errors import AppError
from rag.generation.generator import generate_answer
from rag.ingestion.advanced import read_document as extract_text
from rag.knowledge_models import (
    KnowledgeAnswer,
    KnowledgeAsk,
    KnowledgeContent,
    KnowledgeDocuments,
    KnowledgeJob,
    KnowledgeSearch,
)
from rag.models import DocumentMeta, KnowledgeBaseSummary, Source
from rag.retrieval.retriever import retrieve_chunks
from rag.services import Services


class KnowledgeService:
    def __init__(self, services: Services) -> None:
        self.services = services

    def kb_ids(self, requested: list[UUID] | None = None) -> set[UUID]:
        shared = set(self.services.settings.knowledge_service_kb_ids)
        existing = {kb.knowledge_base_id for kb in self.services.kb_store.list()}
        allowed = shared & existing
        if self.services.principal and self.services.principal.kind == "user":
            allowed = existing
        if requested is None:
            return allowed
        if not set(requested).issubset(allowed):
            raise AppError("Knowledge base not found.", 404, "kb_not_found")
        return set(requested)

    def documents(self, kb_ids: list[UUID] | None = None) -> list[DocumentMeta]:
        ids = self.kb_ids(kb_ids)
        return [
            meta
            for meta in self.services.registry.list()
            if meta.in_library
            and meta.status != "deleting"
            and ids.intersection(meta.knowledge_base_ids)
        ]

    def metadata(self, document_id: UUID) -> DocumentMeta:
        meta = next((meta for meta in self.documents() if meta.document_id == document_id), None)
        if meta is None:
            raise AppError("Document not found.", 404, "document_not_found")
        # Memberships in non-shared knowledge bases are also private metadata.
        return meta.model_copy(
            update={
                "knowledge_base_ids": [
                    key for key in meta.knowledge_base_ids if key in self.kb_ids()
                ],
                "manual_knowledge_base_ids": [
                    key for key in meta.manual_knowledge_base_ids if key in self.kb_ids()
                ]
                if meta.manual_knowledge_base_ids is not None
                else None,
            }
        )

    def list_knowledge_bases(self) -> list[KnowledgeBaseSummary]:
        allowed = self.kb_ids()
        documents = self.documents()
        return [
            KnowledgeBaseSummary(
                knowledge_base_id=kb.knowledge_base_id,
                name=kb.name,
                description=kb.description,
                updated_at=kb.updated_at,
                document_count=sum(
                    kb.knowledge_base_id in meta.knowledge_base_ids for meta in documents
                ),
            )
            for kb in self.services.kb_store.list()
            if kb.knowledge_base_id in allowed
        ]

    def list_documents(
        self, kb_ids: list[UUID] | None = None, offset: int = 0, limit: int = 100
    ) -> KnowledgeDocuments:
        documents = self.documents(kb_ids)
        return KnowledgeDocuments(
            items=[self.metadata(meta.document_id) for meta in documents[offset : offset + limit]],
            total=len(documents),
            offset=offset,
            next_offset=offset + limit if offset + limit < len(documents) else None,
        )

    async def get_document(
        self, document_id: UUID, offset: int = 0, limit: int = 20000
    ) -> KnowledgeContent:
        meta = self.metadata(document_id)
        path = self.services.registry.file_path(document_id)
        if not path.is_file():
            raise AppError("The original file is unavailable.", 404, "file_not_found")
        pages = await asyncio.to_thread(extract_text, path, meta, self.services.settings)
        total = sum(len(page.text) for page in pages)
        selected = []
        cursor = 0
        for page in pages:
            start = max(0, offset - cursor)
            end = min(len(page.text), offset + limit - cursor)
            if start < end:
                selected.append(page.model_copy(update={"text": page.text[start:end]}))
            cursor += len(page.text)
        self.metadata(document_id)
        return KnowledgeContent(
            document_id=document_id,
            filename=meta.filename,
            pages=selected,
            total_chars=total,
            offset=offset,
            next_offset=offset + limit if offset + limit < total else None,
        )

    async def search_documents(self, request: KnowledgeSearch) -> list[Source]:
        bundle = self.services
        ids = {
            meta.document_id
            for meta in self.documents(request.knowledge_base_ids)
            if meta.status == "indexed"
        }
        sources = await retrieve_chunks(
            request.query,
            request.top_k,
            bundle.ollama,
            bundle.qdrant,
            bundle.registry,
            bundle.settings,
            document_ids=ids,
        )
        current = {
            meta.document_id
            for meta in self.documents(request.knowledge_base_ids)
            if meta.status == "indexed"
        }
        return [source for source in sources if source.document_id in ids & current]

    async def ask_knowledge_base(self, request: KnowledgeAsk) -> KnowledgeAnswer:
        bundle = self.services
        model = request.model or bundle.settings.ollama_chat_model
        if not model:
            raise AppError("Select an installed local chat model.", 422, "model_required")
        sources = await self.search_documents(request)
        answer = await generate_answer(
            request.query,
            sources,
            model,
            request.temperature,
            bundle.ollama,
            bundle.settings,
            allow_general=False,
        )
        visible = {
            meta.document_id
            for meta in self.documents(request.knowledge_base_ids)
            if meta.status == "indexed"
        }
        if any(source.document_id not in visible for source in answer.sources):
            raise AppError(
                "Knowledge access changed during generation. Retry.", 409, "knowledge_changed"
            )
        return KnowledgeAnswer(answer=answer.answer, sources=answer.sources)

    def job(self, document_id: UUID) -> KnowledgeJob:
        meta = self.metadata(document_id)
        return KnowledgeJob(
            job_id=document_id,
            document_id=document_id,
            status=meta.status,
            chunk_count=meta.chunk_count,
            error="Indexing failed. Retry or contact the local operator." if meta.error else None,
        )

    async def index_document(self, document_id: UUID, reindex: bool = False) -> KnowledgeJob:
        # A document is its stable job ID. Busy and already-indexed requests are
        # idempotent; use the existing retry flow for failed/cancelled documents.
        meta = self.metadata(document_id)
        if meta.status in {"failed", "cancelled"} or (reindex and meta.status == "indexed"):
            self.services.require_write(self.services.registry, document_id)
            bundle = self.services
            await bundle.queue.enqueue(
                document_id,
                bundle.registry,
                bundle.ollama,
                bundle.qdrant,
                bundle.settings,
                force=reindex,
            )
        return self.job(document_id)
