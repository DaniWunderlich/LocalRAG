"""Durable conversations, isolated evidence and idempotent follow-up messages."""

import json
import logging
import re
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from fastapi.responses import StreamingResponse

from rag.api.profiles import validate_kbs
from rag.config import Settings
from rag.errors import AppError
from rag.generation.generator import generate_answer, generate_answer_stream
from rag.ingestion.loader import load_document
from rag.models import (
    Conversation,
    ConversationCreate,
    ConversationImport,
    ConversationMessage,
    ConversationSend,
    ConversationSummary,
    ConversationUpdate,
    DocumentMeta,
    HistoryMessage,
    Source,
)
from rag.retrieval.retriever import retrieve_chunks
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])
Bundle = Annotated[Services, Depends(get_services)]
logger = logging.getLogger(__name__)


def require_conversation(conversation_id: UUID, services: Services) -> Conversation:
    """Return a saved conversation or an explicit missing-record error."""
    conversation = services.chats.get(conversation_id)
    if conversation is None:
        raise AppError("Chat not found.", 404, "chat_not_found")
    return conversation


def require_active(conversation_id: UUID, services: Services) -> Conversation:
    """Prevent edits from reviving an interrupted deletion."""
    conversation = require_conversation(conversation_id, services)
    if conversation.status != "active":
        raise AppError("Chat deletion is pending. Retry deleting it.", 409, "chat_deleting")
    return conversation


@router.get("")
async def list_conversations(
    services: Bundle, q: Annotated[str, Query(max_length=200)] = ""
) -> list[ConversationSummary]:
    """Return independently selectable conversations in recent-activity order."""
    summaries = services.chats.summaries()
    if not q.strip():
        return summaries
    query = q.strip().casefold()
    matching = {
        item.conversation_id
        for item in services.chats.all(strict=False)
        if query
        in (
            item.title + "\n" + item.folder + "\n" + "\n".join(m.content for m in item.messages)
        ).casefold()
    }
    return [item for item in summaries if item.conversation_id in matching]


@router.post("", status_code=201)
async def create_conversation(request: ConversationCreate, services: Bundle) -> Conversation:
    """Create a durable empty thread with private evidence by default."""
    now = datetime.now(UTC)
    conversation = Conversation(
        conversation_id=uuid4(),
        created_at=now,
        updated_at=now,
        model=request.model or services.settings.ollama_chat_model,
        top_k=request.top_k or services.settings.rag_top_k,
        temperature=services.settings.rag_temperature
        if request.temperature is None
        else request.temperature,
    )
    services.chats.save(conversation)
    return conversation


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: UUID, services: Bundle) -> Conversation:
    """Restore the exact transcript, evidence snapshots and thread preferences."""
    return require_conversation(conversation_id, services)


@router.post("/import", status_code=201)
async def import_conversation(request: ConversationImport, services: Bundle) -> Conversation:
    """Preserve the original session transcript without sending it back to an LLM."""
    existing = services.chats.get(request.conversation_id)
    if existing is not None:
        return existing
    now = datetime.now(UTC)
    first_question = next(
        (item.content for item in request.messages if item.role == "user"), "Imported chat"
    )
    conversation = Conversation(
        conversation_id=request.conversation_id,
        title=first_question[:70],
        created_at=now,
        updated_at=now,
        model=request.model,
        top_k=request.top_k or services.settings.rag_top_k,
        temperature=services.settings.rag_temperature
        if request.temperature is None
        else request.temperature,
        use_library=True,
        messages=[
            ConversationMessage(
                message_id=uuid4(),
                created_at=now,
                role=item.role,
                content=item.content,
                sources=item.sources,
            )
            for item in request.messages
        ],
    )
    services.chats.save(conversation)
    return conversation


@router.patch("/{conversation_id}")
async def update_conversation(
    conversation_id: UUID,
    request: ConversationUpdate,
    services: Bundle,
) -> Conversation:
    """Rename a thread or change only its explicitly supplied preferences."""
    async with services.conversation_lock(conversation_id):
        conversation = require_active(conversation_id, services)
        if request.knowledge_base_ids is not None:
            validate_kbs(request.knowledge_base_ids, services)
        updated = conversation.model_copy(
            update={
                **{
                    name: getattr(request, name)
                    for name in request.model_fields_set
                    if getattr(request, name) is not None
                },
                "updated_at": datetime.now(UTC),
                "automatic_title": False
                if request.title is not None
                else conversation.automatic_title,
            }
        )
        services.chats.save(updated)
        return updated


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: UUID, services: Bundle) -> Response:
    """Delete one chat and unshared private originals, preserving shared evidence."""
    async with services.conversation_lock(conversation_id):
        conversation = require_conversation(conversation_id, services)
        await services.delete_conversation(conversation)
    services.release_conversation_lock(conversation_id)
    return Response(status_code=204)


@router.get("/{conversation_id}/documents")
async def list_attachments(conversation_id: UUID, services: Bundle) -> list[DocumentMeta]:
    """Return this thread's attachments, including failed uploads for retry."""
    conversation = require_conversation(conversation_id, services)
    return [
        meta
        for document_id in conversation.document_ids
        if (meta := services.registry.get(document_id)) is not None
    ]


