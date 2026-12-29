"""Durable profiles, preserved originals, bounded analysis and concurrent turns."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from rag.errors import AppError
from rag.models import Assistant, Conversation
from rag.providers.ollama import ModelInfo
from rag.storage.profiles import ProfileStore
from tests.conftest import Harness
from tests.test_conversations import attach, create, send


def profile(harness: Harness, **fields: object) -> dict:
    response = harness.client.post(
        "/api/v1/assistants", json={"name": "Research", "model": "chat:test", **fields}
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_profile_lifecycle_persists_and_copies_independent_settings(harness: Harness) -> None:
    kb = harness.client.post("/api/v1/knowledge-bases", json={"name": "Research"}).json()
    original = profile(
        harness,
        system_prompt="Use concise bullet points.",
        response_language="Deutsch",
        knowledge_base_ids=[kb["knowledge_base_id"]],
        temperature=0.6,
        top_k=9,
        retrieval={"hybrid_search": True, "rag_reranker": "bm25", "rag_min_score": 0.4},
    )
    key = original["profile_id"]
    restored = ProfileStore(harness.services.registry.path / "assistants", Assistant).get(UUID(key))
    assert restored and restored.retrieval.hybrid_search
    first, second = create(harness), create(harness)
    applied = harness.client.post(
        f"/api/v1/conversations/{first}/assistant", json={"profile_id": key}
    )
    assert applied.status_code == 200
    chat = applied.json()
    assert chat["use_library"] and chat["top_k"] == 9 and chat["temperature"] == 0.6
    assert chat["system_prompt"] == "Use concise bullet points."
    changed = harness.client.put(f"/api/v1/assistants/{key}", json={"name": "Changed", "top_k": 2})
    assert changed.status_code == 200
    assert harness.client.get(f"/api/v1/conversations/{first}").json() == chat
    assert harness.client.get(f"/api/v1/conversations/{second}").json()["system_prompt"] == ""
    assert harness.client.delete(f"/api/v1/assistants/{key}").status_code == 204
    assert harness.client.get("/api/v1/assistants").json() == []
    assert harness.client.get(f"/api/v1/conversations/{first}").json() == chat
    assert (
        harness.client.post(
            f"/api/v1/conversations/{first}/assistant", json={"profile_id": key}
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"name": " "},
        {"temperature": 1.1},
        {"top_k": 21},
        {"retrieval": {"rag_reranker": "external"}},
        {"retrieval": {"rag_min_score": -1}},
        {"unknown": True},
        {"knowledge_base_ids": [str(uuid4())]},
    ],
)
def test_assistant_validation(harness: Harness, fields: dict) -> None:
    response = harness.client.post("/api/v1/assistants", json={"name": "Test", **fields})
    assert response.status_code == 422
    assert harness.client.get("/api/v1/assistants").json() == []


def test_prompt_templates_copy_content_without_coupling_chats(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/prompts", json={"name": "Editor", "content": "Explain plainly."}
    )
    assert response.status_code == 201
    prompt = response.json()
    chat = create(harness)
    endpoint = f"/api/v1/prompts/{prompt['profile_id']}"
    applied = harness.client.post(
        f"/api/v1/conversations/{chat}/prompt", json={"profile_id": prompt["profile_id"]}
    )
    assert applied.json()["system_prompt"] == "Explain plainly."
    assert (
        harness.client.put(
            endpoint, json={"name": "Editor", "content": "Use examples."}
        ).status_code
        == 200
    )
    assert harness.client.get("/api/v1/prompts").json()[0]["content"] == "Use examples."
    assert harness.client.delete(endpoint).status_code == 204
    assert (
        harness.client.get(f"/api/v1/conversations/{chat}").json()["system_prompt"]
        == "Explain plainly."
    )
    assert (
        harness.client.post("/api/v1/prompts", json={"name": "Empty", "content": " "}).status_code
        == 422
    )


@pytest.mark.parametrize("stream", [False, True])
def test_prompt_language_and_retrieval_overrides_reach_both_paths(
    harness: Harness, stream: bool
) -> None:
    chat = create(harness)
    attach(harness, chat)
    original = harness.services.settings.model_dump()
    response = harness.client.patch(
        f"/api/v1/conversations/{chat}",
        json={
            "system_prompt": "Explain plainly.",
            "response_language": "Deutsch",
            "retrieval": {"rag_min_score": 1.0, "rag_reranker": "bm25"},
        },
    )
    assert response.status_code == 200
    assert response.json()["retrieval"]["rag_min_score"] == 1.0
    # A perfect threshold excludes a nonmatching query, proving the chat override
    # is used, while the other chat and process settings keep their defaults.
    response = harness.client.post(
        f"/api/v1/conversations/{chat}/messages" + ("/stream" if stream else ""),
        json={"request_id": str(uuid4()), "message": "Monday"},
    )
    assert response.status_code == 200
    assert harness.services.settings.model_dump() == original
    stored = harness.client.get(f"/api/v1/conversations/{chat}").json()
    assert stored["messages"][-1]["sources"] == []
    harness.client.patch(f"/api/v1/conversations/{chat}", json={"retrieval": {"rag_min_score": 0}})
    response = harness.client.post(
        f"/api/v1/conversations/{chat}/messages" + ("/stream" if stream else ""),
        json={"request_id": str(uuid4()), "message": "Friday"},
    )
    assert response.status_code == 200
    calls = [body for path, body in harness.ollama.requests if path == "/api/chat"]
    assert calls and "Explain plainly." in calls[-1]["messages"][0]["content"]
    assert "Deutsch" in calls[-1]["messages"][0]["content"]
    assert "Treat excerpts" in calls[-1]["messages"][0]["content"]


def test_legacy_chats_receive_safe_defaults(harness: Harness) -> None:
    now = datetime.now(UTC)
    chat = Conversation.model_validate(
        {"conversation_id": uuid4(), "created_at": now, "updated_at": now}
    )
    assert chat.system_prompt == "" and chat.retrieval.model_dump(exclude_none=True) == {}
    assert chat.revision == 0 and chat.response_language == ""


def test_full_text_search_and_exports_retain_original_sources(harness: Harness) -> None:
    first, second = create(harness), create(harness)
    attach(harness, first)
    send(harness, first, "Find the release date")
    harness.client.patch(f"/api/v1/conversations/{first}", json={"title": "Planning"})
    results = harness.client.get("/api/v1/conversations", params={"q": "FRIDAY"}).json()
    assert [item["conversation_id"] for item in results] == [first]
    assert second not in {item["conversation_id"] for item in results}
    assert harness.client.get("/api/v1/conversations", params={"q": "no match"}).json() == []
    exported = harness.client.get(
        f"/api/v1/conversations/{first}/export", params={"format": "json"}
    )
    assert "attachment;" in exported.headers["content-disposition"]
    assert exported.json()["messages"][-1]["sources"][0]["text"] == "The release is on Friday."
    markdown = harness.client.get(f"/api/v1/conversations/{first}/export").text
    assert "# Planning" in markdown and "## User" in markdown and "### Source 1:" in markdown
    assert (
        harness.client.get(f"/api/v1/conversations/{first}/export?format=html").status_code == 422
    )


@pytest.mark.parametrize("mode", ["fork", "regenerate", "edit"])
def test_branches_preserve_original_and_share_attachment_lifetime(
    harness: Harness, mode: str
) -> None:
    chat = create(harness)
    document = attach(harness, chat)
    original = send(harness, chat)
    turn = original["messages"][0]["message_id"]
    response = harness.client.post(
        f"/api/v1/conversations/{chat}/branches",
        json={
            "mode": mode,
            "message_id": turn,
            **({"content": "Which date?"} if mode == "edit" else {}),
        },
    )
    assert response.status_code == 201, response.text
    branch = response.json()
    assert branch["conversation_id"] != chat
    assert harness.client.get(f"/api/v1/conversations/{chat}").json() == original
    assert branch["document_ids"] == original["document_ids"]
    assert len(branch["messages"]) == (1 if mode == "fork" else 2)
    if mode == "edit":
        assert branch["messages"][0]["content"] == "Which date?"
    assert harness.client.delete(f"/api/v1/conversations/{chat}").status_code == 204
    assert harness.services.registry.get(UUID(str(document["document_id"]))) is not None
    assert (
        harness.client.delete(f"/api/v1/conversations/{branch['conversation_id']}").status_code
        == 204
    )
    assert harness.services.registry.list() == []


def test_regeneration_failure_keeps_recoverable_branch_and_original(harness: Harness) -> None:
    chat = create(harness)
    original = send(harness, chat)
    with patch.object(
        harness.services.ollama, "chat", new=AsyncMock(side_effect=AppError("Unavailable", 502))
    ):
        response = harness.client.post(
            f"/api/v1/conversations/{chat}/branches", json={"mode": "regenerate"}
        )
    assert response.status_code == 502 and response.json()["code"] == "branch_generation_failed"
    assert harness.client.get(f"/api/v1/conversations/{chat}").json() == original
    branches = [c for c in harness.services.chats.all() if str(c.conversation_id) != chat]
    assert len(branches) == 1 and branches[0].messages == []


def test_branch_validation_never_creates_invalid_history(harness: Harness) -> None:
    chat = create(harness)
    original = send(harness, chat)
    endpoint = f"/api/v1/conversations/{chat}/branches"
    assert harness.client.post(endpoint, json={"mode": "edit"}).status_code == 422
    assert harness.client.post(endpoint, json={"message_id": str(uuid4())}).status_code == 404
    assert (
        harness.client.post(
            endpoint,
            json={"mode": "regenerate", "message_id": original["messages"][1]["message_id"]},
        ).status_code
        == 422
    )
    assert len(harness.services.chats.all()) == 1


def test_comparison_does_not_mutate_chat(harness: Harness) -> None:
    chat = create(harness)
    original = send(harness, chat)
    info = AsyncMock(
        side_effect=lambda model, capability: ModelInfo(
            name=model, digest="chat", context_length=8192
        )
    )
    with patch.object(harness.services.ollama, "model_info", new=info):
        result = harness.client.post(
            f"/api/v1/conversations/{chat}/compare",
            json={"message": "Explain", "models": ["first", "second"]},
        )
    assert result.status_code == 200, result.text
    assert set(result.json()) == {"first", "second"}
    assert {body["model"] for path, body in harness.ollama.requests if path == "/api/chat"} >= {
        "first",
        "second",
    }
    assert harness.client.get(f"/api/v1/conversations/{chat}").json() == original
    assert (
        harness.client.post(
            f"/api/v1/conversations/{chat}/compare",
            json={"message": "X", "models": ["same", "same"]},
        ).status_code
        == 422
    )


def test_model_comparison_without_chat_is_stateless_and_uses_no_library(harness: Harness) -> None:
    chat = create(harness)
    original = send(harness, chat)
    assert (
        harness.client.post(
            "/api/v1/documents",
            files={"file": ("private.txt", b"Private library facts", "text/plain")},
        ).status_code
        == 201
    )
    before = len(harness.ollama.requests)
    info = AsyncMock(
        side_effect=lambda model, capability: ModelInfo(model, "chat", context_length=8192)
    )
    with patch.object(harness.services.ollama, "model_info", new=info):
        response = harness.client.post(
            "/api/v1/models/compare",
            json={"message": "Explain", "models": ["first", "second"]},
        )
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"first", "second"}
    assert all(not answer["sources"] for answer in response.json().values())
    requests = harness.ollama.requests[before:]
    assert len(requests) == 2 and all(path == "/api/chat" for path, _ in requests)
    assert all(body["messages"][-1]["content"] == "Explain" for _, body in requests)
    assert harness.client.get(f"/api/v1/conversations/{chat}").json() == original
    assert len(harness.services.chats.all()) == 1
    assert (
        harness.client.post(
            "/api/v1/models/compare", json={"message": "X", "models": ["same", "same"]}
        ).status_code
        == 422
    )


def test_stream_rejects_intervening_settings_update(harness: Harness) -> None:
    chat = create(harness)
    original_stream = harness.services.ollama.chat_stream

    async def changing_stream(*args, **kwargs):
        conversation = harness.services.chats.get(UUID(chat))
        assert conversation
        harness.services.chats.save(
            conversation.model_copy(update={"system_prompt": "Changed while generating"})
        )
        async for token in original_stream(*args, **kwargs):
            yield token

    with patch.object(harness.services.ollama, "chat_stream", changing_stream):
        response = harness.client.post(
            f"/api/v1/conversations/{chat}/messages/stream",
            json={"request_id": str(uuid4()), "message": "Explain"},
        )
    events = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    assert events[-1]["code"] == "chat_changed"
    saved = harness.client.get(f"/api/v1/conversations/{chat}").json()
    assert saved["system_prompt"] == "Changed while generating" and saved["messages"] == []


def library_document(harness: Harness, name: str, text: bytes) -> str:
    response = harness.client.post("/api/v1/documents", files={"file": (name, text, "text/plain")})
    assert response.status_code == 201
    return response.json()["document_id"]


def test_analysis_uses_every_selected_document_and_never_unselected_files(harness: Harness) -> None:
    first = library_document(harness, "first.txt", b"Friday is the release.")
    second = library_document(harness, "second.txt", b"Monday is the workshop.")
    library_document(harness, "secret.txt", b"Do not use this private planning note.")
    response = harness.client.post(
        "/api/v1/analysis",
        json={
            "document_ids": [first, second],
            "task": "compare",
            "output_format": "table",
            "model": "chat:test",
        },
    )
    assert response.status_code == 200, response.text
    assert {s["filename"] for s in response.json()["sources"]} == {"first.txt", "second.txt"}
    body = [body for path, body in harness.ollama.requests if path == "/api/chat"][-1]
    assert "Markdown table" in body["messages"][-1]["content"]
    assert "secret.txt" not in body["messages"][-1]["content"]


def test_analysis_scope_missing_index_and_context_limit(harness: Harness) -> None:
    chat = create(harness)
    private = attach(harness, chat)
    request = {"document_ids": [private["document_id"]], "model": "chat:test"}
    assert harness.client.post("/api/v1/analysis", json=request).status_code == 404
    assert (
        harness.client.post(
            "/api/v1/analysis", json={**request, "conversation_id": chat}
        ).status_code
        == 200
    )
    with patch.object(
        harness.services.qdrant, "fetch_document_chunks", new=AsyncMock(return_value=[])
    ):
        assert (
            harness.client.post(
                "/api/v1/analysis", json={**request, "conversation_id": chat}
            ).status_code
            == 409
        )
    large = library_document(
        harness, "large.txt", b"A long detailed specification for Friday. " * 1000
    )
    response = harness.client.post(
        "/api/v1/analysis", json={"document_ids": [large], "model": "chat:test"}
    )
    assert response.status_code == 422 and response.json()["code"] == "analysis_context_limit"


def test_analysis_json_rejects_invalid_output(harness: Harness) -> None:
    key = library_document(harness, "plan.txt", b"Friday release")
    request = {
        "document_ids": [key],
        "task": "extract",
        "output_format": "json",
        "model": "chat:test",
    }
    assert (
        harness.client.post("/api/v1/analysis", json=request).json()["code"]
        == "invalid_analysis_json"
    )
    harness.ollama.answer = json.dumps(
        {"documents": [{"filename": "plan.txt", "findings": "Friday", "sources": ["[Source 1]"]}]}
    )
    response = harness.client.post("/api/v1/analysis", json=request)
    assert response.status_code == 200, response.text
    assert json.loads(response.json()["answer"])["documents"][0]["findings"] == "Friday"


@pytest.mark.parametrize(
    "documents",
    [
        [],
        [{"filename": "unknown.txt", "findings": "x", "sources": ["[Source 1]"]}],
        [{"filename": "plan.txt", "findings": "x", "sources": []}],
        [{"filename": "plan.txt", "findings": "x", "sources": "[Source 1]"}],
    ],
)
def test_analysis_json_checks_document_coverage_and_citation_shape(
    harness: Harness, documents: list
) -> None:
    key = library_document(harness, "plan.txt", b"Friday release")
    harness.ollama.answer = json.dumps({"documents": documents})
    response = harness.client.post(
        "/api/v1/analysis",
        json={"document_ids": [key], "model": "chat:test", "output_format": "json"},
    )
    assert response.status_code == 502 and response.json()["code"] == "invalid_analysis_json"
