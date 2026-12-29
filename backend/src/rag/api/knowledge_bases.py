"""Knowledge base management and document assignment endpoints."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response

from rag.errors import AppError
from rag.models import (
    KnowledgeBase,
    KnowledgeBaseCreate,
    KnowledgeBaseSummary,
    KnowledgeBaseUpdate,
)
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1/knowledge-bases", tags=["knowledge-bases"])
Bundle = Annotated[Services, Depends(get_services)]


def require_kb(knowledge_base_id: UUID, services: Services) -> KnowledgeBase:
    """Return a saved knowledge base or an explicit missing-record error."""
    kb = services.kb_store.get(knowledge_base_id)
    if kb is None:
        raise AppError("Knowledge base not found.", 404, "kb_not_found")
    return kb


def _summary(kb: KnowledgeBase, services: Services) -> KnowledgeBaseSummary:
    document_count = sum(
        1
        for meta in services.registry.list()
        if meta.in_library and kb.knowledge_base_id in meta.knowledge_base_ids
    )
    return KnowledgeBaseSummary(
        knowledge_base_id=kb.knowledge_base_id,
        name=kb.name,
        description=kb.description,
        document_count=document_count,
        updated_at=kb.updated_at,
        owner_id=kb.owner_id,
        shared_with=kb.shared_with,
        can_edit=not services.principal
        or services.principal.kind == "operator"
        or kb.owner_id == services.principal.user_id,
    )


@router.get("", response_model=list[KnowledgeBaseSummary])
async def list_knowledge_bases(services: Bundle) -> list[KnowledgeBaseSummary]:
    """List all knowledge bases with their document counts."""
    return [_summary(kb, services) for kb in services.kb_store.list()]


@router.post("", response_model=KnowledgeBase, status_code=201)
async def create_knowledge_base(request: KnowledgeBaseCreate, services: Bundle) -> KnowledgeBase:
    """Create a new, empty knowledge base."""
    now = datetime.now(UTC)
    kb = KnowledgeBase(
        knowledge_base_id=uuid4(),
        name=request.name,
        description=request.description,
        created_at=now,
        updated_at=now,
    )
    services.kb_store.save(kb)
    return services.kb_store.get(kb.knowledge_base_id)


@router.get("/{knowledge_base_id}", response_model=KnowledgeBaseSummary)
async def get_knowledge_base(knowledge_base_id: UUID, services: Bundle) -> KnowledgeBaseSummary:
    """Return a single knowledge base with its document count."""
    return _summary(require_kb(knowledge_base_id, services), services)


@router.patch("/{knowledge_base_id}", response_model=KnowledgeBase)
async def update_knowledge_base(
    knowledge_base_id: UUID, request: KnowledgeBaseUpdate, services: Bundle
) -> KnowledgeBase:
    """Rename or change the description of a knowledge base."""
    kb = require_kb(knowledge_base_id, services)
    services.require_write(services.kb_store, knowledge_base_id)
    updates: dict[str, object] = {"updated_at": datetime.now(UTC)}
    if request.name is not None:
        updates["name"] = request.name
    if request.description is not None:
        updates["description"] = request.description
    if request.shared_with is not None:
        if not services.settings.auth_enabled:
            raise AppError(
                "Enable server accounts before sharing with users.", 422, "auth_disabled"
            )
        if any(
            not (user := services.accounts.user(key)) or not user.enabled
            for key in request.shared_with
        ):
            raise AppError("A selected user is disabled or missing.", 422, "user_not_found")
        updates["shared_with"] = list(dict.fromkeys(request.shared_with))
    updated = kb.model_copy(update=updates)
    services.kb_store.save(updated)
    return updated


@router.delete("/{knowledge_base_id}", status_code=204)
async def delete_knowledge_base(knowledge_base_id: UUID, services: Bundle) -> Response:
    """Delete a knowledge base. Documents stay in the library, their KB link is removed."""
    require_kb(knowledge_base_id, services)
    services.require_write(services.kb_store, knowledge_base_id)
    # Unassign all documents from this KB before removing the KB record.
    for source in services.source_store.list():
        async with services.scheduler.source_lock(source.source_id):
            source = services.source_store.get(source.source_id)
            if source and knowledge_base_id in source.knowledge_base_ids:
                services.source_store.save(
                    source.model_copy(
                        update={
                            "knowledge_base_ids": [
                                key for key in source.knowledge_base_ids if key != knowledge_base_id
                            ]
                        }
                    )
                )
                for record in services.sync_records.list_for_source(source.source_id):
                    services.sync_records.save(
                        record.model_copy(
                            update={
                                "knowledge_base_ids": [
                                    key
                                    for key in record.knowledge_base_ids
                                    if key != knowledge_base_id
                                ]
                            }
                        )
                    )
    for meta in services.registry.list():
        if knowledge_base_id in meta.knowledge_base_ids:
            services.registry.save(
                meta.model_copy(
                    update={
                        "manual_knowledge_base_ids": [
                            key
                            for key in (
                                meta.manual_knowledge_base_ids
                                if meta.manual_knowledge_base_ids is not None
                                else meta.knowledge_base_ids
                            )
                            if key != knowledge_base_id
                        ],
                        "knowledge_base_ids": [
                            kb_id for kb_id in meta.knowledge_base_ids if kb_id != knowledge_base_id
                        ],
                    }
                )
            )
    services.kb_store.delete(knowledge_base_id)
    return Response(status_code=204)


@router.post("/{knowledge_base_id}/documents/{document_id}", status_code=204)
async def add_document_to_kb(
    knowledge_base_id: UUID, document_id: UUID, services: Bundle
) -> Response:
    """Add a library document to a knowledge base."""
    require_kb(knowledge_base_id, services)
    services.require_write(services.kb_store, knowledge_base_id)
    meta = services.registry.get(document_id)
    if meta is None or not meta.in_library:
        raise AppError("Library document not found.", 404, "document_not_found")
    if knowledge_base_id not in meta.knowledge_base_ids:
        services.registry.save(
            meta.model_copy(
                update={
                    "knowledge_base_ids": [*meta.knowledge_base_ids, knowledge_base_id],
                    "manual_knowledge_base_ids": list(
                        dict.fromkeys(
                            [
                                *(
                                    meta.manual_knowledge_base_ids
                                    if meta.manual_knowledge_base_ids is not None
                                    else meta.knowledge_base_ids
                                ),
                                knowledge_base_id,
                            ]
                        )
                    ),
                }
            )
        )
    return Response(status_code=204)


@router.delete("/{knowledge_base_id}/documents/{document_id}", status_code=204)
async def remove_document_from_kb(
    knowledge_base_id: UUID, document_id: UUID, services: Bundle
) -> Response:
    """Remove a document from a knowledge base without deleting the document."""
    require_kb(knowledge_base_id, services)
    services.require_write(services.kb_store, knowledge_base_id)
    meta = services.registry.get(document_id)
    if meta is None:
        raise AppError("Document not found.", 404, "document_not_found")
    if knowledge_base_id in meta.knowledge_base_ids:
        contributed = {
            key
            for record in services.sync_records.list_for_document(document_id)
            for key in record.knowledge_base_ids
        }
        services.registry.save(
            meta.model_copy(
                update={
                    "knowledge_base_ids": [
                        kb_id
                        for kb_id in meta.knowledge_base_ids
                        if kb_id != knowledge_base_id or kb_id in contributed
                    ],
                    "manual_knowledge_base_ids": [
                        key
                        for key in (
                            meta.manual_knowledge_base_ids
                            if meta.manual_knowledge_base_ids is not None
                            else meta.knowledge_base_ids
                        )
                        if key != knowledge_base_id
                    ],
                }
            )
        )
    return Response(status_code=204)
