"""Local configuration profiles; applying them copies values into a conversation."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response

from rag.errors import AppError
from rag.models import Assistant, AssistantCreate, PromptCreate, PromptTemplate
from rag.services import Services, get_services

router = APIRouter(prefix="/api/v1", tags=["profiles"])
Bundle = Annotated[Services, Depends(get_services)]


def validate_kbs(ids: list[UUID], services: Services) -> None:
    if any(services.kb_store.get(key) is None for key in ids):
        raise AppError("A selected knowledge base no longer exists.", 422, "kb_not_found")


@router.get("/assistants")
async def list_assistants(services: Bundle) -> list[Assistant]:
    return services.assistants.list()


@router.post("/assistants", status_code=201)
async def create_assistant(request: AssistantCreate, services: Bundle) -> Assistant:
    validate_kbs(request.knowledge_base_ids, services)
    now = datetime.now(UTC)
    record = Assistant(**request.model_dump(), profile_id=uuid4(), created_at=now, updated_at=now)
    services.assistants.save(record)
    return record


@router.put("/assistants/{profile_id}")
async def replace_assistant(
    profile_id: UUID, request: AssistantCreate, services: Bundle
) -> Assistant:
    previous = services.assistants.get(profile_id)
    if previous is None:
        raise AppError("Assistant not found.", 404, "profile_not_found")
    validate_kbs(request.knowledge_base_ids, services)
    record = Assistant(
        **request.model_dump(),
        profile_id=profile_id,
        created_at=previous.created_at,
        updated_at=datetime.now(UTC),
    )
    services.assistants.save(record)
    return record


@router.delete("/assistants/{profile_id}", status_code=204)
async def delete_assistant(profile_id: UUID, services: Bundle) -> Response:
    if services.assistants.get(profile_id) is None:
        raise AppError("Assistant not found.", 404, "profile_not_found")
    services.assistants.delete(profile_id)
    return Response(status_code=204)


@router.get("/prompts")
async def list_prompts(services: Bundle) -> list[PromptTemplate]:
    return services.prompts.list()


@router.post("/prompts", status_code=201)
async def create_prompt(request: PromptCreate, services: Bundle) -> PromptTemplate:
    now = datetime.now(UTC)
    record = PromptTemplate(
        **request.model_dump(), profile_id=uuid4(), created_at=now, updated_at=now
    )
    services.prompts.save(record)
    return record


@router.put("/prompts/{profile_id}")
async def replace_prompt(
    profile_id: UUID, request: PromptCreate, services: Bundle
) -> PromptTemplate:
    previous = services.prompts.get(profile_id)
    if previous is None:
        raise AppError("Prompt template not found.", 404, "profile_not_found")
    record = PromptTemplate(
        **request.model_dump(),
        profile_id=profile_id,
        created_at=previous.created_at,
        updated_at=datetime.now(UTC),
    )
    services.prompts.save(record)
    return record


@router.delete("/prompts/{profile_id}", status_code=204)
async def delete_prompt(profile_id: UUID, services: Bundle) -> Response:
    if services.prompts.get(profile_id) is None:
        raise AppError("Prompt template not found.", 404, "profile_not_found")
    services.prompts.delete(profile_id)
    return Response(status_code=204)
