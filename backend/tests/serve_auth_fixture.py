"""Synthetic HTTP backend for the frontend account browser acceptance tests."""

import os
from pathlib import Path

import httpx
import uvicorn
from qdrant_client import AsyncQdrantClient

from rag.config import Settings
from rag.main import create_app
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.services import Services
from rag.storage.documents import DocumentRegistry
from tests.conftest import OllamaStub

if __name__ == "__main__":
    settings = Settings(
        _env_file=None,
        document_storage_path=Path(os.environ["TEST_STORAGE"]),
        auth_enabled=True,
        auth_admin_password="synthetic-browser-password",
        ollama_chat_model="chat:test",
        ollama_embedding_model="embed:test",
        rag_chunk_size=32,
        rag_chunk_overlap=4,
    )
    services = Services(
        settings,
        DocumentRegistry(settings.document_storage_path),
        OllamaClient(
            "http://ollama.test",
            transport=httpx.MockTransport(
                OllamaStub(chat_models=("chat:test", "chat:other")).respond
            ),
        ),
        QdrantProvider("http://qdrant.test", "browser_test", AsyncQdrantClient(":memory:")),
    )
    uvicorn.run(
        create_app(services=services),
        host="127.0.0.1",
        port=int(os.environ["TEST_PORT"]),
        log_level="error",
        access_log=False,
    )
