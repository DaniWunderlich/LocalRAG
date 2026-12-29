"""Remaining roadmap contracts: metadata, independent sparse search and safe versions."""

import asyncio
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from rag.ingestion.queue import AsyncIndexQueue


def upload(h, name="release.txt", text=b"Friday release"):
    response = h.client.post("/api/v1/documents", files={"file": (name, text, "text/plain")})
    assert response.status_code == 201, response.text
    return response.json()


def source(h, path, kb=None):
    response = h.client.post(
        "/api/v1/sources",
        json={"name": path.name, "path": str(path), "knowledge_base_ids": [kb] if kb else []},
    )
    assert response.status_code == 201, response.text
    return response.json()["source_id"]


def sync(h, key):
    response = h.client.post(f"/api/v1/sources/{key}/sync")
    assert response.status_code == 202, response.text
    return response.json()


def test_document_metadata_filters_statistics_and_original(harness):
    h = harness
    doc = upload(h)
    key = doc["document_id"]
    assert doc["embedding_model"] == "embed:test" and doc["progress"] == 100
    assert doc["indexed_at"] and doc["created_at"] is None
    kb = h.client.post("/api/v1/knowledge-bases", json={"name": "Project"}).json()[
        "knowledge_base_id"
    ]
    updated = h.client.patch(
        f"/api/v1/documents/{key}",
        json={"tags": ["Release", "release", "Critical"], "knowledge_base_ids": [kb]},
    ).json()
    assert updated["tags"] == ["release", "Critical"] and updated["knowledge_base_ids"] == [kb]
    assert (
        len(
            h.client.get(
                "/api/v1/documents",
                params={"tag": "CRITICAL", "content_type": "text/plain", "knowledge_base_id": kb},
            ).json()
        )
        == 1
    )
    assert h.client.get("/api/v1/documents", params={"tag": "other"}).json() == []
    assert h.client.get("/api/v1/documents", params={"min_bytes": 1000}).json() == []
    assert (
        h.client.get("/api/v1/documents", params={"imported_before": "2000-01-01T00:00:00Z"}).json()
        == []
    )
    stats = h.client.get("/api/v1/documents/stats").json()
    assert (
        stats["documents"] == 1
        and stats["chunks"] == doc["chunk_count"]
        and stats["tags"]["Critical"] == 1
    )
    original = h.client.get(f"/api/v1/documents/{key}/original")
    assert (
        original.content == b"Friday release"
        and "attachment" in original.headers["content-disposition"]
    )
    assert h.client.patch(f"/api/v1/documents/{key}", json={"tags": ["\n"]}).status_code == 422
    assert h.client.patch(f"/api/v1/documents/{key}", json={"knowledge_base_ids": []}).is_success
    h.services._migrate_library_documents(h.services._ensure_default_kb())
    assert h.services.registry.get(UUID(key)).knowledge_base_ids == []


def test_sparse_search_finds_documents_outside_dense_candidates(harness):
    h = harness
    exact = upload(h, "rare.txt", b"Fault ZX991 needs a restart after 19 seconds.")
    upload(h, "other.txt", b"Friday release schedule")
    with patch.object(h.services.qdrant, "search", new=AsyncMock(return_value=[])):
        plain = h.client.post(
            "/api/v1/search", json={"query": "ZX991", "retrieval": {"hybrid_search": False}}
        )
        hybrid = h.client.post(
            "/api/v1/search", json={"query": "ZX991", "retrieval": {"hybrid_search": True}}
        )
    assert plain.json() == []
    assert hybrid.json()[0]["document_id"] == exact["document_id"]
    assert hybrid.json()[0]["score_kind"] == "bm25" and hybrid.json()[0]["fusion_score"] > 0
    assert not h.services.settings.hybrid_search


