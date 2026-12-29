"""Tests for document sources, sync engine and API endpoints."""

from pathlib import Path

from tests.conftest import Harness


def _create_source(harness: Harness, path: str, name: str = "Test Source") -> dict:
    response = harness.client.post(
        "/api/v1/sources",
        json={"name": name, "path": path},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_source_with_valid_path(harness: Harness, tmp_path: Path) -> None:
    source = _create_source(harness, str(tmp_path))
    assert source["name"] == "Test Source"
    assert source["enabled"] is True
    assert source["auto_sync"] is False


def test_create_source_with_nonexistent_path_returns_422(harness: Harness) -> None:
    response = harness.client.post(
        "/api/v1/sources",
        json={"name": "Bad", "path": "/nonexistent/path/that/does/not/exist"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "path_not_found"


def test_list_sources_returns_all_sources(harness: Harness, tmp_path: Path) -> None:
    _create_source(harness, str(tmp_path), "Source A")
    _create_source(harness, str(tmp_path), "Source B")
    sources = harness.client.get("/api/v1/sources").json()
    assert len(sources) == 2


def test_update_source_changes_fields(harness: Harness, tmp_path: Path) -> None:
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    updated = harness.client.patch(
        f"/api/v1/sources/{source_id}",
        json={"name": "Renamed", "auto_sync": True, "sync_interval_minutes": 30},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Renamed"
    assert updated.json()["auto_sync"] is True
    assert updated.json()["sync_interval_minutes"] == 30


def test_delete_source_removes_it(harness: Harness, tmp_path: Path) -> None:
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.delete(f"/api/v1/sources/{source_id}")
    sources = harness.client.get("/api/v1/sources").json()
    assert all(s["source_id"] != source_id for s in sources)


def test_sync_adds_new_documents(harness: Harness, tmp_path: Path) -> None:
    (tmp_path / "release.txt").write_text("The release is on Friday.", encoding="utf-8")
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    result = harness.client.post(f"/api/v1/sources/{source_id}/sync")
    assert result.status_code == 202
    event = result.json()
    assert event["added"] == 1
    assert event["skipped"] == 0
    assert event["status"] in {"ok", "partial"}
    # Document should appear in library
    docs = harness.client.get("/api/v1/documents").json()
    assert any(d["filename"] == "release.txt" for d in docs)


def test_sync_skips_unchanged_files(harness: Harness, tmp_path: Path) -> None:
    (tmp_path / "release.txt").write_text("The release is on Friday.", encoding="utf-8")
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.post(f"/api/v1/sources/{source_id}/sync")
    # Second sync should skip the unchanged file
    result2 = harness.client.post(f"/api/v1/sources/{source_id}/sync")
    event2 = result2.json()
    assert event2["skipped"] == 1
    assert event2["added"] == 0


def test_sync_reindexes_changed_files(harness: Harness, tmp_path: Path) -> None:
    file = tmp_path / "release.txt"
    file.write_text("The release is on Friday.", encoding="utf-8")
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.post(f"/api/v1/sources/{source_id}/sync")
    # Modify the file
    file.write_text("The release is on Monday. Alice is the manager.", encoding="utf-8")
    result2 = harness.client.post(f"/api/v1/sources/{source_id}/sync")
    event2 = result2.json()
    assert event2["changed"] == 1


def test_sync_removes_deleted_files(harness: Harness, tmp_path: Path) -> None:
    file = tmp_path / "release.txt"
    file.write_text("The release is on Friday.", encoding="utf-8")
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.post(f"/api/v1/sources/{source_id}/sync")
    # Remove the file
    file.unlink()
    result2 = harness.client.post(f"/api/v1/sources/{source_id}/sync")
    event2 = result2.json()
    assert event2["deleted"] == 1
    # Document should be gone from library
    docs = harness.client.get("/api/v1/documents").json()
    assert all(d["filename"] != "release.txt" for d in docs)


def test_sync_exclude_pattern_filters_files(harness: Harness, tmp_path: Path) -> None:
    (tmp_path / "include.txt").write_text("Include this.", encoding="utf-8")
    (tmp_path / "exclude.txt").write_text("Exclude this.", encoding="utf-8")
    response = harness.client.post(
        "/api/v1/sources",
        json={"name": "Filtered", "path": str(tmp_path), "exclude_patterns": ["exclude.*"]},
    )
    source_id = response.json()["source_id"]
    result = harness.client.post(f"/api/v1/sources/{source_id}/sync")
    assert result.json()["added"] == 1
    docs = harness.client.get("/api/v1/documents").json()
    assert any(d["filename"] == "include.txt" for d in docs)
    assert all(d["filename"] != "exclude.txt" for d in docs)


def test_sync_history_is_recorded(harness: Harness, tmp_path: Path) -> None:
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.post(f"/api/v1/sources/{source_id}/sync")
    history = harness.client.get(f"/api/v1/sources/{source_id}/history").json()
    assert len(history) == 1
    assert history[0]["status"] in {"ok", "partial"}


def test_delete_source_with_remove_documents(harness: Harness, tmp_path: Path) -> None:
    (tmp_path / "release.txt").write_text("The release is on Friday.", encoding="utf-8")
    source = _create_source(harness, str(tmp_path))
    source_id = source["source_id"]
    harness.client.post(f"/api/v1/sources/{source_id}/sync")
    harness.client.delete(f"/api/v1/sources/{source_id}?remove_documents=true")
    docs = harness.client.get("/api/v1/documents").json()
    assert all(d["filename"] != "release.txt" for d in docs)


def test_source_assigns_to_knowledge_base(harness: Harness, tmp_path: Path) -> None:
    kb = harness.client.post("/api/v1/knowledge-bases", json={"name": "Test KB"}).json()
    kb_id = kb["knowledge_base_id"]
    (tmp_path / "release.txt").write_text("The release is on Friday.", encoding="utf-8")
    source = harness.client.post(
        "/api/v1/sources",
        json={"name": "KB Source", "path": str(tmp_path), "knowledge_base_ids": [kb_id]},
    ).json()
    harness.client.post(f"/api/v1/sources/{source['source_id']}/sync")
    docs = harness.client.get("/api/v1/documents").json()
    release_doc = next((d for d in docs if d["filename"] == "release.txt"), None)
    assert release_doc is not None
    assert kb_id in release_doc["knowledge_base_ids"]
