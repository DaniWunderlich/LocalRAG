"""Offline round trips, archive validation and exclusive maintenance access."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import pytest
from pydantic import SecretStr

from rag.accounts import AccountStore
from rag.auth_models import Preferences, UserCreate
from rag.backup import create_backup, restore_backup
from rag.config import Settings
from rag.errors import AppError
from rag.instance import InstanceLock
from rag.models import Assistant, Conversation, DocumentSource, KnowledgeBase, PromptTemplate
from rag.ownership import migrate_ownership
from rag.storage.conversations import ConversationStore
from rag.storage.documents import DocumentRegistry
from rag.storage.knowledge_bases import KnowledgeBaseStore
from rag.storage.profiles import ProfileStore
from rag.storage.sources import DocumentSourceStore
from tests.test_storage import record


def backup_fixture(tmp_path: Path):
    root = tmp_path / "original"
    registry = DocumentRegistry(root)
    content = b"Synthetic Friday release"
    meta = record().model_copy(
        update={"sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}
    )
    registry.save(meta)
    registry.file_path(meta.document_id).write_bytes(content)
    now = datetime.now(UTC)
    kb = KnowledgeBase(
        knowledge_base_id=uuid4(), name="Synthetic KB", created_at=now, updated_at=now
    )
    KnowledgeBaseStore(root).save(kb)
    registry.save(meta.model_copy(update={"knowledge_base_ids": [kb.knowledge_base_id]}))
    source = DocumentSource(
        source_id=uuid4(),
        name="Synthetic source",
        path=str(tmp_path / "source"),
        auto_sync=True,
        created_at=now,
        updated_at=now,
    )
    DocumentSourceStore(root).save(source)
    chat = Conversation(
        conversation_id=uuid4(), title="Synthetic saved chat", created_at=now, updated_at=now
    )
    ConversationStore(root).save(chat)
    ProfileStore(root / "assistants", Assistant).save(
        Assistant(profile_id=uuid4(), name="Synthetic assistant", created_at=now, updated_at=now)
    )
    ProfileStore(root / "prompts", PromptTemplate).save(
        PromptTemplate(
            profile_id=uuid4(),
            name="Synthetic prompt",
            content="A synthetic prompt",
            created_at=now,
            updated_at=now,
        )
    )
    accounts = AccountStore(root / "accounts.sqlite3")
    user = accounts.create(
        UserCreate(username="admin", password=SecretStr("synthetic-backup-password"), is_admin=True)
    )
    accounts.meta("legacy_owner", str(user.user_id))
    migrate_ownership(root, accounts)
    accounts.preferences(user.user_id, Preferences(language="de", top_k=9))
    token = accounts.issue(user.user_id, "Before restore", "api", 3600)
    settings = Settings(_env_file=None, document_storage_path=root)
    return settings, meta, accounts, user, token


def test_offline_roundtrip_preserves_originals_owners_and_preferences_revokes_tokens(tmp_path):
    settings, meta, accounts, user, token = backup_fixture(tmp_path)
    archive = tmp_path / "backup.zip"
    before = (settings.document_storage_path / "registry.json").read_bytes()
    result = create_backup(settings, archive, without_index=True)
    assert result["documents"] == 1 and result["index"] == "rebuild"
    assert (settings.document_storage_path / "registry.json").read_bytes() == before
    target = tmp_path / "restored"
    with patch("rag.backup.SnapshotClient.exists", return_value=False):
        result = restore_backup(settings, archive, target, "fresh_index")
    restored = DocumentRegistry(target)
    assert restored.file_path(meta.document_id).read_bytes() == b"Synthetic Friday release"
    assert restored.get(meta.document_id).owner_id == user.user_id
    assert restored.get(meta.document_id).status == "queued"
    restored_accounts = AccountStore(target / "accounts.sqlite3")
    assert restored_accounts.preferences(user.user_id).top_k == 9
    assert restored_accounts.resolve(token.access_token) is None
    assert accounts.resolve(token.access_token) is not None
    assert result["sessions_revoked"] and result["sources_paused"]
    for folder in ("chats", "assistants", "prompts"):
        for file in (settings.document_storage_path / folder).glob("*.json"):
            assert (target / folder / file.name).read_bytes() == file.read_bytes()
    sources = DocumentSourceStore(target).list()
    assert len(sources) == 1 and not sources[0].enabled and not sources[0].auto_sync
    assert sources[0].owner_id == user.user_id
    assert KnowledgeBaseStore(target).list()[0].owner_id == user.user_id


def test_live_instance_existing_archive_directory_and_collection_are_preserved(tmp_path):
    settings, *_ = backup_fixture(tmp_path)
    archive = tmp_path / "backup.zip"
    with InstanceLock(settings.document_storage_path), pytest.raises(AppError, match="in use"):
        create_backup(settings, archive, without_index=True)
    assert not archive.exists()
    create_backup(settings, archive, without_index=True)
    before = archive.read_bytes()
    with pytest.raises(AppError):
        create_backup(settings, archive, without_index=True)
    assert archive.read_bytes() == before
    with (
        patch("rag.backup.SnapshotClient.exists", return_value=True),
        pytest.raises(AppError, match="existing collections"),
    ):
        restore_backup(settings, archive, tmp_path / "new", "existing_index")
    assert not (tmp_path / "new").exists()
    with pytest.raises(AppError, match="new or empty"):
        restore_backup(settings, archive, settings.document_storage_path, "unused")


@pytest.mark.parametrize("kind", ["checksum", "traversal", "duplicate", "limit", "symlink"])
def test_invalid_archives_are_rejected_before_target_or_index_changes(tmp_path, kind):
    settings, *_ = backup_fixture(tmp_path)
    archive = tmp_path / "backup.zip"
    create_backup(settings, archive, without_index=True)
    with ZipFile(archive) as source:
        entries = {item.filename: source.read(item) for item in source.infolist()}
    manifest = json.loads(entries["manifest.json"])
    if kind == "checksum":
        entries["data/registry.json"] += b" "
    elif kind in {"traversal", "symlink"}:
        name = "data/../../escaped" if kind == "traversal" else "data/link"
        entries[name] = b"outside"
        manifest["files"][name] = {"size": 7, "sha256": hashlib.sha256(b"outside").hexdigest()}
    entries["manifest.json"] = json.dumps(manifest).encode()
    bad = tmp_path / "bad.zip"
    with ZipFile(bad, "w") as output:
        for name, value in entries.items():
            if kind == "symlink" and name == "data/link":
                from zipfile import ZipInfo

                info = ZipInfo(name)
                info.external_attr = 0o120777 << 16
                output.writestr(info, value)
            else:
                output.writestr(name, value)
        if kind == "duplicate":
            with pytest.warns(UserWarning):
                output.writestr("manifest.json", entries["manifest.json"])
    with patch("rag.backup.SnapshotClient.exists") as exists, pytest.raises(AppError):
        restore_backup(
            settings, bad, tmp_path / "new", "new_index", max_bytes=1 if kind == "limit" else 10**8
        )
    exists.assert_not_called()
    assert not (tmp_path / "new").exists() and not (tmp_path / "escaped").exists()


def test_missing_original_or_account_database_fails_validation(tmp_path):
    settings, meta, *_ = backup_fixture(tmp_path)
    file = settings.document_storage_path / str(meta.document_id)
    file.write_bytes(b"corrupt")
    with pytest.raises(AppError, match="original document"):
        create_backup(settings, tmp_path / "backup.zip", without_index=True)


def test_ownership_migration_is_backed_up_idempotent_and_keeps_unknown_fields(tmp_path):
    registry = DocumentRegistry(tmp_path)
    meta = record()
    raw = {str(meta.document_id): meta.model_dump(mode="json") | {"future_field": "keep me"}}
    registry.registry_path.write_text(json.dumps(raw), encoding="utf-8")
    before = registry.registry_path.read_bytes()
    accounts = AccountStore(tmp_path / "accounts.sqlite3")
    admin = accounts.create(
        UserCreate(
            username="admin", password=SecretStr("synthetic-migration-password"), is_admin=True
        )
    )
    accounts.meta("legacy_owner", str(admin.user_id))
    migrate_ownership(tmp_path, accounts)
    assert (
        json.loads(registry.registry_path.read_bytes())[str(meta.document_id)]["future_field"]
        == "keep me"
    )
    assert next((tmp_path / ".migrations").glob("*/registry.json")).read_bytes() == before
    migrated = registry.registry_path.read_bytes()
    migrate_ownership(tmp_path, accounts)
    assert registry.registry_path.read_bytes() == migrated
