"""Per-request ownership views over the existing atomic stores."""

from contextvars import ContextVar
from typing import Any
from uuid import UUID

from rag.accounts import Principal
from rag.errors import AppError
from rag.models import ConversationSummary

current_principal: ContextVar[Principal | None] = ContextVar("localrag_principal", default=None)


class OwnedStore:
    def __init__(self, raw: Any, principal: Principal, key: str, *, shared: bool = False) -> None:
        self.raw, self.principal, self.key, self.shared = raw, principal, key, shared

    def __getattr__(self, name: str) -> Any:
        return getattr(self.raw, name)

    def readable(self, record: Any) -> bool:
        return record is not None and (
            self.principal.kind == "operator"
            or record.owner_id == self.principal.user_id
            or (self.shared and self.principal.user_id in record.shared_with)
        )

    def get(self, key: UUID) -> Any:
        record = self.raw.get(key)
        return record if self.readable(record) else None

    def list(self) -> list[Any]:
        return [record for record in self.raw.list() if self.readable(record)]

    def require_write(self, key: UUID) -> Any:
        record = self.get(key)
        if record is None:
            raise AppError("Record not found.", 404, "record_not_found")
        if self.principal.kind != "operator" and record.owner_id != self.principal.user_id:
            raise AppError("This shared knowledge base is read-only.", 403, "read_only")
        return record

    def save(self, record: Any) -> None:
        existing = self.raw.get(getattr(record, self.key))
        if existing is not None:
            self.require_write(getattr(record, self.key))
        owner = existing.owner_id if existing else self.principal.user_id
        if record.owner_id is not None and record.owner_id != owner:
            raise AppError("Record ownership cannot be changed.", 403, "owner_immutable")
        if not record.model_config.get("frozen", False):
            record.owner_id = owner
        else:
            record = record.model_copy(update={"owner_id": owner})
        self.raw.save(record)

    def delete(self, key: UUID) -> None:
        self.require_write(key)
        self.raw.delete(key)


class OwnedChats(OwnedStore):
    def all(self, *, strict: bool = True) -> list:
        return [item for item in self.raw.all(strict=strict) if self.readable(item)]

    def summaries(self) -> list[ConversationSummary]:
        return [
            ConversationSummary(
                conversation_id=item.conversation_id,
                title=item.title,
                folder=item.folder,
                updated_at=item.updated_at,
                message_count=len(item.messages),
                document_count=len(item.document_ids),
                status=item.status,
            )
            for item in self.all(strict=False)
        ]


class OwnedDocuments(OwnedStore):
    def __init__(self, raw: Any, principal: Principal, kbs: OwnedStore) -> None:
        super().__init__(raw, principal, "document_id")
        self.kbs = kbs

    def readable(self, record: Any) -> bool:
        return record is not None and (
            super().readable(record)
            or (
                record.in_library
                and bool(
                    set(record.knowledge_base_ids)
                    & {kb.knowledge_base_id for kb in self.kbs.list()}
                )
            )
        )

    def find_by_hash(self, digest: str) -> Any:
        return next(
            (
                record
                for record in self.raw.list()
                if record.sha256 == digest
                and (self.principal.kind == "operator" or record.owner_id == self.principal.user_id)
            ),
            None,
        )

    def get(self, key: UUID) -> Any:
        record = super().get(key)
        if (
            record is not None
            and record.owner_id != self.principal.user_id
            and self.principal.kind != "operator"
        ):
            allowed = {kb.knowledge_base_id for kb in self.kbs.list()}
            return record.model_copy(
                update={
                    "knowledge_base_ids": [
                        key for key in record.knowledge_base_ids if key in allowed
                    ],
                    "manual_knowledge_base_ids": [
                        key for key in record.manual_knowledge_base_ids if key in allowed
                    ]
                    if record.manual_knowledge_base_ids is not None
                    else None,
                }
            )
        return record

    def list(self) -> list:
        return [self.get(record.document_id) for record in self.raw.list() if self.readable(record)]

    def file_path(self, key: UUID):
        if self.get(key) is None:
            raise AppError("Document not found.", 404, "document_not_found")
        return self.raw.file_path(key)