def test_shared_source_versions_and_failed_replacement_preserve_working_bindings(harness, tmp_path):
    h = harness
    a, b = tmp_path / "source-a", tmp_path / "source-b"
    a.mkdir()
    b.mkdir()
    (a / "release.txt").write_text("Friday release", encoding="utf-8")
    (b / "release.txt").write_text("Friday release", encoding="utf-8")
    sa, sb = source(h, a), source(h, b)
    assert sync(h, sa)["added"] == 1 and sync(h, sb)["skipped"] == 1
    old = h.client.get("/api/v1/documents").json()[0]
    assert set(old["source_ids"]) == {sa, sb}
    (a / "release.txt").write_text("Monday maintenance", encoding="utf-8")
    h.ollama.fail_embeddings = True
    assert sync(h, sa)["status"] == "partial"
    assert (
        str(h.services.sync_records.get(UUID(sa), "release.txt").document_id) == old["document_id"]
    )
    assert h.services.registry.get(UUID(old["document_id"])).status == "indexed"
    h.ollama.fail_embeddings = False
    assert sync(h, sa)["changed"] == 1
    a_id = h.services.sync_records.get(UUID(sa), "release.txt").document_id
    b_id = h.services.sync_records.get(UUID(sb), "release.txt").document_id
    assert a_id != b_id and str(b_id) == old["document_id"]
    assert h.services.registry.get(a_id).version == 2
    assert h.client.delete(f"/api/v1/sources/{sa}?remove_documents=true").status_code == 204
    assert h.services.registry.get(b_id).status == "indexed"
    assert h.services.registry.file_path(b_id).read_bytes() == b"Friday release"


def test_manual_document_and_chat_evidence_survive_source_deletion_or_change(harness, tmp_path):
    h = harness
    directory = tmp_path / "documents"
    directory.mkdir()
    (directory / "same.txt").write_bytes(b"Friday release")
    manual = upload(h)
    key = source(h, directory)
    sync(h, key)
    h.client.delete(f"/api/v1/sources/{key}?remove_documents=true")
    assert h.services.registry.get(UUID(manual["document_id"])).in_library
    (directory / "same.txt").write_bytes(b"Monday workshop")
    key = source(h, directory)
    sync(h, key)
    record = h.services.sync_records.get(UUID(key), "same.txt")
    chat = h.client.post("/api/v1/conversations", json={"model": "chat:test"}).json()[
        "conversation_id"
    ]
    attachment = h.client.post(
        f"/api/v1/conversations/{chat}/documents",
        files={"file": ("same.txt", b"Monday workshop", "text/plain")},
    ).json()
    assert attachment["document_id"] == str(record.document_id)
    (directory / "same.txt").write_bytes(b"A new Tuesday plan")
    sync(h, key)
    historical = h.services.registry.get(record.document_id)
    assert historical is not None and not historical.in_library
    assert (
        h.client.get(f"/api/v1/documents/{record.document_id}/original").content
        == b"Monday workshop"
    )


def test_source_kb_contributions_and_manual_pins_remain_independent(harness, tmp_path):
    h = harness
    kbs = [
        h.client.post("/api/v1/knowledge-bases", json={"name": name}).json()["knowledge_base_id"]
        for name in ("One", "Two", "Three")
    ]
    directories = [tmp_path / "one", tmp_path / "two"]
    for path in directories:
        path.mkdir()
        (path / "shared.txt").write_bytes(b"Friday release")
    sa, sb = [source(h, path, kb) for path, kb in zip(directories, kbs, strict=False)]
    sync(h, sa)
    sync(h, sb)
    doc = h.client.get("/api/v1/documents").json()[0]
    assert set(doc["knowledge_base_ids"]) == set(kbs[:2])
    h.client.patch(f"/api/v1/documents/{doc['document_id']}", json={"knowledge_base_ids": [kbs[0]]})
    assert (
        h.client.patch(
            f"/api/v1/sources/{sa}",
            json={
                "knowledge_base_ids": [kbs[2]],
                "include_patterns": ["*.txt"],
                "exclude_patterns": ["*.tmp"],
                "sync_interval_minutes": 17,
                "auto_sync": True,
            },
        ).status_code
        == 200
    )
    sync(h, sa)
    updated = h.client.get(f"/api/v1/documents/{doc['document_id']}").json()
    assert set(updated["knowledge_base_ids"]) == set(kbs)
    summary = h.client.get(f"/api/v1/sources/{sa}").json()
    assert summary["sync_interval_minutes"] == 17 and summary["knowledge_base_ids"] == [kbs[2]]


