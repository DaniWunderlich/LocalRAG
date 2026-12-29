"""Real integration routes and MCP transport over isolated documents and vectors."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr, ValidationError
from qdrant_client import AsyncQdrantClient

from rag.config import Settings
from rag.ingestion.queue import AsyncIndexQueue
from rag.main import create_app
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.services import Services
from rag.storage.documents import DocumentRegistry
from tests.conftest import Harness, OllamaStub, pdf_bytes
from tests.test_conversations import attach, create

INTERNAL = "internal-test-token-" + "i" * 32
READ = "read-test-token-" + "r" * 32
WRITE = "write-test-token-" + "w" * 32
PREFIX = "/api/v1/knowledge"
READ_HEADERS = {"Authorization": f"Bearer {READ}"}
WRITE_HEADERS = {"Authorization": f"Bearer {WRITE}"}


def enabled_settings(tmp_path: Path, **fields: object) -> Settings:
    return Settings(
        _env_file=None,
        document_storage_path=tmp_path,
        ollama_embedding_model="embed:test",
        ollama_chat_model="chat:test",
        rag_chunk_size=32,
        rag_chunk_overlap=4,
        knowledge_service_enabled=True,
        internal_api_token=INTERNAL,
        knowledge_service_token=READ,
        knowledge_service_write_token=WRITE,
        knowledge_service_allowed_hosts=["testserver"],
        **fields,
    )


@pytest.fixture
def knowledge_harness(tmp_path: Path) -> Iterator[Harness]:
    settings = enabled_settings(tmp_path)
    stub = OllamaStub()
    services = Services(
        settings,
        DocumentRegistry(tmp_path),
        OllamaClient("http://ollama.test", transport=httpx.MockTransport(stub.respond)),
        QdrantProvider("http://qdrant.test", "knowledge_test", AsyncQdrantClient(":memory:")),
    )
    with TestClient(
        create_app(services=services), headers={"Authorization": f"Bearer {INTERNAL}"}
    ) as client:
        yield Harness(client, services, stub)


def upload(harness: Harness, name: str, text: bytes) -> dict:
    response = harness.client.post("/api/v1/documents", files={"file": (name, text, "text/plain")})
    assert response.status_code == 201, response.text
    return response.json()


def shared_document(harness: Harness) -> dict:
    document = upload(harness, "shared.txt", b"The release is on Friday.")
    harness.services.settings.knowledge_service_kb_ids = [UUID(document["knowledge_base_ids"][0])]
    return document


def test_configuration_is_opt_in_and_hides_secrets(tmp_path: Path, harness: Harness) -> None:
    assert harness.client.get(PREFIX + "/documents").status_code == 404
    assert harness.client.post("/mcp", json={}).status_code == 404
    for fields in [
        dict(knowledge_service_enabled=True),
        dict(
            knowledge_service_enabled=True,
            internal_api_token=INTERNAL,
            knowledge_service_token=INTERNAL,
        ),
        dict(
            knowledge_service_enabled=True,
            internal_api_token=INTERNAL,
            knowledge_service_token="short-secret-value",
        ),
    ]:
        with pytest.raises(ValidationError) as error:
            Settings(_env_file=None, **fields)
        assert INTERNAL not in str(error.value) and "short-secret-value" not in str(error.value)
    config = enabled_settings(tmp_path)
    assert READ not in repr(config) and WRITE not in repr(config) and INTERNAL not in repr(config)


def test_no_knowledge_is_shared_by_default(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    upload(h, "unshared.txt", b"Unshared source contents")
    h.ollama.requests.clear()
    assert h.client.get(PREFIX + "/knowledge-bases", headers=READ_HEADERS).json() == []
    assert h.client.get(PREFIX + "/documents", headers=READ_HEADERS).json()["items"] == []
    response = h.client.post(
        PREFIX + "/ask", headers=READ_HEADERS, json={"query": "What is known?"}
    )
    assert response.status_code == 200 and response.json()["sources"] == []
    assert not any(path in {"/api/embed", "/api/chat"} for path, _ in h.ollama.requests)


def test_read_write_and_internal_tokens_have_separate_authority(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    doc = shared_document(h)
    for headers in [
        {"Authorization": ""},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer " + INTERNAL},
    ]:
        response = h.client.get(PREFIX + "/documents", headers=headers)
        assert response.status_code == 401 and response.json()["code"] == "unauthorized"
    for path in ["/api/v1/documents", "/api/v1/conversations", "/openapi.json", "/docs", "/redoc"]:
        assert h.client.get(path, headers=READ_HEADERS).status_code == 401
    assert h.client.get("/health/live", headers={"Authorization": ""}).status_code == 200
    assert h.client.get("/api/v1/documents").status_code == 200
    endpoint = PREFIX + f"/documents/{doc['document_id']}/index"
    assert h.client.post(endpoint, headers=READ_HEADERS, json={}).status_code == 403
    assert h.client.post(endpoint, headers=WRITE_HEADERS, json={}).status_code == 202
    assert h.client.get(PREFIX + "/documents", headers=WRITE_HEADERS).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.invalid"},
        {"Origin": "https://evil.invalid"},
        {"Origin": "null"},
        {"Origin": "http://testserver@evil.invalid"},
    ],
)
def test_untrusted_hosts_and_origins_are_rejected(
    knowledge_harness: Harness, headers: dict
) -> None:
    response = knowledge_harness.client.get(
        PREFIX + "/documents", headers={**READ_HEADERS, **headers}
    )
    assert response.status_code == 403 and response.json()["code"] == "untrusted_origin"


def test_private_and_unshared_ids_are_indistinguishable_from_missing(
    knowledge_harness: Harness,
) -> None:
    h = knowledge_harness
    shared = shared_document(h)
    other_kb = h.client.post("/api/v1/knowledge-bases", json={"name": "Private KB"}).json()[
        "knowledge_base_id"
    ]
    unshared = upload(h, "unshared.txt", b"Hidden project notes")
    meta = h.services.registry.get(UUID(unshared["document_id"]))
    h.services.registry.save(meta.model_copy(update={"knowledge_base_ids": [UUID(other_kb)]}))
    chat_id = create(h)
    private = attach(h, chat_id, b"Private chat planning")
    meta = h.services.registry.get(UUID(str(private["document_id"])))
    h.services.registry.save(
        meta.model_copy(update={"knowledge_base_ids": [UUID(shared["knowledge_base_ids"][0])]})
    )
    docs = h.client.get(PREFIX + "/documents", headers=READ_HEADERS).json()
    assert [doc["document_id"] for doc in docs["items"]] == [shared["document_id"]]
    for key in [private["document_id"], unshared["document_id"], str(uuid4())]:
        for suffix in ["", "/content"]:
            response = h.client.get(PREFIX + f"/documents/{key}{suffix}", headers=READ_HEADERS)
            assert response.status_code == 404 and response.json()["code"] == "document_not_found"
        assert h.client.get(PREFIX + f"/jobs/{key}", headers=READ_HEADERS).status_code == 404
        assert (
            h.client.post(
                PREFIX + f"/documents/{key}/index", headers=WRITE_HEADERS, json={}
            ).status_code
            == 404
        )
    response = h.client.post(
        PREFIX + "/search",
        headers=READ_HEADERS,
        json={"query": "hidden", "knowledge_base_ids": [other_kb]},
    )
    assert response.status_code == 404 and response.json()["code"] == "kb_not_found"


def test_metadata_hides_unshared_memberships_and_content_is_paginated(
    knowledge_harness: Harness,
) -> None:
    h = knowledge_harness
    shared = shared_document(h)
    hidden = h.client.post("/api/v1/knowledge-bases", json={"name": "Hidden KB"}).json()[
        "knowledge_base_id"
    ]
    meta = h.services.registry.get(UUID(shared["document_id"]))
    h.services.registry.save(
        meta.model_copy(update={"knowledge_base_ids": [*meta.knowledge_base_ids, UUID(hidden)]})
    )
    result = h.client.get(
        PREFIX + f"/documents/{shared['document_id']}", headers=READ_HEADERS
    ).json()
    assert result["knowledge_base_ids"] == shared["knowledge_base_ids"]
    first = h.client.get(
        PREFIX + f"/documents/{shared['document_id']}/content?offset=0&limit=5",
        headers=READ_HEADERS,
    ).json()
    assert first["pages"][0]["text"] == "The r" and first["next_offset"] == 5
    assert first["total_chars"] == len("The release is on Friday.")
    last = h.client.get(
        PREFIX + f"/documents/{shared['document_id']}/content?offset=5&limit=100",
        headers=READ_HEADERS,
    ).json()
    assert last["pages"][0]["text"] == "elease is on Friday." and last["next_offset"] is None
    empty = h.client.get(PREFIX + "/documents?offset=1&limit=1", headers=READ_HEADERS).json()
    assert empty["items"] == [] and empty["total"] == 1
    for path in [
        "/documents?limit=501",
        "/documents?offset=-1",
        f"/documents/{shared['document_id']}/content?limit=100001",
    ]:
        assert h.client.get(PREFIX + path, headers=READ_HEADERS).status_code == 422


def test_search_answers_and_openapi_are_scoped(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    shared = shared_document(h)
    result = h.client.post(PREFIX + "/search", headers=READ_HEADERS, json={"query": "Friday"})
    assert result.status_code == 200 and {s["document_id"] for s in result.json()} == {
        shared["document_id"]
    }
    answer = h.client.post(
        PREFIX + "/ask", headers=READ_HEADERS, json={"query": "When?", "model": "chat:test"}
    )
    assert answer.status_code == 200 and answer.json()["sources"][0]["source_id"] == 1
    with patch.object(h.services.qdrant, "search", new=AsyncMock(return_value=[])):
        empty = h.client.post(PREFIX + "/ask", headers=READ_HEADERS, json={"query": "Unanswerable"})
    assert empty.json()["sources"] == [] and "not provide enough context" in empty.json()["answer"]
    schema = h.client.get(PREFIX + "/openapi.json", headers=READ_HEADERS).json()
    assert schema["info"]["version"] == "1.0.0"
    assert all(path.startswith(PREFIX + "/") for path in schema["paths"])
    assert "KnowledgeServiceBearer" in schema["components"]["securitySchemes"]
    assert READ not in json.dumps(schema)
    assert (
        h.client.post(
            PREFIX + "/search",
            headers=READ_HEADERS,
            json={"query": "secret question", "top_k": 100},
        ).json()["code"]
        == "invalid_request"
    )


def test_scope_revocation_during_answer_never_returns_evidence(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    shared_document(h)
    original = h.services.ollama.chat

    async def revoke(*args, **kwargs):
        h.services.settings.knowledge_service_kb_ids = []
        return await original(*args, **kwargs)

    with patch.object(h.services.ollama, "chat", revoke):
        result = h.client.post(PREFIX + "/ask", headers=READ_HEADERS, json={"query": "Friday"})
    assert result.status_code == 409 and result.json()["code"] == "knowledge_changed"
    assert "Friday" not in result.text


def test_index_jobs_are_idempotent_and_write_scoped(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    doc = shared_document(h)
    key = doc["document_id"]
    endpoint = PREFIX + f"/documents/{key}/index"
    count = sum(path == "/api/embed" for path, _ in h.ollama.requests)
    assert h.client.post(endpoint, headers=WRITE_HEADERS, json={}).json()["status"] == "indexed"
    assert sum(path == "/api/embed" for path, _ in h.ollama.requests) == count
    assert (
        h.client.post(endpoint, headers=WRITE_HEADERS, json={"reindex": True}).json()["status"]
        == "indexed"
    )
    assert sum(path == "/api/embed" for path, _ in h.ollama.requests) > count
    assert h.client.get(PREFIX + f"/jobs/{key}", headers=READ_HEADERS).json()["job_id"] == key
    h.services.settings.knowledge_service_write_token = SecretStr("")
    assert h.client.post(endpoint, headers=WRITE_HEADERS, json={}).status_code == 401


@pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])
async def test_official_mcp_client_discovers_and_calls_scoped_tools(
    knowledge_harness: Harness, mode: str
) -> None:
    h = knowledge_harness
    doc = shared_document(h)
    # A real SDK transport exercises HTTP auth, wire negotiation and ASGI lifespan.
    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=h.client.app), headers=READ_HEADERS
        ) as http,
        Client(
            streamable_http_client("http://testserver/mcp", http_client=http), mode=mode
        ) as client,
    ):
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}
        assert names == {
            "list_knowledge_bases",
            "list_documents",
            "get_document",
            "get_document_metadata",
            "search_documents",
            "ask_knowledge_base",
        }
        assert all(tool.annotations.read_only_hint for tool in tools.tools)
        bases = await client.call_tool("list_knowledge_bases", {})
        assert not bases.is_error and doc["knowledge_base_ids"][0] in str(bases.structured_content)
        documents = await client.call_tool("list_documents", {})
        assert not documents.is_error and documents.structured_content["total"] == 1
        content = await client.call_tool(
            "get_document", {"document_id": doc["document_id"], "limit": 4}
        )
        assert not content.is_error and content.structured_content["pages"][0]["text"] == "The "
        result = await client.call_tool(
            "get_document_metadata", {"document_id": doc["document_id"]}
        )
        assert (
            not result.is_error and result.structured_content["document_id"] == doc["document_id"]
        )
        denied = await client.call_tool("get_document", {"document_id": str(uuid4())})
        assert denied.is_error and "document_not_found" in denied.content[0].text
        search = await client.call_tool("search_documents", {"query": "Friday"})
        assert not search.is_error and "shared.txt" in str(search.structured_content)
        answer = await client.call_tool(
            "ask_knowledge_base", {"query": "When?", "model": "chat:test"}
        )
        assert (
            not answer.is_error
            and answer.structured_content["sources"][0]["document_id"] == doc["document_id"]
        )
        invalid = await client.call_tool("search_documents", {"query": "Friday", "top_k": 21})
        assert invalid.is_error


def test_mcp_requires_service_token_before_protocol_dispatch(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    assert h.client.post("/mcp", json={}).status_code == 401
    assert (
        h.client.post("/mcp", headers={"Authorization": "Bearer wrong"}, json={}).status_code == 401
    )


def test_wrong_scope_from_vector_adapter_is_discarded(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    shared_document(h)
    original = h.client.post(
        PREFIX + "/search", headers=READ_HEADERS, json={"query": "Friday"}
    ).json()[0]
    from rag.models import Source

    injected = Source.model_validate(
        {**original, "document_id": uuid4(), "text": "unshared evidence"}
    )
    with patch.object(h.services.qdrant, "search", new=AsyncMock(return_value=[injected])):
        result = h.client.post(PREFIX + "/search", headers=READ_HEADERS, json={"query": "Friday"})
    assert result.json() == []


def test_tokens_and_document_contents_never_appear_in_error_logs(
    knowledge_harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    h = knowledge_harness
    doc = shared_document(h)
    marker = "PRIVATE-OPERATOR-CONTENT"
    with patch("rag.knowledge.extract_text", side_effect=RuntimeError(marker)):
        response = h.client.get(
            PREFIX + f"/documents/{doc['document_id']}/content", headers=READ_HEADERS
        )
    assert response.status_code == 500 and response.json()["code"] == "internal_error"
    for secret in (marker, INTERNAL, READ, WRITE):
        assert secret not in response.text and secret not in caplog.text


@pytest.mark.parametrize(
    "settings",
    [
        {"knowledge_service_allowed_hosts": ["*"]},
        {"knowledge_service_allowed_hosts": ["https://example.test"]},
        {"knowledge_service_allowed_hosts": []},
        {"knowledge_service_token": "short"},
        {"knowledge_service_write_token": READ},
    ],
)
def test_invalid_access_configuration_fails_closed(tmp_path: Path, settings: dict) -> None:
    values = enabled_settings(tmp_path).model_dump()
    values.update(settings)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)


def test_background_jobs_can_be_cancelled_retried_and_observed(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    doc = shared_document(h)
    key = doc["document_id"]
    queue = AsyncIndexQueue()
    h.services.queue = queue
    endpoint = PREFIX + f"/documents/{key}/index"
    queued = h.client.post(endpoint, headers=WRITE_HEADERS, json={"reindex": True})
    assert queued.status_code == 202 and queued.json()["status"] == "queued"
    assert h.client.get(PREFIX + f"/jobs/{key}", headers=READ_HEADERS).json()["status"] == "queued"
    assert (
        h.client.post(PREFIX + "/search", headers=READ_HEADERS, json={"query": "Friday"}).json()
        == []
    )
    assert h.client.delete(f"/api/v1/documents/{key}/jobs").status_code == 204
    assert (
        h.client.get(PREFIX + f"/jobs/{key}", headers=READ_HEADERS).json()["status"] == "cancelled"
    )
    assert h.client.post(endpoint, headers=WRITE_HEADERS, json={}).json()["status"] == "queued"
    h.client.portal.call(
        queue.start,
        h.services.registry,
        h.services.ollama,
        h.services.qdrant,
        h.services.settings,
        1,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = h.client.get(PREFIX + f"/jobs/{key}", headers=READ_HEADERS).json()
        if job["status"] == "indexed":
            break
        time.sleep(0.01)
    assert job["status"] == "indexed" and job["chunk_count"] > 0


def test_paginated_content_retains_original_pdf_page_label(knowledge_harness: Harness) -> None:
    h = knowledge_harness
    response = h.client.post(
        "/api/v1/documents", files={"file": ("plan.pdf", pdf_bytes(), "application/pdf")}
    )
    doc = response.json()
    assert response.status_code == 201
    h.services.settings.knowledge_service_kb_ids = [UUID(doc["knowledge_base_ids"][0])]
    content = h.client.get(
        PREFIX + f"/documents/{doc['document_id']}/content?offset=0&limit=5", headers=READ_HEADERS
    ).json()
    assert content["pages"][0]["page"] == 1 and content["pages"][0]["text"] == "The r"
