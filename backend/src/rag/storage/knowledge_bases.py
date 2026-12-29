"""Atomic JSON storage for knowledge base records."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from pydantic import TypeAdapter

from rag.models import KnowledgeBase

DEFAULT_KB_NAME = "Default Library"
_REGISTRY_FILENAME = "knowledge_bases.json"


def atomic_write_kb(path: Path, content: bytes) -> None:
    """Flush a sibling temporary file before replacing its destination."""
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


class KnowledgeBaseStore:
    """Keep durable KB metadata; callers serialise mutations with a lock if needed."""

    def __init__(self, storage_path: Path) -> None:
        self.path = storage_path
        self.path.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.path / _REGISTRY_FILENAME
        if not self.registry_path.exists():
            atomic_write_kb(self.registry_path, b"{}")
        self._kbs = TypeAdapter(dict[UUID, KnowledgeBase]).validate_json(
            self.registry_path.read_bytes()
        )
        if any(key != value.knowledge_base_id for key, value in self._kbs.items()):
            raise ValueError("Knowledge base registry IDs are inconsistent.")

    def get(self, knowledge_base_id: UUID) -> KnowledgeBase | None:
        """Find one KB or return None."""
        return self._kbs.get(knowledge_base_id)

    def list(self) -> list[KnowledgeBase]:
        """Return all KBs sorted by creation date."""
        return sorted(self._kbs.values(), key=lambda kb: kb.created_at)

    def save(self, kb: KnowledgeBase) -> None:
        """Persist an insert or update atomically."""
        self._commit(self._kbs | {kb.knowledge_base_id: kb})

    def delete(self, knowledge_base_id: UUID) -> None:
        """Remove a KB record; document assignments are managed separately."""
        kbs = self._kbs.copy()
        kbs.pop(knowledge_base_id, None)
        self._commit(kbs)

    def _commit(self, kbs: dict[UUID, KnowledgeBase]) -> None:
        content = {str(k): v.model_dump(mode="json") for k, v in kbs.items()}
        atomic_write_kb(self.registry_path, json.dumps(content, indent=2).encode("utf-8"))
        self._kbs = kbs
