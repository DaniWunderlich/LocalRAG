"""FastAPI application factory, client lifecycle and safe error responses."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from rag.access import AccessBoundary
from rag.api import (
    auth,
    chat,
    chat_tools,
    conversations,
    documents,
    health,
    knowledge,
    knowledge_bases,
    profiles,
    search,
    sources,
)
from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.queue import AsyncIndexQueue
from rag.instance import InstanceLock
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.scope import current_principal
from rag.services import Services
from rag.storage.documents import DocumentRegistry


class JsonFormatter(logging.Formatter):
    """Emit structured records without exception bodies or document contents."""

    def format(self, record: logging.LogRecord) -> str:
        event: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for key in (
            "document_id",
            "size_bytes",
            "chunk_count",
            "duration_ms",
            "result_count",
            "error_code",
            "error_type",
            "record_name",
            "status_code",
            "cleanup_pending",
        ):
            if key in record.__dict__:
                event[key] = record.__dict__[key]
        return json.dumps(event)


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    """Create an isolated app; settings and service clients can be replaced in tests."""

    config = services.settings if services else settings or Settings()
    mcp_app = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with InstanceLock(services.registry.path if services else config.document_storage_path):
            bundle = services or Services(
                config,
                DocumentRegistry(config.document_storage_path),
                OllamaClient(str(config.ollama_base_url), config.ollama_timeout_seconds),
                QdrantProvider(
                    str(config.qdrant_url),
                    config.qdrant_collection,
                    api_key=config.qdrant_api_key.get_secret_value() or None,
                ),
                queue=AsyncIndexQueue(),
            )
            handler = logging.StreamHandler()
            handler.setFormatter(JsonFormatter())
            logger = logging.getLogger("rag")
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            app.state.services = bundle
            try:
                await asyncio.to_thread(bundle.initialize_auth)
                await bundle.recover()
                await bundle.start_queue_workers()
                async with AsyncExitStack() as stack:
                    if mcp_app is not None:
                        await stack.enter_async_context(mcp_app.router.lifespan_context(mcp_app))
                    yield
            finally:
                await bundle.stop_queue_workers()
                await bundle.ollama.close()
                await bundle.qdrant.close()
                logger.removeHandler(handler)

    app = FastAPI(title="Local RAG", version="0.8.0", lifespan=lifespan)
    app.add_middleware(AccessBoundary, settings=config)
    for router in (
        documents.router,
        search.router,
        chat.router,
        conversations.router,
        knowledge_bases.router,
        sources.router,
        profiles.router,
        chat_tools.router,
        health.router,
        auth.router,
    ):
        app.include_router(router)
    if config.knowledge_service_enabled:
        from rag.mcp_server import build_mcp

        app.include_router(knowledge.router)
        server, mcp_app = build_mcp(
            lambda: app.state.services.for_principal(current_principal.get()), config
        )
        app.state.mcp_server = server
        # Mount last so existing FastAPI routes retain their usual dispatch.
        app.mount("/", mcp_app)

    @app.exception_handler(AppError)
    async def application_error(request: Request, error: AppError) -> JSONResponse:
        return JSONResponse(
            {"detail": error.message, "code": error.code},
            status_code=error.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {
                "detail": "Invalid request. Check the fields and allowed ranges.",
                "code": "invalid_request",
            },
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        logging.getLogger("rag").error("request_failed", extra={"error_type": type(error).__name__})
        return JSONResponse(
            {
                "detail": "The operation failed. Check local storage and service availability.",
                "code": "internal_error",
            },
            status_code=500,
        )

    return app


app = create_app()