@router.post("/{conversation_id}/documents", status_code=201)
async def upload_attachment(
    conversation_id: UUID,
    services: Bundle,
    file: Annotated[UploadFile, File()],
) -> DocumentMeta:
    """Index a private attachment, reusing identical content without leaking scope."""
    try:
        async with services.conversation_lock(conversation_id):
            conversation = require_active(conversation_id, services)
            before = {meta.document_id for meta in services.registry.list()}
            meta = await load_document(file, services.registry, services.settings, in_library=False)
            if meta.document_id not in conversation.document_ids:
                conversation = conversation.model_copy(
                    update={
                        "document_ids": [*conversation.document_ids, meta.document_id],
                        "title": meta.filename[:100]
                        if conversation.automatic_title and not conversation.messages
                        else conversation.title,
                        "updated_at": datetime.now(UTC),
                    }
                )
                try:
                    services.chats.save(conversation)
                except OSError:
                    if meta.document_id not in before:
                        services.registry.file_path(meta.document_id).unlink(missing_ok=True)
                        services.registry.delete(meta.document_id)
                    raise
            if meta.status == "indexed":
                return meta
            return await services.queue.enqueue(
                meta.document_id,
                services.registry,
                services.ollama,
                services.qdrant,
                services.settings,
            )
    finally:
        await file.close()


@router.delete("/{conversation_id}/documents/{document_id}", status_code=204)
async def detach_document(conversation_id: UUID, document_id: UUID, services: Bundle) -> Response:
    """Detach evidence; remove its original only when no library or other chat uses it."""
    async with services.conversation_lock(conversation_id):
        conversation = require_active(conversation_id, services)
        if document_id not in conversation.document_ids:
            raise AppError("Attachment not found.", 404, "attachment_not_found")
        await services.remove_private_document(document_id, conversation_id)
        services.chats.save(
            conversation.model_copy(
                update={
                    "document_ids": [
                        item for item in conversation.document_ids if item != document_id
                    ],
                    "updated_at": datetime.now(UTC),
                }
            )
        )
    return Response(status_code=204)


def _resolve_document_ids(conversation: Conversation, services: Services) -> set[UUID]:
    """Combine private attachments with KB-filtered or full library documents."""
    for key in conversation.document_ids:
        meta = services.registry.get(key)
        if meta is not None and meta.status in {"queued", "processing"}:
            raise AppError(
                "Attachments are still being indexed. Wait before sending this question.",
                409,
                "attachments_pending",
            )
        if meta is not None and meta.status in {"failed", "cancelled"}:
            raise AppError(
                "Retry or remove failed attachments before sending this question.",
                409,
                "attachments_failed",
            )
    document_ids = set(conversation.document_ids)
    if conversation.use_library:
        if conversation.knowledge_base_ids:
            kb_docs = services.document_ids_for_kbs(conversation.knowledge_base_ids)
            if kb_docs is not None:
                document_ids.update(kb_docs)
        else:
            document_ids.update(
                meta.document_id for meta in services.registry.list() if meta.in_library
            )
    return document_ids


def chat_settings(conversation: Conversation, services: Services) -> Settings:
    """Resolve explicit chat overrides without mutating shared process settings."""
    return services.settings.model_copy(
        update={
            **conversation.retrieval.model_dump(exclude_none=True),
            "ollama_chat_model": conversation.model or services.settings.ollama_chat_model,
        }
    )


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: UUID,
    request: ConversationSend,
    services: Bundle,
) -> Conversation:
    """Ground a follow-up in this thread's evidence and commit the exchange atomically."""
    async with services.conversation_lock(conversation_id):
        conversation = require_active(conversation_id, services)
        previous = next(
            (item for item in conversation.messages if item.message_id == request.request_id), None
        )
        if previous is not None:
            if previous.role != "user" or previous.content != request.message:
                raise AppError(
                    "This request ID belongs to another message.", 409, "request_conflict"
                )
            return conversation
        if not conversation.model:
            raise AppError("Choose a local chat model first.", 422, "model_required")
        document_ids = _resolve_document_ids(conversation, services)
        settings = chat_settings(conversation, services)
        history = [
            HistoryMessage(role=item.role, content=item.content)
            for item in conversation.messages[-12:]
        ]
        last_questions = [item.content for item in conversation.messages if item.role == "user"][
            -2:
        ]
        query = ("\n".join([*last_questions, request.message]))[-8000:]
        sources = await retrieve_chunks(
            query,
            conversation.top_k,
            services.ollama,
            services.qdrant,
            services.registry,
            settings,
            document_ids=document_ids if document_ids else set(),
            history=history,
        )
        result = await generate_answer(
            request.message,
            sources,
            conversation.model,
            conversation.temperature,
            services.ollama,
            settings,
            history=history,
            allow_general=not document_ids,
            system_prompt=conversation.system_prompt,
            response_language=conversation.response_language,
        )
        now = datetime.now(UTC)
        turns = [
            ConversationMessage(
                message_id=request.request_id, role="user", content=request.message, created_at=now
            ),
            ConversationMessage(
                message_id=uuid4(),
                role="assistant",
                content=result.answer,
                sources=result.sources,
                created_at=now,
            ),
        ]
        conversation = conversation.model_copy(
            update={
                "messages": [*conversation.messages, *turns],
                "title": request.message[:70]
                if conversation.automatic_title and not conversation.messages
                else conversation.title,
                "updated_at": now,
            }
        )
        services.ensure_visible_sources(result.sources)
        services.chats.save(conversation)
        return conversation


