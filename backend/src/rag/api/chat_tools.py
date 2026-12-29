"""Explicit, non-destructive transcript and document workflows."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response

from rag.api.conversations import (
    _resolve_document_ids,
    chat_settings,
    require_active,
    require_conversation,
    send_message,
)
from rag.api.profiles import validate_kbs
from rag.errors import AppError
from rag.generation.generator import _prepare_generation, generate_answer
from rag.models import (
    ChatResponse,
    Conversation,
    ConversationBranch,
    ConversationSend,
    DocumentAnalysis,
    HistoryMessage,
    ModelCompare,
    ProfileApply,
    Source,
)
from rag.retrieval.retriever import retrieve_chunks
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1", tags=["chat tools"])
Bundle = Annotated[Services, Depends(get_services)]


@router.post("/conversations/{conversation_id}/assistant")
async def apply_assistant(
    conversation_id: UUID, request: ProfileApply, services: Bundle
) -> Conversation:
    async with services.conversation_lock(conversation_id):
        conversation = require_active(conversation_id, services)
        profile = services.assistants.get(request.profile_id)
        if profile is None:
            raise AppError("Assistant not found.", 404, "profile_not_found")
        validate_kbs(profile.knowledge_base_ids, services)
        updated = conversation.model_copy(
            update={
                **{
                    name: getattr(profile, name)
                    for name in (
                        "system_prompt",
                        "model",
                        "knowledge_base_ids",
                        "temperature",
                        "top_k",
                        "retrieval",
                        "response_language",
                    )
                },
                "model": profile.model or conversation.model or services.settings.ollama_chat_model,
                "use_library": bool(profile.knowledge_base_ids),
                "updated_at": datetime.now(UTC),
            },
            deep=True,
        )
        services.chats.save(updated)
        return updated


@router.post("/conversations/{conversation_id}/prompt")
async def apply_prompt(
    conversation_id: UUID, request: ProfileApply, services: Bundle
) -> Conversation:
    async with services.conversation_lock(conversation_id):
        conversation = require_active(conversation_id, services)
        prompt = services.prompts.get(request.profile_id)
        if prompt is None:
            raise AppError("Prompt template not found.", 404, "profile_not_found")
        updated = conversation.model_copy(
            update={"system_prompt": prompt.content, "updated_at": datetime.now(UTC)}
        )
        services.chats.save(updated)
        return updated


@router.get("/conversations/{conversation_id}/export")
async def export_chat(
    conversation_id: UUID,
    services: Bundle,
    format: Annotated[Literal["markdown", "json"], Query()] = "markdown",
) -> Response:
    conversation = require_conversation(conversation_id, services)
    if format == "json":
        content = conversation.model_dump_json(indent=2)
        media_type, extension = "application/json", "json"
    else:
        blocks = [f"# {conversation.title}"]
        for message in conversation.messages:
            blocks.append(f"## {message.role.title()}\n\n{message.content}")
            for source in message.sources:
                location = (
                    f"page {source.page}"
                    if source.page
                    else source.section or f"chunk {source.chunk_index + 1}"
                )
                blocks.append(
                    f"### Source {source.source_id}: {source.filename} ({location})\n\n{source.text}"
                )
        content = "\n\n".join(blocks) + "\n"
        media_type, extension = "text/markdown", "md"
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="chat-{conversation_id}.{extension}"'
        },
    )


@router.post("/conversations/{conversation_id}/branches", status_code=201)
async def branch_chat(
    conversation_id: UUID, request: ConversationBranch, services: Bundle
) -> Conversation:
    async with services.conversation_lock(conversation_id):
        original = require_active(conversation_id, services)
        messages = original.messages
        index = len(messages) - 1
        if request.message_id is not None:
            index = next(
                (i for i, item in enumerate(messages) if item.message_id == request.message_id), -1
            )
            if index < 0:
                raise AppError("Message not found.", 404, "message_not_found")
        question: str | None = None
        if request.mode != "fork":
            if request.message_id is None:
                index = next(
                    (i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user"), -1
                )
            if index < 0 or messages[index].role != "user":
                raise AppError(
                    "Select a user message to edit or regenerate.", 422, "user_message_required"
                )
            if request.mode == "edit" and request.content is None:
                raise AppError("Supply the edited message.", 422, "message_required")
            question = request.content if request.mode == "edit" else messages[index].content
            if question is None or len(question) > 8000:
                raise AppError("This message exceeds the question limit.", 422, "message_too_long")
            prefix = messages[:index]
        else:
            prefix = messages[: index + 1]
        now = datetime.now(UTC)
        branch = original.model_copy(
            update={
                "conversation_id": uuid4(),
                "title": (original.title[:108] + " (branch)"),
                "created_at": now,
                "updated_at": now,
                "revision": 0,
                "automatic_title": False,
                "messages": prefix,
                "model": request.model or original.model,
            },
            deep=True,
        )
        # Persist attachment references before releasing the parent lock. A model
        # failure leaves a usable branch with its settings and files for retry.
        services.chats.save(branch)
    if question is not None:
        try:
            return await send_message(
                branch.conversation_id,
                ConversationSend(request_id=uuid4(), message=question),
                services,
            )
        except AppError as exc:
            raise AppError(
                f"A branch was saved as {branch.conversation_id}, but generation failed. Open it and retry.",
                exc.status_code,
                "branch_generation_failed",
            ) from exc
    return branch


@router.post("/conversations/{conversation_id}/compare")
async def compare_models(
    conversation_id: UUID, request: ModelCompare, services: Bundle
) -> dict[str, ChatResponse]:
    return await _compare_models(request, services, require_active(conversation_id, services))


@router.post("/models/compare")
async def compare_models_without_chat(
    request: ModelCompare, services: Bundle
) -> dict[str, ChatResponse]:
    """Compare general answers without creating a chat or selecting library evidence."""
    return await _compare_models(request, services)


async def _compare_models(
    request: ModelCompare, services: Services, conversation: Conversation | None = None
) -> dict[str, ChatResponse]:
    models = [name.strip() for name in request.models]
    if any(not name or len(name) > 200 for name in models) or models[0] == models[1]:
        raise AppError("Choose two different local models.", 422, "models_required")
    ids = _resolve_document_ids(conversation, services) if conversation else set()
    settings = chat_settings(conversation, services) if conversation else services.settings
    history = [
        HistoryMessage(role=m.role, content=m.content)
        for m in (conversation.messages[-12:] if conversation else [])
    ]
    sources = await retrieve_chunks(
        request.message,
        conversation.top_k if conversation else settings.rag_top_k,
        services.ollama,
        services.qdrant,
        services.registry,
        settings,
        document_ids=ids,
        history=history,
    )
    answers = await asyncio.gather(
        *(
            generate_answer(
                request.message,
                sources,
                model,
                conversation.temperature if conversation else settings.rag_temperature,
                services.ollama,
                settings,
                history=history,
                allow_general=not ids,
                system_prompt=conversation.system_prompt if conversation else "",
                response_language=conversation.response_language if conversation else "",
            )
            for model in models
        )
    )
    for answer in answers:
        services.ensure_visible_sources(answer.sources)
    return dict(zip(models, answers, strict=True))


@router.post("/analysis")
async def analyse_documents(request: DocumentAnalysis, services: Bundle) -> ChatResponse:
    ids = list(dict.fromkeys(request.document_ids))
    if request.task == "compare" and len(ids) < 2:
        raise AppError("Select at least two documents to compare.", 422, "documents_required")
    private_ids = set()
    if request.conversation_id:
        private_ids = set(require_active(request.conversation_id, services).document_ids)
    sources: list[Source] = []
    for key in ids:
        meta = services.registry.get(key)
        if meta is None or (not meta.in_library and key not in private_ids):
            raise AppError("Document not found in the selected scope.", 404, "document_not_found")
        if meta.status != "indexed":
            raise AppError("All selected documents must be indexed first.", 409, "not_indexed")
        chunks = await services.qdrant.fetch_document_chunks(key)
        if len(chunks) != meta.chunk_count or not chunks:
            raise AppError(
                "The document index is incomplete. Reindex before analysis.", 409, "index_missing"
            )
        for chunk in chunks:
            sources.append(
                Source.model_validate(
                    {
                        **chunk,
                        "document_id": key,
                        "filename": meta.filename,
                        "chunk_id": f"{key}:{chunk['chunk_index']}",
                        "score": 0.0,
                    }
                )
            )
    task = {
        "summarize": "Summarize every selected document, identifying each by its filename.",
        "compare": "Compare the selected documents, showing agreements and differences.",
        "extract": "Extract the requested information from every selected document.",
    }[request.task]
    format_instruction = {
        "markdown": "Use Markdown prose and cite [Source N].",
        "table": "Return a Markdown table with document, findings and [Source N] citations.",
        "json": 'Return only valid JSON (no fences), with a "documents" array of objects containing "filename", "findings" and "sources". Use [Source N] strings for citations.',
    }[request.output_format]
    question = f"{task}\n{format_instruction}\n{request.instructions}"
    settings = services.settings
    prepared = await _prepare_generation(
        question, sources, request.model, 0.2, services.ollama, settings, None, allow_general=False
    )
    if prepared is None or len(prepared[1]) != len(sources):
        raise AppError(
            "The selected documents exceed this model's analysis context. Select smaller documents or a larger context budget.",
            422,
            "analysis_context_limit",
        )
    result = await generate_answer(question, sources, request.model, 0.2, services.ollama, settings)
    if len(result.sources) != len(sources):
        raise AppError(
            "The model context changed during analysis. Retry the request.",
            409,
            "analysis_context_changed",
        )
    if request.output_format == "json":
        try:
            parsed = json.loads(result.answer)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("documents"), list):
                raise ValueError("Invalid analysis shape")
            expected_filenames = {source.filename for source in sources}
            if {
                item.get("filename") for item in parsed["documents"] if isinstance(item, dict)
            } != expected_filenames:
                raise ValueError("Missing or unknown documents")
            for item in parsed["documents"]:
                if not isinstance(item, dict) or not all(
                    name in item for name in ("filename", "findings", "sources")
                ):
                    raise ValueError("Missing document fields")
                if not isinstance(item["findings"], (str, list, dict)) or not isinstance(
                    item["sources"], list
                ):
                    raise ValueError("Invalid document fields")
                valid_labels = {
                    f"[Source {source.source_id}]"
                    for source in result.sources
                    if source.filename == item["filename"]
                }
                if not item["sources"] or any(
                    not isinstance(label, str) or label not in valid_labels
                    for label in item["sources"]
                ):
                    raise ValueError("Invalid document citations")
        except (ValueError, TypeError) as exc:
            raise AppError(
                "The model did not return valid analysis JSON. Retry or select Markdown.",
                502,
                "invalid_analysis_json",
            ) from exc
    services.ensure_visible_sources(result.sources)
    return result
