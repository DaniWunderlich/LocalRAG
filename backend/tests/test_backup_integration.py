"""Full snapshot recovery and original-file rebuild against disposable Qdrant."""

import os
from uuid import uuid4

import httpx
import pytest

from rag.backup import create_backup, restore_backup
from rag.config import Settings
from rag.ingestion.indexer import index_document
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.storage.documents import DocumentRegistry
from tests.conftest import OllamaStub
from tests.test_backup import backup_fixture

pytestmark = pytest.mark.integration


async def test_real_snapshot_and_original_rebuild_roundtrip(tmp_path):
    url = os.environ.get("LOCALRAG_TEST_QDRANT_URL")
    if not url:
        pytest.skip("Supply only an isolated disposable Qdrant URL.")
    settings, meta, _, user, token = backup_fixture(tmp_path)
    name = "slice8_test_" + uuid4().hex
    settings = Settings.model_validate(
        settings.model_dump()
        | {"qdrant_url": url, "qdrant_collection": name, "ollama_embedding_model": "embed:test"}
    )
    registry = DocumentRegistry(settings.document_storage_path)
    ollama = OllamaClient("http://ollama.test", transport=httpx.MockTransport(OllamaStub().respond))
    provider = QdrantProvider(url, name)
    names = [name, name + "_restored", name + "_rebuilt"]
    with httpx.Client(base_url=url, trust_env=False, timeout=60) as client:
        try:
            registry.save(registry.get(meta.document_id).model_copy(update={"status": "queued"}))
            await index_document(
                registry.get(meta.document_id), registry, ollama, provider, settings
            )
            before = client.post(
                f"/collections/{name}/points/scroll",
                json={"with_vector": True, "with_payload": True},
            ).json()["result"]["points"]
            assert before
            archive = tmp_path / "snapshot.zip"
            assert create_backup(settings, archive)["index"] == "snapshot"
            target = tmp_path / "snapshot-restored"
            report = restore_backup(settings, archive, target, names[1])
            assert report["index"] == "snapshot"
            after = client.post(
                f"/collections/{names[1]}/points/scroll",
                json={"with_vector": True, "with_payload": True},
            ).json()["result"]["points"]
            assert before == after
            assert DocumentRegistry(target).get(meta.document_id).owner_id == user.user_id
            assert client.get(f"/collections/{name}/snapshots").json()["result"] == []
            rebuilt_path = tmp_path / "rebuilt"
            assert (
                restore_backup(settings, archive, rebuilt_path, names[2], rebuild=True)["index"]
                == "rebuild"
            )
            rebuilt_registry = DocumentRegistry(rebuilt_path)
            assert rebuilt_registry.get(meta.document_id).status == "queued"
            rebuilt_provider = QdrantProvider(url, names[2])
            try:
                rebuilt_settings = Settings.model_validate(
                    settings.model_dump()
                    | {"document_storage_path": rebuilt_path, "qdrant_collection": names[2]}
                )
                await index_document(
                    rebuilt_registry.get(meta.document_id),
                    rebuilt_registry,
                    ollama,
                    rebuilt_provider,
                    rebuilt_settings,
                )
            finally:
                await rebuilt_provider.close()
            rebuilt = client.post(
                f"/collections/{names[2]}/points/scroll",
                json={"with_vector": True, "with_payload": True},
            ).json()["result"]["points"]
            assert rebuilt == before
            assert client.get(f"/collections/{name}").is_success
        finally:
            await ollama.close()
            await provider.close()
            for collection in names:
                client.delete(f"/collections/{collection}")
