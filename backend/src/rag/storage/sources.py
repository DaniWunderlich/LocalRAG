"""Atomic JSON storage for document sources and per-source sync records."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from pydantic import TypeAdapter

from rag.models import DocumentSource, SyncEvent, SyncRecord

_SOURCES_FILE = "sources.json"
_SYNC_RECORDS_FILE = "sync_records.json"
_SYNC_HISTORY_FILE = "sync_history.json"
_MAX_HISTORY = 50


def _atomic_write(path: Path, content: bytes) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class DocumentSourceStore:
    """Keep durable source metadata."""

    def __init__(self, storage_path: Path) -> None:
        self.path = storage_path
        self.path.mkdir(parents=True, exist_ok=True)
        self._path = self.path / _SOURCES_FILE
        if not self._path.exists():
            _atomic_write(self._path, b"{}")
        self._sources = TypeAdapter(dict[UUID, DocumentSource]).validate_json(
            self._path.read_bytes()
        )

    def get(self, source_id: UUID) -> DocumentSource | None:
        return self._sources.get(source_id)

    def list(self) -> list[DocumentSource]:
        return sorted(self._sources.values(), key=lambda s: s.created_at)

    def save(self, source: DocumentSource) -> None:
        self._commit(self._sources | {source.source_id: source})

    def delete(self, source_id: UUID) -> None:
        sources = self._sources.copy()
        sources.pop(source_id, None)
        self._commit(sources)

    def _commit(self, sources: dict[UUID, DocumentSource]) -> None:
        content = {str(k): v.model_dump(mode="json") for k, v in sources.items()}
        _atomic_write(self._path, json.dumps(content, indent=2).encode("utf-8"))
        self._sources = sources


class SyncRecordStore:
    """Track which files have been synced from which source."""

    def __init__(self, storage_path: Path) -> None:
        self.path = storage_path
        self._path = storage_path / _SYNC_RECORDS_FILE
        if not self._path.exists():
            _atomic_write(self._path, b"{}")
        raw = json.loads(self._path.read_bytes() or b"{}")
        self._records: dict[str, SyncRecord] = {
            k: SyncRecord.model_validate(v) for k, v in raw.items()
        }

    @staticmethod
    def _key(source_id: UUID, relative_path: str) -> str:
        return f"{source_id}::{relative_path}"

    def get(self, source_id: UUID, relative_path: str) -> SyncRecord | None:
        return self._records.get(self._key(source_id, relative_path))

    def list_for_source(self, source_id: UUID) -> list[SyncRecord]:
        prefix = str(source_id) + "::"
        return [r for k, r in self._records.items() if k.startswith(prefix)]

    def save(self, record: SyncRecord) -> None:
        key = self._key(record.source_id, record.relative_path)
        updated = dict(self._records)
        updated[key] = record
        self._commit(updated)

    def list_for_document(self, document_id: UUID) -> list[SyncRecord]:
        return [record for record in self._records.values() if record.document_id == document_id]

    def delete(self, source_id: UUID, relative_path: str) -> None:
        key = self._key(source_id, relative_path)
        updated = {k: v for k, v in self._records.items() if k != key}
        self._commit(updated)

    def delete_all_for_source(self, source_id: UUID) -> None:
        prefix = str(source_id) + "::"
        updated = {k: v for k, v in self._records.items() if not k.startswith(prefix)}
        self._commit(updated)

    def _commit(self, records: dict[str, SyncRecord]) -> None:
        content = {k: v.model_dump(mode="json") for k, v in records.items()}
        _atomic_write(self._path, json.dumps(content, indent=2).encode("utf-8"))
        self._records = records


class SyncHistoryStore:
    """Keep the last N sync events per source."""

    def __init__(self, storage_path: Path) -> None:
        self.path = storage_path
        self._path = storage_path / _SYNC_HISTORY_FILE
        if not self._path.exists():
            _atomic_write(self._path, b"{}")
        raw = json.loads(self._path.read_bytes() or b"{}")
        self._history: dict[str, list[SyncEvent]] = {
            k: [SyncEvent.model_validate(e) for e in v] for k, v in raw.items()
        }

    def append(self, event: SyncEvent) -> None:
        key = str(event.source_id)
        entries = list(self._history.get(key, []))
        entries.append(event)
        entries = entries[-_MAX_HISTORY:]
        updated = dict(self._history)
        updated[key] = entries
        self._commit(updated)

    def list_for_source(self, source_id: UUID) -> list[SyncEvent]:
        return list(reversed(self._history.get(str(source_id), [])))

    def _commit(self, history: dict[str, list[SyncEvent]]) -> None:
        content = {k: [e.model_dump(mode="json") for e in v] for k, v in history.items()}
        _atomic_write(self._path, json.dumps(content, indent=2).encode("utf-8"))
        self._history = history
