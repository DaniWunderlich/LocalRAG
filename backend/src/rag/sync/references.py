"""Reference-safe source bindings over immutable, owner-scoped documents."""

from rag.storage.conversations import ConversationStore


def memberships(meta, records, kb_store):
    manual = meta.manual_knowledge_base_ids
    if manual is None:
        manual = list(meta.knowledge_base_ids)

    def valid(key):
        return kb_store.get(key) is not None

    manual = [key for key in manual if valid(key)]
    contributed = [key for record in records for key in record.knowledge_base_ids if valid(key)]
    return manual, list(dict.fromkeys(manual + contributed))


async def reconcile_document(document_id, registry, sync_records, kb_store, qdrant, *, keep=False):
    meta = registry.get(document_id)
    if meta is None:
        return
    records = sync_records.list_for_document(document_id)
    manual, kb_ids = memberships(meta, records, kb_store)
    if keep:
        manual = list(dict.fromkeys(manual + meta.knowledge_base_ids))
        kb_ids = list(dict.fromkeys(kb_ids + manual))
    updates = {
        "manual_knowledge_base_ids": manual,
        "knowledge_base_ids": kb_ids,
        "source_ids": list(dict.fromkeys(record.source_id for record in records)),
    }
    if records or manual or not meta.source_managed or keep:
        registry.save(
            meta.model_copy(
                update=updates
                | {"in_library": True, "source_managed": meta.source_managed and not keep}
            )
        )
        return
    # Historical chat evidence and private attachments retain their originals.
    # This internal integrity scan intentionally includes every account's refs.
    referenced = any(
        document_id in chat.document_ids
        or any(
            source.document_id == document_id
            for message in chat.messages
            for source in message.sources
        )
        for chat in ConversationStore(registry.path).all()
    )
    if referenced:
        registry.save(meta.model_copy(update=updates | {"in_library": False}))
        return
    async with registry.document_lock(document_id):
        registry.save(meta.model_copy(update=updates | {"status": "deleting"}))
        await qdrant.delete_document(document_id)
        registry.file_path(document_id).unlink(missing_ok=True)
        (registry.path / "parsed" / f"{document_id}.json").unlink(missing_ok=True)
        registry.delete(document_id)