def _sse(event: dict[str, object]) -> str:
    """Format one SSE data frame."""
    return f"data: {json.dumps(event, default=str)}\n\n"


@router.post("/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: UUID,
    request: ConversationSend,
    services: Bundle,
) -> StreamingResponse:
    """Stream tokens as SSE events, saving the exchange only after full generation.

    Events: status (retrieving|generating), token, done (with full conversation), error.
    The conversation is not modified if the client disconnects before the done event.
    """

    async def event_stream() -> object:
        saved = False
        try:
            conversation = require_active(conversation_id, services)
            previous = next(
                (m for m in conversation.messages if m.message_id == request.request_id), None
            )
            if previous is not None:
                if previous.role != "user" or previous.content != request.message:
                    yield _sse(
                        {
                            "type": "error",
                            "code": "request_conflict",
                            "detail": "This request ID belongs to another message.",
                        }
                    )
                    return
                yield _sse({"type": "done", "conversation": conversation.model_dump(mode="json")})
                saved = True
                return

            if not conversation.model:
                yield _sse(
                    {
                        "type": "error",
                        "code": "model_required",
                        "detail": "Choose a local chat model first.",
                    }
                )
                return

            document_ids = _resolve_document_ids(conversation, services)
            settings = chat_settings(conversation, services)
            starting_revision = conversation.revision

            history = [
                HistoryMessage(role=item.role, content=item.content)
                for item in conversation.messages[-12:]
            ]
            last_questions = [
                item.content for item in conversation.messages if item.role == "user"
            ][-2:]
            query = ("\n".join([*last_questions, request.message]))[-8000:]

            yield _sse({"type": "status", "status": "retrieving"})
            sources = await retrieve_chunks(
                query,
                conversation.top_k,
                services.ollama,
                services.qdrant,
                services.registry,
                settings,
                document_ids=document_ids if document_ids else set(),
                history=history,
            )

            yield _sse({"type": "status", "status": "generating"})
            token_stream, final_sources = await generate_answer_stream(
                request.message,
                sources,
                conversation.model,
                conversation.temperature,
                services.ollama,
                settings,
                history=history,
                allow_general=not document_ids,
                system_prompt=conversation.system_prompt,
                response_language=conversation.response_language,
            )

            full_answer = ""
            async for token in token_stream:
                full_answer += token
                yield _sse({"type": "token", "content": token})

            # Reject fabricated source labels.
            invalid = [
                v
                for v in re.findall(r"\[Source (\d+)\]", full_answer)
                if int(v) not in range(1, len(final_sources) + 1)
            ]
            if invalid:
                yield _sse(
                    {
                        "type": "error",
                        "code": "invalid_citation",
                        "detail": "The model returned an unknown source reference.",
                    }
                )
                return

            answer_sources: list[Source] = final_sources

            async with services.conversation_lock(conversation_id):
                # Re-read conversation to apply idempotency check under the lock.
                conversation = require_active(conversation_id, services)
                if any(m.message_id == request.request_id for m in conversation.messages):
                    previous = next(
                        m for m in conversation.messages if m.message_id == request.request_id
                    )
                    if previous.role != "user" or previous.content != request.message:
                        raise AppError(
                            "This request ID belongs to another message.", 409, "request_conflict"
                        )
                    yield _sse(
                        {"type": "done", "conversation": conversation.model_dump(mode="json")}
                    )
                    saved = True
                    return

                if conversation.revision != starting_revision:
                    raise AppError(
                        "The chat changed during generation. Retry using the current chat.",
                        409,
                        "chat_changed",
                    )

                now = datetime.now(UTC)
                turns = [
                    ConversationMessage(
                        message_id=request.request_id,
                        role="user",
                        content=request.message,
                        created_at=now,
                    ),
                    ConversationMessage(
                        message_id=uuid4(),
                        role="assistant",
                        content=full_answer,
                        sources=answer_sources,
                        created_at=now,
                    ),
                ]
                updated = conversation.model_copy(
                    update={
                        "messages": [*conversation.messages, *turns],
                        "title": request.message[:70]
                        if conversation.automatic_title and not conversation.messages
                        else conversation.title,
                        "updated_at": now,
                    }
                )
                services.ensure_visible_sources(answer_sources)
                services.chats.save(updated)

            yield _sse({"type": "done", "conversation": updated.model_dump(mode="json")})
            saved = True

        except AppError as exc:
            yield _sse({"type": "error", "code": exc.code, "detail": exc.message})
        finally:
            if not saved:
                logger.info("stream_aborted", extra={"conversation_id": str(conversation_id)})

    return StreamingResponse(event_stream(), media_type="text/event-stream")
