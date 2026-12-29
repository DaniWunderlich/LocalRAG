"""Atomic, independent assistant and prompt records on the existing data volume."""

from pathlib import Path
from uuid import UUID

from rag.errors import AppError
from rag.models import Assistant, PromptTemplate
from rag.storage.documents import atomic_write


class ProfileStore[T: (Assistant, PromptTemplate)]:
    def __init__(self, path: Path, model: type[T]) -> None:
        self.path = path
        self.model = model
        path.mkdir(parents=True, exist_ok=True)

    def get(self, profile_id: UUID) -> T | None:
        path = self.path / f"{profile_id}.json"
        if not path.exists():
            return None
        try:
            record = self.model.model_validate_json(path.read_bytes())
            if record.profile_id != profile_id:
                raise ValueError("Profile ID mismatch")
            return record
        except (ValueError, OSError) as exc:
            raise AppError(
                "A saved profile is unreadable. Restore its JSON record.", 409, "profile_unreadable"
            ) from exc

    def list(self) -> list[T]:
        records = []
        for path in self.path.glob("*.json"):
            try:
                profile_id = UUID(path.stem)
            except ValueError as exc:
                raise AppError(
                    "A saved profile filename is invalid.", 409, "profile_unreadable"
                ) from exc
            if (record := self.get(profile_id)) is not None:
                records.append(record)
        return sorted(records, key=lambda record: record.name.casefold())

    def save(self, record: T) -> None:
        atomic_write(
            self.path / f"{record.profile_id}.json",
            record.model_dump_json(indent=2).encode("utf-8"),
        )

    def delete(self, profile_id: UUID) -> None:
        (self.path / f"{profile_id}.json").unlink(missing_ok=True)
