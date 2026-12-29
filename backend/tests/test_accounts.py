"""Server-mode lifecycle, user isolation and named read-only KB sharing."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from qdrant_client import AsyncQdrantClient

from rag.accounts import Principal
from rag.auth_models import UserUpdate
from rag.errors import AppError
from rag.main import create_app
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.services import Services
from rag.storage.documents import DocumentRegistry
from tests.conftest import Harness, OllamaStub
from tests.test_knowledge_service import enabled_settings

PASSWORD = "synthetic-password-for-tests"


def headers(grant: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + grant["access_token"]}


def login(h: Harness, username: str = "admin", password: str = PASSWORD) -> dict:
    response = h.client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Harness]:
    settings = enabled_settings(tmp_path / "data", auth_enabled=True, auth_admin_password=PASSWORD)
    stub = OllamaStub()
    services = Services(
        settings,
        DocumentRegistry(settings.document_storage_path),
        OllamaClient("http://ollama.test", transport=httpx.MockTransport(stub.respond)),
        QdrantProvider("http://qdrant.test", "server_test", AsyncQdrantClient(":memory:")),
    )
    with TestClient(create_app(services=services)) as client:
        yield Harness(client, services, stub)


def add_user(h: Harness, admin: dict, username: str) -> dict:
    response = h.client.post(
        "/api/v1/auth/users",
        headers=headers(admin),
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 201, response.text
    return login(h, username)


def test_login_logout_admin_and_password_revocation(server: Harness) -> None:
    h = server
    assert h.client.get("/api/v1/conversations").status_code == 401
    admin = login(h)
    alice = add_user(h, admin, "alice")
    assert h.client.get("/api/v1/auth/users", headers=headers(alice)).status_code == 403
    assert (
        h.client.patch(
            "/api/v1/auth/users/" + admin["user"]["user_id"],
            headers=headers(admin),
            json={"enabled": False},
        ).json()["code"]
        == "last_admin"
    )
    assert (
        h.client.post(
            "/api/v1/auth/password",
            headers=headers(alice),
            json={"current_password": PASSWORD, "new_password": "a-new-synthetic-password"},
        ).status_code
        == 204
    )
    assert h.client.get("/api/v1/auth/me", headers=headers(alice)).status_code == 401
    changed = login(h, "alice", "a-new-synthetic-password")
    assert h.client.post("/api/v1/auth/logout", headers=headers(changed)).status_code == 204
    assert h.client.get("/api/v1/auth/me", headers=headers(changed)).status_code == 401
    assert PASSWORD not in (h.services.registry.path / "accounts.sqlite3").read_bytes().decode(
        "latin1"
    )


def test_every_record_family_is_private_and_dedup_is_per_owner(server: Harness) -> None:
    h = server
    admin = login(h)
    alice, bob = add_user(h, admin, "alice"), add_user(h, admin, "bobby")
    a, b = headers(alice), headers(bob)
    chat = h.client.post("/api/v1/conversations", headers=a, json={"model": "chat:test"}).json()
    profile = h.client.post(
        "/api/v1/assistants", headers=a, json={"name": "Private assistant"}
    ).json()
    doc = h.client.post(
        "/api/v1/documents",
        headers=a,
        files={"file": ("private.txt", b"Friday release", "text/plain")},
    ).json()
    duplicate = h.client.post(
        "/api/v1/documents",
        headers=b,
        files={"file": ("private.txt", b"Friday release", "text/plain")},
    ).json()
    assert doc["document_id"] != duplicate["document_id"]
    assert doc["owner_id"] == alice["user"]["user_id"]
    assert h.client.get("/api/v1/conversations", headers=b).json() == []
    assert h.client.get("/api/v1/assistants", headers=b).json() == []
    for suffix in ["", "/export", "/documents"]:
        assert (
            h.client.get(
                f"/api/v1/conversations/{chat['conversation_id']}{suffix}", headers=b
            ).status_code
            == 404
        )
    for suffix in ["", "/text", "/chunks"]:
        assert (
            h.client.get(f"/api/v1/documents/{doc['document_id']}{suffix}", headers=b).status_code
            == 404
        )
    assert (
        h.client.delete(f"/api/v1/assistants/{profile['profile_id']}", headers=b).status_code == 404
    )
    assert (
        h.client.post(
            f"/api/v1/conversations/{chat['conversation_id']}/branches", headers=b, json={}
        ).status_code
        == 404
    )
    assert (
        h.client.get(
            f"/api/v1/conversations/{chat['conversation_id']}", headers=headers(admin)
        ).status_code
        == 404
    )


def test_read_only_sharing_and_revocation(server: Harness) -> None:
    h = server
    admin = login(h)
    alice, bob = add_user(h, admin, "alice"), add_user(h, admin, "bobby")
    a, b = headers(alice), headers(bob)
    doc = h.client.post(
        "/api/v1/documents",
        headers=a,
        files={"file": ("shared.txt", b"Friday release", "text/plain")},
    ).json()
    kb = doc["knowledge_base_ids"][0]
    assert (
        h.client.patch(
            f"/api/v1/knowledge-bases/{kb}",
            headers=a,
            json={"shared_with": [bob["user"]["user_id"]]},
        ).status_code
        == 200
    )
    assert h.client.get(f"/api/v1/documents/{doc['document_id']}", headers=b).status_code == 200
    assert h.client.get("/api/v1/knowledge-bases", headers=b).json()[0]["can_edit"] is False
    assert h.client.post("/api/v1/search", headers=b, json={"query": "Friday"}).json()
    assert h.client.delete(f"/api/v1/documents/{doc['document_id']}", headers=b).status_code == 403
    assert h.client.delete(f"/api/v1/knowledge-bases/{kb}", headers=b).status_code == 403
    assert (
        h.client.patch(
            f"/api/v1/knowledge-bases/{kb}", headers=b, json={"name": "Stolen"}
        ).status_code
        == 403
    )
    assert (
        h.client.post(
            f"/api/v1/knowledge/documents/{doc['document_id']}/index",
            headers=b,
            json={"reindex": True},
        ).status_code
        == 403
    )
    assert (
        h.client.patch(
            f"/api/v1/knowledge-bases/{kb}", headers=a, json={"shared_with": []}
        ).status_code
        == 200
    )
    assert h.client.get(f"/api/v1/documents/{doc['document_id']}", headers=b).status_code == 404


def test_preferences_personal_tokens_and_disabled_accounts(server: Harness) -> None:
    h = server
    admin = login(h)
    user = add_user(h, admin, "alice")
    assert (
        h.client.put(
            "/api/v1/auth/preferences", headers=headers(user), json={"language": "de", "top_k": 9}
        ).status_code
        == 200
    )
    assert h.client.get("/api/v1/auth/preferences", headers=headers(user)).json()["top_k"] == 9
    assert h.client.get("/api/v1/auth/preferences", headers=headers(admin)).json()["top_k"] is None
    token = h.client.post(
        "/api/v1/auth/tokens", headers=headers(user), json={"name": "Agent", "expires_days": 2}
    ).json()
    assert h.client.get("/api/v1/auth/me", headers=headers(token)).json()["username"] == "alice"
    listing = h.client.get("/api/v1/auth/tokens", headers=headers(user)).text
    assert token["access_token"] not in listing
    assert (
        h.client.patch(
            "/api/v1/auth/users/" + user["user"]["user_id"],
            headers=headers(admin),
            json={"enabled": False},
        ).status_code
        == 200
    )
    assert h.client.get("/api/v1/auth/me", headers=headers(token)).status_code == 401


@pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])
async def test_personal_mcp_tokens_are_user_scoped(server: Harness, mode: str) -> None:
    h = server
    admin = login(h)
    alice, bob = add_user(h, admin, "alice"), add_user(h, admin, "bobby")
    doc = h.client.post(
        "/api/v1/documents",
        headers=headers(alice),
        files={"file": ("private.txt", b"Friday release", "text/plain")},
    ).json()
    for grant, expected in [(alice, 1), (bob, 0)]:
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=h.client.app), headers=headers(grant)
            ) as http,
            Client(
                streamable_http_client("http://testserver/mcp", http_client=http), mode=mode
            ) as client,
        ):
            documents = await client.call_tool("list_documents", {})
            assert not documents.is_error and documents.structured_content["total"] == expected
            if not expected:
                denied = await client.call_tool("get_document", {"document_id": doc["document_id"]})
                assert denied.is_error


def test_source_paths_records_and_periodic_sync_are_owner_scoped(server: Harness, tmp_path: Path):
    h = server
    admin = login(h)
    alice, bob = add_user(h, admin, "alice"), add_user(h, admin, "bobby")
    a, b = headers(alice), headers(bob)
    root = tmp_path / "alice-source"
    root.mkdir()
    (root / "example.txt").write_text("Friday release", encoding="utf-8")
    assert (
        h.client.post(
            "/api/v1/sources", headers=a, json={"name": "Private", "path": str(root)}
        ).status_code
        == 403
    )
    assert (
        h.client.patch(
            "/api/v1/auth/users/" + alice["user"]["user_id"],
            headers=headers(admin),
            json={"source_roots": [str(root)]},
        ).status_code
        == 200
    )
    source = h.client.post(
        "/api/v1/sources", headers=a, json={"name": "Private", "path": str(root)}
    ).json()
    key = source["source_id"]
    assert source["owner_id"] == alice["user"]["user_id"]
    assert h.client.get("/api/v1/sources", headers=b).json() == []
    for suffix in ["", "/history"]:
        assert h.client.get(f"/api/v1/sources/{key}{suffix}", headers=b).status_code == 404
    assert h.client.post(f"/api/v1/sources/{key}/sync", headers=b).status_code == 404
    h.client.portal.call(h.services.scheduler.trigger, UUID(key), h.services)
    documents = h.client.get("/api/v1/documents", headers=a).json()
    assert len(documents) == 1 and documents[0]["owner_id"] == alice["user"]["user_id"]
    assert h.client.get("/api/v1/documents", headers=b).json() == []
    assert (
        h.client.patch(
            "/api/v1/auth/users/" + alice["user"]["user_id"],
            headers=headers(admin),
            json={"source_roots": []},
        ).status_code
        == 200
    )
    with pytest.raises(AppError, match="not assigned"):
        h.client.portal.call(h.services.scheduler.trigger, UUID(key), h.services)
    scoped = h.services.for_principal(Principal("user", UUID(alice["user"]["user_id"])))
    h.services.accounts.update(
        UUID(alice["user"]["user_id"]), UserUpdate(source_roots=[str(tmp_path)])
    )
    with pytest.raises(AppError, match="Internal"):
        scoped.authorize_source_path(h.services.registry.path)


def test_recovery_keeps_orphaned_library_documents_in_their_owners_kb(server: Harness):
    h = server
    admin = login(h)
    alice = add_user(h, admin, "alice")
    document = h.client.post(
        "/api/v1/documents",
        headers=headers(alice),
        files={"file": ("orphan.txt", b"Friday release", "text/plain")},
    ).json()
    meta = h.services.registry.get(UUID(document["document_id"]))
    h.services.registry.save(meta.model_copy(update={"knowledge_base_ids": []}))
    h.services._migrate_library_documents(h.services._ensure_default_kb())
    restored = h.services.registry.get(meta.document_id)
    assert h.services.kb_store.get(restored.knowledge_base_ids[0]).owner_id == meta.owner_id
    assert h.client.get("/api/v1/documents", headers=headers(admin)).json() == []


def test_login_rate_limit_expiry_and_concurrent_password_reset(server: Harness, monkeypatch):
    h = server
    grant = login(h)
    accounts = h.services.accounts
    with accounts.connect() as db:
        db.execute("UPDATE tokens SET expires_at=0")
    assert h.client.get("/api/v1/auth/me", headers=headers(grant)).status_code == 401
    original_issue = accounts.issue

    def reset_before_issue(*args, **kwargs):
        accounts.update(
            UUID(grant["user"]["user_id"]), UserUpdate(password="another-synthetic-password")
        )
        return original_issue(*args, **kwargs)

    monkeypatch.setattr(accounts, "issue", reset_before_issue)
    response = h.client.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 401
    for _ in range(10):
        assert (
            h.client.post(
                "/api/v1/auth/login", json={"username": "unknown", "password": PASSWORD}
            ).status_code
            == 401
        )
    assert (
        h.client.post(
            "/api/v1/auth/login", json={"username": "unknown", "password": PASSWORD}
        ).status_code
        == 429
    )


def test_downgrade_and_owner_forgery_are_rejected(server: Harness):
    h = server
    admin = login(h)
    assert (
        h.client.post(
            "/api/v1/conversations", headers=headers(admin), json={"owner_id": str(uuid4())}
        ).status_code
        == 422
    )
    h.services.settings.auth_enabled = False
    try:
        with pytest.raises(AppError, match="user accounts"):
            h.services.initialize_auth()
    finally:
        h.services.settings.auth_enabled = True


def test_new_metadata_original_and_sparse_endpoints_respect_named_sharing(server):
    h = server
    admin = login(h)
    alice, bob = add_user(h, admin, "alice"), add_user(h, admin, "bobby")
    a, b = headers(alice), headers(bob)
    document = h.client.post(
        "/api/v1/documents",
        headers=a,
        files={
            "file": ("private-identifier.txt", b"Rare fault ZX991 needs a restart.", "text/plain")
        },
    ).json()
    key = document["document_id"]
    public = document["knowledge_base_ids"][0]
    hidden = h.client.post(
        "/api/v1/knowledge-bases", headers=a, json={"name": "Private organization"}
    ).json()["knowledge_base_id"]
    assert h.client.patch(
        f"/api/v1/documents/{key}",
        headers=a,
        json={"knowledge_base_ids": [public, hidden], "tags": ["Reviewed"]},
    ).is_success
    assert h.client.get(f"/api/v1/documents/{key}/original", headers=b).status_code == 404
    assert h.client.get("/api/v1/documents/stats", headers=b).json()["documents"] == 0
    assert (
        h.client.post(
            "/api/v1/search",
            headers=b,
            json={"query": "ZX991", "retrieval": {"hybrid_search": True}},
        ).json()
        == []
    )
    assert h.client.patch(
        f"/api/v1/knowledge-bases/{public}",
        headers=a,
        json={"shared_with": [bob["user"]["user_id"]]},
    ).is_success
    visible = h.client.get(f"/api/v1/documents/{key}", headers=b).json()
    assert visible["knowledge_base_ids"] == [public] and visible["manual_knowledge_base_ids"] == [
        public
    ]
    assert (
        h.client.get(f"/api/v1/documents/{key}/original", headers=b).content
        == b"Rare fault ZX991 needs a restart."
    )
    assert (
        h.client.patch(f"/api/v1/documents/{key}", headers=b, json={"tags": ["stolen"]}).status_code
        == 403
    )
    hits = h.client.post(
        "/api/v1/search", headers=b, json={"query": "ZX991", "retrieval": {"hybrid_search": True}}
    ).json()
    assert len(hits) == 1 and hits[0]["document_id"] == key
    assert h.client.get("/api/v1/documents/stats", headers=b).json()["tags"] == {"Reviewed": 1}
