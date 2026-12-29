"""Versioned integration API exposing only explicitly shared knowledge."""

import logging
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer
from starlette.responses import Response

from rag.access import accepts_token
from rag.errors import AppError
from rag.knowledge import KnowledgeService
from rag.knowledge_models import (
    KnowledgeAnswer,
    KnowledgeAsk,
    KnowledgeContent,
    KnowledgeDocuments,
    KnowledgeError,
    KnowledgeIndex,
    KnowledgeJob,
    KnowledgeSearch,
)
from rag.models import DocumentMeta, KnowledgeBaseSummary, Source
from rag.services import Services, get_services

PREFIX = "/api/v1/knowledge"
logger = logging.getLogger(__name__)


class SafeKnowledgeRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        @wraps(handler)
        async def safe_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except AppError, RequestValidationError:
                raise
            except Exception as exc:
                logger.error("knowledge_request_failed", extra={"error_type": type(exc).__name__})
                raise AppError(
                    "The operation failed. Check local storage and service availability.",
                    500,
                    "internal_error",
                ) from None

        return safe_handler


router = APIRouter(
    prefix=PREFIX,
    tags=["knowledge service"],
    route_class=SafeKnowledgeRoute,
    dependencies=[Security(HTTPBearer(auto_error=False, scheme_name="KnowledgeServiceBearer"))],
    responses={
        code: {"model": KnowledgeError} for code in (401, 403, 404, 409, 422, 500, 502, 503)
    },
)
Bundle = Annotated[Services, Depends(get_services)]


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseSummary])
async def list_knowledge_bases(services: Bundle) -> list[KnowledgeBaseSummary]:
    """List explicitly shared knowledge bases and their visible document counts."""
    return KnowledgeService(services).list_knowledge_bases()


@router.get("/documents", response_model=KnowledgeDocuments)
async def list_documents(
    services: Bundle,
    knowledge_base_ids: Annotated[list[UUID] | None, Query(max_length=100)] = None,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> KnowledgeDocuments:
    """List library documents in shared KBs. Omitted KBs means all shared KBs."""
    return KnowledgeService(services).list_documents(knowledge_base_ids, offset, limit)


@router.get("/documents/{document_id}", response_model=DocumentMeta)
async def get_document_metadata(document_id: UUID, services: Bundle) -> DocumentMeta:
    """Read visible document metadata, hiding non-shared KB memberships."""
    return KnowledgeService(services).metadata(document_id)


@router.get("/documents/{document_id}/content", response_model=KnowledgeContent)
async def get_document(
    document_id: UUID,
    services: Bundle,
    offset: Annotated[int, Query(ge=0, le=100000000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100000)] = 20000,
) -> KnowledgeContent:
    """Read extracted content in character pages, retaining page/section labels."""
    return await KnowledgeService(services).get_document(document_id, offset, limit)


@router.post("/search", response_model=list[Source])
async def search_documents(request: KnowledgeSearch, services: Bundle) -> list[Source]:
    """Retrieve only visible evidence. Similarity scores are not probabilities."""
    return await KnowledgeService(services).search_documents(request)


@router.post("/ask", response_model=KnowledgeAnswer)
async def ask_knowledge_base(request: KnowledgeAsk, services: Bundle) -> KnowledgeAnswer:
    """Generate a grounded answer with sources; no general-knowledge fallback."""
    return await KnowledgeService(services).ask_knowledge_base(request)


@router.post("/documents/{document_id}/index", response_model=KnowledgeJob, status_code=202)
async def index_document(
    document_id: UUID, payload: KnowledgeIndex, request: Request, services: Bundle
) -> KnowledgeJob:
    """Trigger/retry indexing; reindex=true also replaces an existing index. Requires write token."""
    user = getattr(request.state, "principal", None)
    if not (user and user.kind == "user") and not accepts_token(
        request.headers.get("authorization", ""), services.settings.knowledge_service_write_token
    ):
        raise AppError("An indexing write token is required.", 403, "write_token_required")
    return await KnowledgeService(services).index_document(document_id, payload.reindex)


@router.get("/jobs/{job_id}", response_model=KnowledgeJob)
async def get_job(job_id: UUID, services: Bundle) -> KnowledgeJob:
    """Read current indexing state; job IDs equal document IDs and are durable."""
    return KnowledgeService(services).job(job_id)


@router.get("/openapi.json", include_in_schema=False)
async def knowledge_schema() -> dict[str, Any]:
    """A standalone integration schema for clients, without management endpoints."""
    return get_openapi(
        title="LocalRAG Knowledge Service",
        version="1.0.0",
        description="Explicitly shared library knowledge. Bearer authentication; indexing requires the optional write token.",
        routes=router.routes,
    )