def test_background_private_jobs_allow_reads_cancel_retry_and_keep_concurrent_metadata(harness):
    h = harness
    queue = AsyncIndexQueue()
    h.services.queue = queue
    h.client.portal.call(
        queue.start,
        h.services.registry,
        h.services.ollama,
        h.services.qdrant,
        h.services.settings,
        1,
    )
    started, gate = asyncio.Event(), asyncio.Event()
    original = h.services.ollama.embed

    async def blocked(*args):
        started.set()
        await gate.wait()
        return await original(*args)

    h.services.ollama.embed = blocked
    try:
        chat = h.client.post("/api/v1/conversations", json={"model": "chat:test"}).json()[
            "conversation_id"
        ]
        document = h.client.post(
            f"/api/v1/conversations/{chat}/documents",
            files={"file": ("private.txt", b"Friday release", "text/plain")},
        ).json()
        assert document["status"] == "queued"
        h.client.portal.call(started.wait)
        key = document["document_id"]
        assert h.client.patch(
            f"/api/v1/documents/{key}", json={"tags": ["Keep concurrent edit"]}
        ).is_success
        assert (
            h.client.post(
                f"/api/v1/conversations/{chat}/messages",
                json={"message": "When?", "request_id": str(uuid4())},
            ).json()["code"]
            == "attachments_pending"
        )
        other = h.client.post("/api/v1/conversations", json={"model": "chat:test"}).json()[
            "conversation_id"
        ]
        assert (
            h.client.post(
                f"/api/v1/conversations/{other}/messages",
                json={"message": "Hello", "request_id": str(uuid4())},
            ).status_code
            == 200
        )
        assert h.client.get("/api/v1/models").status_code == 200
        assert h.client.delete(f"/api/v1/documents/{key}/jobs").status_code == 204
        assert h.client.get(f"/api/v1/documents/{key}").json()["status"] == "cancelled"
        h.services.ollama.embed = original
        assert h.client.post(f"/api/v1/documents/{key}/retry").status_code == 202
        h.client.portal.call(queue._queue.join)
        indexed = h.client.get(f"/api/v1/documents/{key}").json()
        assert indexed["status"] == "indexed" and indexed["progress"] == 100
        assert indexed["tags"] == ["Keep concurrent edit"]
    finally:
        h.services.ollama.embed = original
        h.client.portal.call(queue.stop)


def test_interrupted_background_work_is_durable_and_resumes_after_registry_reload(harness):
    from rag.storage.documents import DocumentRegistry

    h = harness
    queue = AsyncIndexQueue()
    h.services.queue = queue
    h.client.portal.call(
        queue.start,
        h.services.registry,
        h.services.ollama,
        h.services.qdrant,
        h.services.settings,
        1,
    )
    started, gate = asyncio.Event(), asyncio.Event()
    original = h.services.ollama.embed

    async def blocked(*args):
        started.set()
        await gate.wait()
        return await original(*args)

    h.services.ollama.embed = blocked
    try:
        doc = upload(h)
        h.client.portal.call(started.wait)
        h.client.portal.call(queue.stop)
        h.services.registry = DocumentRegistry(h.services.registry.path)
        assert h.services.registry.get(UUID(doc["document_id"])).status == "queued"
        h.services.ollama.embed = original
        queue = AsyncIndexQueue()
        h.services.queue = queue
        h.client.portal.call(
            queue.start,
            h.services.registry,
            h.services.ollama,
            h.services.qdrant,
            h.services.settings,
            1,
        )
        h.client.portal.call(queue.enqueue_id, UUID(doc["document_id"]))
        h.client.portal.call(queue._queue.join)
        assert h.client.get(f"/api/v1/documents/{doc['document_id']}").json()["status"] == "indexed"
    finally:
        h.services.ollama.embed = original
        h.client.portal.call(queue.stop)
