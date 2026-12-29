"""Idempotent, backed-up ownership migration without rewriting document bytes."""

import json
from datetime import UTC, datetime
from pathlib import Path

from rag.accounts import AccountStore
from rag.errors import AppError
from rag.storage.documents import atomic_write


def migrate_ownership(path: Path, accounts: AccountStore) -> None:
    owner = accounts.meta("legacy_owner")
    if not owner:
        raise AppError("Initial administrator ownership is missing.", 409, "migration_required")
    if accounts.meta("ownership_v1"):
        return
    backup = path / ".migrations" / datetime.now(UTC).strftime("ownership-%Y%m%dT%H%M%S%f")
    backup.mkdir(parents=True)
    known = {str(user.user_id) for user in accounts.users()}
    files = [path / name for name in ("registry.json", "knowledge_bases.json", "sources.json")]
    files += [
        file
        for folder in ("chats", "assistants", "prompts")
        for file in (path / folder).glob("*.json")
    ]
    for file in files:
        if not file.exists():
            continue
        raw = file.read_bytes()
        content = json.loads(raw)
        records = list(content.values()) if file.parent == path else [content]
        for record in records:
            previous = record.get("owner_id")
            if previous is not None and previous not in known:
                raise AppError(
                    "A record references a missing user. Restore the matching account database.",
                    409,
                    "owner_missing",
                )
            if previous is None:
                record["owner_id"] = owner
        original = backup / file.relative_to(path)
        original.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(original, raw)
        atomic_write(file, json.dumps(content, ensure_ascii=False, indent=2).encode())
    accounts.meta("ownership_v1", "complete")
