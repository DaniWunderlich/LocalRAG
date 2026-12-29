"""Version-one integration schemas, independent of chat and source management."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from rag.models import DocumentMeta, PageContent, Source


class KnowledgeSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=8000)
    knowledge_base_ids: list[UUID] | None = Field(default=None, max_length=100)
    top_k: int = Field(default=5, ge=1, le=20)


class KnowledgeAsk(KnowledgeSearch):
    model: str | None = Field(default=None, min_length=1, max_length=200)
    temperature: float = Field(default=0.2, ge=0, le=1)


class KnowledgeDocuments(BaseModel):
    items: list[DocumentMeta]
    total: int
    offset: int
    next_offset: int | None


class KnowledgeContent(BaseModel):
    document_id: UUID
    filename: str
    pages: list[PageContent]
    total_chars: int
    offset: int
    next_offset: int | None


class KnowledgeJob(BaseModel):
    job_id: UUID
    document_id: UUID
    status: Literal["queued", "processing", "indexed", "failed", "cancelled"]
    chunk_count: int
    error: str | None = None


class KnowledgeIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reindex: bool = False


class KnowledgeAnswer(BaseModel):
    answer: str
    sources: list[Source]


class KnowledgeError(BaseModel):
    detail: str
    code: str
