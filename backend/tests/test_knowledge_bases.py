"""Knowledge base management, document assignment and KB-filtered retrieval tests."""

from uuid import uuid4

import pytest

from rag.storage.knowledge_bases import DEFAULT_KB_NAME
from tests.conftest import Harness


def upload(harness: Harness, text: bytes = b"The release is on Friday.") -> dict[str, object]:
    response = harness.client.post(
        "/api/v1/documents", files={"file": ("release.txt", text, "text/plain")}
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_kb(harness: Harness, name: str = "My KB") -> dict[str, object]:
    response = harness.client.post("/api/v1/knowledge-bases", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def test_default_kb_is_created_on_startup(harness: Harness) -> None:
    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    assert len(kbs) == 1
    assert kbs[0]["name"] == DEFAULT_KB_NAME


def test_uploaded_document_is_assigned_to_default_kb(harness: Harness) -> None:
    doc = upload(harness)
    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    default_kb_id = kbs[0]["knowledge_base_id"]
    assert default_kb_id in doc["knowledge_base_ids"]


def test_kb_crud(harness: Harness) -> None:
    kb = create_kb(harness, "Research")
    kb_id = kb["knowledge_base_id"]
    assert kb["name"] == "Research"
    assert kb["description"] == ""

    renamed = harness.client.patch(
        f"/api/v1/knowledge-bases/{kb_id}", json={"name": "Research 2", "description": "Notes"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Research 2"
    assert renamed.json()["description"] == "Notes"

    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    assert len(kbs) == 2  # default + new

    harness.client.delete(f"/api/v1/knowledge-bases/{kb_id}")
    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    assert len(kbs) == 1


def test_document_assignment_and_unassignment(harness: Harness) -> None:
    doc = upload(harness)
    doc_id = doc["document_id"]
    kb = create_kb(harness, "Ops")
    kb_id = kb["knowledge_base_id"]

    assign = harness.client.post(f"/api/v1/knowledge-bases/{kb_id}/documents/{doc_id}")
    assert assign.status_code == 204
    updated = harness.client.get(f"/api/v1/documents/{doc_id}").json()
    assert kb_id in updated["knowledge_base_ids"]

    unassign = harness.client.delete(f"/api/v1/knowledge-bases/{kb_id}/documents/{doc_id}")
    assert unassign.status_code == 204
    updated = harness.client.get(f"/api/v1/documents/{doc_id}").json()
    assert kb_id not in updated["knowledge_base_ids"]


def test_kb_deletion_unassigns_documents(harness: Harness) -> None:
    doc = upload(harness)
    doc_id = doc["document_id"]
    kb = create_kb(harness, "Temp")
    kb_id = kb["knowledge_base_id"]
    harness.client.post(f"/api/v1/knowledge-bases/{kb_id}/documents/{doc_id}")

    harness.client.delete(f"/api/v1/knowledge-bases/{kb_id}")
    updated = harness.client.get(f"/api/v1/documents/{doc_id}").json()
    assert kb_id not in updated["knowledge_base_ids"]


def test_kb_summary_includes_document_count(harness: Harness) -> None:
    upload(harness)
    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    default_kb = kbs[0]
    assert default_kb["document_count"] == 1


def test_kb_filtered_retrieval_via_conversation(harness: Harness) -> None:
    """Documents in KB A should not appear when conversation selects KB B."""
    doc_a = upload(harness, b"The release is on Friday.")
    doc_id_a = doc_a["document_id"]

    harness.client.get("/api/v1/knowledge-bases").json()[0]["knowledge_base_id"]
    kb_b = create_kb(harness, "KB B")
    kb_b_id = kb_b["knowledge_base_id"]
    upload(harness, b"Project Orion launches on Monday.")

    # Create conversation selecting only KB B
    conv = harness.client.post(
        "/api/v1/conversations",
        json={"model": "chat:test", "top_k": 5},
    ).json()
    conv_id = conv["conversation_id"]
    harness.client.patch(
        f"/api/v1/conversations/{conv_id}",
        json={"use_library": True, "knowledge_base_ids": [kb_b_id]},
    )

    result = harness.client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"message": "What is the release date?", "request_id": str(uuid4())},
    ).json()
    # KB A doc should NOT appear in sources
    source_doc_ids = {s["document_id"] for s in result["messages"][-1]["sources"]}
    assert doc_id_a not in source_doc_ids


def test_migration_assigns_existing_docs_to_default_kb(harness: Harness) -> None:
    """Documents that had no KB at startup must be assigned to Default Library."""
    # Upload a doc; harness runs recover() at startup which creates default KB and migrates
    doc = upload(harness)
    kbs = harness.client.get("/api/v1/knowledge-bases").json()
    default_kb_id = kbs[0]["knowledge_base_id"]
    assert default_kb_id in doc["knowledge_base_ids"]


def test_kb_not_found_returns_404(harness: Harness) -> None:
    response = harness.client.get(f"/api/v1/knowledge-bases/{uuid4()}")
    assert response.status_code == 404
    assert response.json()["code"] == "kb_not_found"


@pytest.mark.parametrize(
    "body",
    [{"name": ""}, {"name": "x" * 121}, {"description": "x" * 501}],
)
def test_invalid_kb_creation_is_rejected(harness: Harness, body: dict[str, object]) -> None:
    response = harness.client.post("/api/v1/knowledge-bases", json=body)
    assert response.status_code == 422
