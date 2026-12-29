"""Offline, validated backups and restores into fresh storage and collections."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from pydantic import TypeAdapter

from rag.config import Settings
from rag.errors import AppError
from rag.instance import InstanceLock
from rag.models import (
    Assistant,
    Conversation,
    DocumentMeta,
    DocumentSource,
    KnowledgeBase,
    PromptTemplate,
)

MAX_BYTES = 10 * 1024**3


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def validate_data(root: Path) -> int:
    if not (root / "registry.json").is_file():
        raise AppError("The document registry is missing.", 422, "backup_invalid")
    documents = TypeAdapter(dict[UUID, DocumentMeta]).validate_json(
        (root / "registry.json").read_bytes()
    )
    for key, meta in documents.items():
        original = root / str(key)
        if key != meta.document_id or not original.is_file() or digest(original) != meta.sha256:
            raise AppError(
                "An original document is missing or does not match its registry hash.",
                422,
                "backup_invalid",
            )
    records = list(documents.values())
    for name, model in (("knowledge_bases.json", KnowledgeBase), ("sources.json", DocumentSource)):
        if (root / name).is_file():
            entries = TypeAdapter(dict[UUID, model]).validate_json((root / name).read_bytes())
            for key, entry in entries.items():
                entry_id = (
                    entry.knowledge_base_id if isinstance(entry, KnowledgeBase) else entry.source_id
                )
                if key != entry_id:
                    raise AppError("A saved record has an inconsistent ID.", 422, "backup_invalid")
            records.extend(entries.values())
    for directory, model in (
        ("chats", Conversation),
        ("assistants", Assistant),
        ("prompts", PromptTemplate),
    ):
        for path in (root / directory).glob("*.json"):
            record = model.model_validate_json(path.read_bytes())
            key = record.conversation_id if isinstance(record, Conversation) else record.profile_id
            if path.stem != str(key):
                raise AppError("A saved record has an inconsistent ID.", 422, "backup_invalid")
            records.append(record)
    database = root / "accounts.sqlite3"
    owners = set()
    if database.exists():
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            if (
                db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or db.execute("PRAGMA user_version").fetchone()[0] != 1
                or db.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise AppError("The account database is invalid.", 422, "backup_invalid")
            owners = {UUID(row[0]) for row in db.execute("SELECT user_id FROM users")}
    if any(record.owner_id is not None and record.owner_id not in owners for record in records):
        raise AppError(
            "The matching account database is missing from this backup.", 422, "backup_invalid"
        )
    return len(documents)


class SnapshotClient:
    def __init__(self, settings: Settings):
        key = settings.qdrant_api_key.get_secret_value()
        self.client = httpx.Client(
            base_url=str(settings.qdrant_url).rstrip("/"),
            timeout=600,
            trust_env=False,
            headers={"api-key": key} if key else {},
        )

    def close(self):
        self.client.close()

    def request(self, method: str, path: str, **kwargs):
        response = self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json().get("result")

    def exists(self, collection: str) -> bool:
        response = self.client.get(f"/collections/{collection}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True

    def capture(self, collection: str, destination: Path) -> dict:
        info = self.request("GET", f"/collections/{collection}")
        snapshot = self.request("POST", f"/collections/{collection}/snapshots?wait=true")
        name = snapshot["name"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise AppError(
                "The snapshot service returned an invalid name.", 502, "snapshot_invalid"
            )
        try:
            with self.client.stream(
                "GET", f"/collections/{collection}/snapshots/{name}"
            ) as response:
                response.raise_for_status()
                with destination.open("wb") as output:
                    for block in response.iter_bytes():
                        output.write(block)
            count = self.request(
                "POST", f"/collections/{collection}/points/count", json={"exact": True}
            )["count"]
            return {"vectors": info["config"]["params"]["vectors"], "point_count": count}
        finally:
            self.request("DELETE", f"/collections/{collection}/snapshots/{name}?wait=true")

    def restore(self, collection: str, snapshot: Path, info: dict) -> None:
        # Qdrant's create operation reserves a new name and rejects existing ones.
        # Upload/recovery itself would otherwise overwrite an existing collection.
        self.request("PUT", f"/collections/{collection}", json={"vectors": info["vectors"]})
        try:
            with snapshot.open("rb") as file:
                self.request(
                    "POST",
                    f"/collections/{collection}/snapshots/upload?priority=snapshot&wait=true",
                    files={"snapshot": ("index.snapshot", file, "application/octet-stream")},
                )
            count = self.request(
                "POST", f"/collections/{collection}/points/count", json={"exact": True}
            )["count"]
            if count != info["point_count"]:
                raise AppError(
                    "Restored vector count differs from the backup.", 409, "restore_mismatch"
                )
        except Exception:
            self.request("DELETE", f"/collections/{collection}")
            raise


def create_backup(settings: Settings, output: Path, *, without_index: bool = False) -> dict:
    root, output = settings.document_storage_path.resolve(), output.resolve()
    if output.is_relative_to(root) or output.exists():
        raise AppError(
            "Choose a new backup file outside the data directory.", 409, "backup_target_exists"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    snapshots = SnapshotClient(settings)
    try:
        with (
            InstanceLock(root),
            tempfile.TemporaryDirectory(prefix="localrag-backup-") as temporary,
        ):
            temporary = Path(temporary)
            count = validate_data(root)
            manifest = {
                "format": 1,
                "created_at": datetime.now(UTC).isoformat(),
                "configuration": {
                    "qdrant_collection": settings.qdrant_collection,
                    "ollama_embedding_model": settings.ollama_embedding_model,
                    "chunking_strategy": settings.chunking_strategy,
                    "rag_chunk_size": settings.rag_chunk_size,
                    "rag_chunk_overlap": settings.rag_chunk_overlap,
                    "auth_enabled": settings.auth_enabled,
                    **{
                        key: value
                        for key, value in settings.model_dump(mode="json").items()
                        if key.startswith(("rag_", "hybrid_"))
                        or key
                        in {
                            "query_rewrite",
                            "ollama_chat_model",
                            "parser_provider",
                            "ocr_enabled",
                            "ocr_languages",
                            "ocr_timeout_seconds",
                            "ocr_max_pages",
                            "ocr_max_pixels",
                            "max_upload_bytes",
                            "max_indexing_workers",
                            "auth_session_hours",
                            "knowledge_service_enabled",
                            "knowledge_service_kb_ids",
                            "knowledge_service_allowed_hosts",
                        }
                    },
                },
                "index": None,
                "files": {},
            }
            if not without_index and snapshots.exists(settings.qdrant_collection):
                manifest["index"] = snapshots.capture(
                    settings.qdrant_collection, temporary / "index.snapshot"
                )
            elif not without_index:
                entries = json.loads((root / "registry.json").read_bytes())
                if any(meta["status"] == "indexed" for meta in entries.values()):
                    raise AppError(
                        "The live index is missing. Use rebuild mode explicitly.",
                        409,
                        "index_missing",
                    )
            database = root / "accounts.sqlite3"
            if database.exists():
                with (
                    closing(sqlite3.connect(database)) as source,
                    closing(sqlite3.connect(temporary / "accounts.sqlite3")) as target,
                ):
                    source.backup(target)
            archive = temporary / "backup.zip"
            with ZipFile(archive, "w", compression=ZIP_DEFLATED, allowZip64=True) as zipfile:
                for file in sorted(root.rglob("*")):
                    if file.is_symlink():
                        raise AppError(
                            "Backups do not follow storage symlinks.", 422, "backup_symlink"
                        )
                    if not file.is_file() or file.name in {
                        ".instance.lock",
                        "accounts.sqlite3-wal",
                        "accounts.sqlite3-shm",
                    }:
                        continue
                    relative = file.relative_to(root).as_posix()
                    original = (
                        temporary / "accounts.sqlite3" if relative == "accounts.sqlite3" else file
                    )
                    name = "data/" + relative
                    manifest["files"][name] = {
                        "size": original.stat().st_size,
                        "sha256": digest(original),
                    }
                    zipfile.write(original, name)
                if manifest["index"] is not None:
                    file = temporary / "index.snapshot"
                    manifest["files"]["index.snapshot"] = {
                        "size": file.stat().st_size,
                        "sha256": digest(file),
                    }
                    zipfile.write(file, "index.snapshot")
                zipfile.writestr("manifest.json", json.dumps(manifest, indent=2))
            created_output = False
            try:
                with output.open("xb") as destination, archive.open("rb") as source:
                    created_output = True
                    shutil.copyfileobj(source, destination)
                    destination.flush()
                    os.fsync(destination.fileno())
                output.chmod(0o600)
            except Exception:
                # Only this invocation's exclusively-created output may be removed.
                if created_output:
                    output.unlink()
                raise
            return {
                "backup": str(output),
                "documents": count,
                "index": "snapshot" if manifest["index"] else "rebuild",
            }
    finally:
        snapshots.close()


def unpack_checked(archive: Path, staging: Path, max_bytes: int) -> dict:
    with ZipFile(archive) as zipfile:
        entries = zipfile.infolist()
        if (
            len(entries) > 100000
            or len({entry.filename for entry in entries}) != len(entries)
            or sum(entry.file_size for entry in entries) > max_bytes
        ):
            raise AppError(
                "Backup exceeds the limit or contains duplicate entries.", 422, "backup_invalid"
            )
        if zipfile.getinfo("manifest.json").file_size > 16 * 1024**2:
            raise AppError("Backup manifest is too large.", 422, "backup_invalid")
        manifest = json.loads(zipfile.read("manifest.json"))
        if manifest.get("format") != 1 or set(manifest["files"]) | {"manifest.json"} != {
            entry.filename for entry in entries
        }:
            raise AppError("Unsupported or inconsistent backup manifest.", 422, "backup_invalid")
        for entry in entries:
            name, path = entry.filename, PurePosixPath(entry.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or ":" in name
                or path.name == ".instance.lock"
                or stat.S_ISLNK(entry.external_attr >> 16)
                or entry.is_dir()
                or (
                    name not in {"manifest.json", "index.snapshot"} and not name.startswith("data/")
                )
            ):
                raise AppError("Unsafe backup path.", 422, "backup_invalid")
            if name == "manifest.json":
                continue
            destination = staging / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.open(entry) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            expected = manifest["files"][name]
            if expected["size"] != destination.stat().st_size or expected["sha256"] != digest(
                destination
            ):
                raise AppError("Backup checksum verification failed.", 422, "backup_invalid")
        validate_data(staging / "data")
        if bool(manifest.get("index")) != (staging / "index.snapshot").is_file():
            raise AppError("Backup snapshot is inconsistent.", 422, "backup_invalid")
        return manifest


def restore_backup(
    settings: Settings,
    archive: Path,
    target: Path,
    collection: str,
    *,
    rebuild: bool = False,
    max_bytes: int = MAX_BYTES,
) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", collection):
        raise AppError("Invalid target collection name.", 422, "invalid_collection")
    target = target.resolve()
    if target.exists() and any(target.iterdir()):
        raise AppError(
            "Restore requires a new or empty data directory.", 409, "restore_target_exists"
        )
    snapshots = SnapshotClient(settings)
    created_collection = False
    written = []
    try:
        with tempfile.TemporaryDirectory(prefix="localrag-restore-") as temporary:
            staging = Path(temporary)
            manifest = unpack_checked(archive, staging, max_bytes)
            if snapshots.exists(collection):
                raise AppError(
                    "Choose a new Qdrant collection; existing collections are never overwritten.",
                    409,
                    "restore_collection_exists",
                )
            with InstanceLock(target):
                if any(file.name != ".instance.lock" for file in target.iterdir()):
                    raise AppError(
                        "Restore target is no longer empty.", 409, "restore_target_exists"
                    )
                data = staging / "data"
                if rebuild or not manifest["index"]:
                    registry = json.loads((data / "registry.json").read_bytes())
                    for meta in registry.values():
                        meta.update(status="queued", chunk_count=0, error=None)
                    (data / "registry.json").write_text(json.dumps(registry), encoding="utf-8")
                source_file = data / "sources.json"
                if source_file.exists():
                    sources = json.loads(source_file.read_bytes())
                    for source in sources.values():
                        source.update(enabled=False, auto_sync=False)
                    source_file.write_text(json.dumps(sources), encoding="utf-8")
                if (data / "accounts.sqlite3").exists():
                    with closing(sqlite3.connect(data / "accounts.sqlite3")) as db:
                        db.execute("DELETE FROM tokens")
                        db.execute("DELETE FROM login_attempts")
                        db.commit()
                try:
                    if manifest["index"] and not rebuild:
                        snapshots.restore(collection, staging / "index.snapshot", manifest["index"])
                        created_collection = True
                    for file in sorted(data.rglob("*")):
                        if not file.is_file():
                            continue
                        destination = target / file.relative_to(data)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        if not destination.resolve().is_relative_to(target):
                            raise AppError("Restore path left the target.", 422, "backup_invalid")
                        with destination.open("xb") as output, file.open("rb") as source:
                            written.append(destination)
                            shutil.copyfileobj(source, output)
                    report = {
                        "collection": collection,
                        "configuration": manifest["configuration"],
                        "index": "snapshot" if created_collection else "rebuild",
                        "sources_paused": True,
                        "sessions_revoked": True,
                    }
                    (target / "restore-info.json").write_text(
                        json.dumps(report, indent=2), encoding="utf-8"
                    )
                    return {"target": str(target), **report}
                except Exception:
                    for file in reversed(written):
                        file.unlink(missing_ok=True)
                    if created_collection:
                        snapshots.request("DELETE", f"/collections/{collection}")
                    raise
    finally:
        snapshots.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("output", type=Path)
    create.add_argument("--without-index", action="store_true")
    restore = commands.add_parser("restore")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--target", required=True, type=Path)
    restore.add_argument("--collection", required=True)
    restore.add_argument("--rebuild", action="store_true")
    restore.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    args = parser.parse_args()
    try:
        settings = Settings()
        result = (
            create_backup(settings, args.output, without_index=args.without_index)
            if args.command == "create"
            else restore_backup(
                settings,
                args.archive,
                args.target,
                args.collection,
                rebuild=args.rebuild,
                max_bytes=args.max_bytes,
            )
        )
        print(json.dumps(result, indent=2))
    except Exception as exc:
        print(
            exc.message
            if isinstance(exc, AppError)
            else "Backup operation failed: " + type(exc).__name__,
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
