"""Document source management and manual synchronisation endpoints."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response

from rag.errors import AppError
from rag.models import (
    DocumentSource,
    DocumentSourceCreate,
    DocumentSourceSummary,
    DocumentSourceUpdate,
    SyncEvent,
)
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1/sources", tags=["sources"])
Bundle = Annotated[Services, Depends(get_services)]


def require_source(source_id: UUID, services: Services) -> DocumentSource:
    source = services.source_store.get(source_id)
    if source is None:
        raise AppError("Document source not found.", 404, "source_not_found")
    return source


def _summary(source: DocumentSource, services: Services) -> DocumentSourceSummary:
    doc_count = len(services.sync_records.list_for_source(source.source_id))
    return DocumentSourceSummary(
        source_id=source.source_id,
        name=source.name,
        path=source.path,
        enabled=source.enabled,
        auto_sync=source.auto_sync,
        document_count=doc_count,
        last_synced_at=source.last_synced_at,
        last_sync_status=source.last_sync_status,
        last_sync_error=source.last_sync_error,
        knowledge_base_ids=source.knowledge_base_ids,
        sync_interval_minutes=source.sync_interval_minutes,
        include_patterns=source.include_patterns,
        exclude_patterns=source.exclude_patterns,
        on_delete=source.on_delete,
    )


@router.get("", response_model=list[DocumentSourceSummary])
async def list_sources(services: Bundle) -> list[DocumentSourceSummary]:
    """List all document sources with their sync status and document counts."""
    return [_summary(s, services) for s in services.source_store.list()]


@router.post("", response_model=DocumentSource, status_code=201)
async def create_source(request: DocumentSourceCreate, services: Bundle) -> DocumentSource:
    """Create a new document source pointing to a local directory."""
    from pathlib import Path  # noqa: PLC0415

    path = Path(request.path)
    services.authorize_source_path(path)
    for key in request.knowledge_base_ids:
        services.require_write(services.kb_store, key)
    if not path.exists():
        raise AppError(
            f"The path '{request.path}' does not exist on this server.", 422, "path_not_found"
        )
    if not path.is_dir():
        raise AppError(f"The path '{request.path}' is not a directory.", 422, "path_not_directory")
    now = datetime.now(UTC)
    kb_ids = request.knowledge_base_ids
    if services.settings.auth_enabled and not kb_ids:
        kb_ids = [services._ensure_default_kb().knowledge_base_id]
    source = DocumentSource(
        source_id=uuid4(),
        name=request.name,
        path=str(path.resolve()),
        knowledge_base_ids=kb_ids,
        auto_sync=request.auto_sync,
        enabled=request.enabled,
        sync_interval_minutes=request.sync_interval_minutes,
        include_patterns=request.include_patterns,
        exclude_patterns=request.exclude_patterns,
        on_delete=request.on_delete,
        created_at=now,
        updated_at=now,
    )
    services.source_store.save(source)
    return services.source_store.get(source.source_id)


@router.get("/{source_id}", response_model=DocumentSourceSummary)
async def get_source(source_id: UUID, services: Bundle) -> DocumentSourceSummary:
    """Return one source with its sync status."""
    return _summary(require_source(source_id, services), services)


@router.patch("/{source_id}", response_model=DocumentSource)
async def update_source(
    source_id: UUID, request: DocumentSourceUpdate, services: Bundle
) -> DocumentSource:
    async with services.scheduler.source_lock(source_id):
        return await _update_source(source_id, request, services)


async def _update_source(source_id, request, services):
    """Update source configuration."""
    source = require_source(source_id, services)
    if request.path is not None:
        candidate = Path(request.path).resolve()
        services.authorize_source_path(candidate)
        if not candidate.is_dir():
            raise AppError(
                "The source path must be an existing directory.", 422, "path_not_directory"
            )
        request = request.model_copy(update={"path": str(candidate)})
    services.authorize_source_path(Path(request.path or source.path))
    for key in request.knowledge_base_ids or []:
        services.require_write(services.kb_store, key)
    updates: dict[str, object] = {"updated_at": datetime.now(UTC)}
    for field_name in (
        "name",
        "path",
        "knowledge_base_ids",
        "enabled",
        "auto_sync",
        "sync_interval_minutes",
        "include_patterns",
        "exclude_patterns",
        "on_delete",
    ):
        value = getattr(request, field_name)
        if value is not None:
            updates[field_name] = value
    updated = source.model_copy(update=updates)
    services.source_store.save(updated)
    return updated


@router.delete("/{source_id}", status_code=204)
async def delete_source(
    source_id: UUID,
    services: Bundle,
    remove_documents: bool = False,
) -> Response:
    """Delete a source. Pass remove_documents=true to also delete synced documents."""
    from rag.sync.references import reconcile_document

    async with services.scheduler.source_lock(source_id):
        require_source(source_id, services)
        for record in services.sync_records.list_for_source(source_id):
            services.sync_records.delete(source_id, record.relative_path)
            await reconcile_document(
                record.document_id,
                services.registry,
                services.sync_records,
                services.kb_store,
                services.qdrant,
                keep=not remove_documents,
            )
        services.source_store.delete(source_id)
    return Response(status_code=204)


@router.post("/{source_id}/sync", response_model=SyncEvent, status_code=202)
async def trigger_sync(source_id: UUID, services: Bundle) -> SyncEvent:
    """Manually trigger a synchronisation for one source."""
    require_source(source_id, services)
    # Run sync directly (not in background) so the caller gets the result
    from rag.sync.engine import sync_source as _sync  # noqa: PLC0415

    source = require_source(source_id, services)
    async with services.scheduler.source_lock(source_id):
        source = require_source(source_id, services)
        services.authorize_source_path(Path(source.path))
        event = await _sync(
            source,
            services.registry,
            services.sync_records,
            services.sync_history,
            services.kb_store,
            services.ollama,
            services.qdrant,
            services.settings,
        )
        updated = source.model_copy(
            update={
                "last_synced_at": event.finished_at,
                "last_sync_status": event.status,
                "last_sync_error": event.error,
                "updated_at": event.finished_at,
            }
        )
        services.source_store.save(updated)
    return event


@router.get("/{source_id}/history", response_model=list[SyncEvent])
async def get_sync_history(source_id: UUID, services: Bundle) -> list[SyncEvent]:
    """Return the synchronisation history for one source (most recent first)."""
    require_source(source_id, services)
    return services.sync_history.list_for_source(source_id)
