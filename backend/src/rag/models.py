"""Typed document, retrieval and API data shared by the application modules."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DocumentMeta(BaseModel):
    """Persistent metadata independent of the vector index."""

    model_config = ConfigDict(frozen=True)
    document_id: UUID
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_at: datetime
    chunk_count: int = 0
    status: Literal["queued", "processing", "indexed", "failed", "cancelled", "deleting"] = (
        "processing"
    )
    error: str | None = None
    in_library: bool = True
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    owner_id: UUID | None = None
    created_at: datetime | None = None
    modified_at: datetime | None = None
    indexed_at: datetime | None = None
    embedding_model: str | None = None
    embedding_digest: str | None = None
    parser_provider: str | None = None
    progress: int = Field(default=0, ge=0, le=100)
    stage: str = "pending"
    source_ids: list[UUID] = Field(default_factory=list)
    source_managed: bool = False
    manual_knowledge_base_ids: list[UUID] | None = None
    version: int = Field(default=1, ge=1)
    supersedes: UUID | None = None


class DocumentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    tags: list[str] | None = Field(default=None, max_length=50)
    knowledge_base_ids: list[UUID] | None = Field(default=None, max_length=100)


class KnowledgeBase(BaseModel):
    """A named logical grouping of library documents."""

    model_config = ConfigDict(frozen=True)
    knowledge_base_id: UUID
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    created_at: datetime
    updated_at: datetime
    owner_id: UUID | None = None
    shared_with: list[UUID] = Field(default_factory=list)


class KnowledgeBaseSummary(BaseModel):
    """Lightweight KB navigation data with computed document count."""

    knowledge_base_id: UUID
    name: str
    description: str = ""
    document_count: int
    updated_at: datetime
    owner_id: UUID | None = None
    shared_with: list[UUID] = Field(default_factory=list)
    can_edit: bool = True


class KnowledgeBaseCreate(BaseModel):
    """Required and optional fields for creating a knowledge base."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class KnowledgeBaseUpdate(BaseModel):
    """Validated partial edits to a knowledge base."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    shared_with: list[UUID] | None = Field(default=None, max_length=100)


class DocumentSource(BaseModel):
    """A watched local directory that is periodically synchronised."""

    model_config = ConfigDict(frozen=True)
    source_id: UUID
    name: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1)  # Filesystem path stored as string
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    enabled: bool = True
    auto_sync: bool = False
    sync_interval_minutes: int = Field(default=60, ge=1, le=10080)
    include_patterns: list[str] = Field(default_factory=lambda: ["*"])
    exclude_patterns: list[str] = Field(default_factory=list)
    on_delete: Literal["remove", "keep"] = "remove"
    created_at: datetime
    updated_at: datetime
    last_synced_at: datetime | None = None
    last_sync_status: Literal["ok", "error", "partial", "never"] = "never"
    last_sync_error: str | None = None
    owner_id: UUID | None = None


class SyncRecord(BaseModel):
    """Tracks a single file synchronised from a DocumentSource."""

    model_config = ConfigDict(frozen=True)
    source_id: UUID
    relative_path: str
    document_id: UUID
    sha256: str
    synced_at: datetime
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)
    previous_document_id: UUID | None = None


class SyncEvent(BaseModel):
    """One synchronisation run result stored in source history."""

    source_id: UUID
    started_at: datetime
    finished_at: datetime
    status: Literal["ok", "error", "partial"]
    added: int = 0
    changed: int = 0
    deleted: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None


class DocumentSourceCreate(BaseModel):
    """Required and optional fields for creating a document source."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1)
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    auto_sync: bool = False
    enabled: bool = True
    sync_interval_minutes: int = Field(default=60, ge=1, le=10080)
    include_patterns: list[str] = Field(default_factory=lambda: ["*"])
    exclude_patterns: list[str] = Field(default_factory=list)
    on_delete: Literal["remove", "keep"] = "remove"


class DocumentSourceUpdate(BaseModel):
    """Validated partial edits to a document source."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=120)
    path: str | None = Field(default=None, min_length=1)
    knowledge_base_ids: list[UUID] | None = None
    enabled: bool | None = None
    auto_sync: bool | None = None
    sync_interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    include_patterns: list[str] | None = None
    exclude_patterns: list[str] | None = None
    on_delete: Literal["remove", "keep"] | None = None


class DocumentSourceSummary(BaseModel):
    """Lightweight source navigation data."""

    source_id: UUID
    name: str
    path: str
    enabled: bool
    auto_sync: bool
    document_count: int
    last_synced_at: datetime | None
    last_sync_status: Literal["ok", "error", "partial", "never"]
    last_sync_error: str | None = None
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    sync_interval_minutes: int = 60
    include_patterns: list[str] = Field(default_factory=lambda: ["*"])
    exclude_patterns: list[str] = Field(default_factory=list)
    on_delete: Literal["remove", "keep"] = "remove"


class PageContent(BaseModel):
    """Extracted text retaining its original page or section."""

    page: int | None = None
    section: str | None = None
    text: str


class Chunk(PageContent):
    """A bounded piece of text with its document-wide position."""

    chunk_index: int
    token_count: int


class Source(PageContent):
    """A retrieved excerpt; source IDs refer to the exact generation context."""

    source_id: int = 0
    chunk_id: str
    document_id: UUID
    filename: str
    chunk_index: int
    score: float
    embedding_model: str
    score_kind: Literal["dense", "bm25"] = "dense"
    fusion_score: float | None = None


class SearchRequest(BaseModel):
    """Bound the query and retrieval workload."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    query: str = Field(min_length=1, max_length=8000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    retrieval: RetrievalOptions | None = None


class ChatRequest(BaseModel):
    """A stateless question with optional session-specific settings."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    message: str = Field(min_length=1, max_length=8000)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    top_k: int | None = Field(default=None, ge=1, le=20)
    temperature: float | None = Field(default=None, ge=0, le=1)
    retrieval: RetrievalOptions | None = None


class ChatResponse(BaseModel):
    """Generated answer and precisely the excerpts supplied to the model."""

    answer: str
    sources: list[Source]


class HistoryMessage(BaseModel):
    """A previous turn used to interpret a follow-up, without becoming evidence."""

    role: Literal["user", "assistant"]
    content: str


class ConversationMessage(HistoryMessage):
    """A durable message and its original evidence snapshot."""

    message_id: UUID
    created_at: datetime
    sources: list[Source] = Field(default_factory=list)


class RetrievalOptions(BaseModel):
    """Per-chat overrides; omitted values inherit the backend configuration."""

    model_config = ConfigDict(extra="forbid")
    hybrid_search: bool | None = None
    hybrid_bm25_weight: float | None = Field(default=None, ge=0, le=1)
    query_rewrite: bool | None = None
    rag_min_score: float | None = Field(default=None, ge=0, le=1)
    rag_reranker: Literal["none", "bm25"] | None = None


class Conversation(BaseModel):
    """One independently configured, locally persisted conversation."""

    conversation_id: UUID
    title: str = "New chat"
    folder: str = Field(default="", max_length=80)
    automatic_title: bool = True
    created_at: datetime
    updated_at: datetime
    model: str = ""
    top_k: int = Field(default=5, ge=1, le=20)
    temperature: float = Field(default=0.2, ge=0, le=1)
    use_library: bool = False
    knowledge_base_ids: list[UUID] = Field(default_factory=list)
    document_ids: list[UUID] = Field(default_factory=list)
    messages: list[ConversationMessage] = Field(default_factory=list)
    status: Literal["active", "deleting"] = "active"
    revision: int = Field(default=0, ge=0)
    system_prompt: str = Field(default="", max_length=12000)
    response_language: str = Field(default="", max_length=80)
    retrieval: RetrievalOptions = Field(default_factory=RetrievalOptions)
    owner_id: UUID | None = None


class ConversationSummary(BaseModel):
    """Lightweight navigation data without loading messages into the browser."""

    conversation_id: UUID
    title: str
    folder: str = ""
    updated_at: datetime
    message_count: int
    document_count: int
    status: Literal["active", "deleting"]


class ConversationCreate(BaseModel):
    """Optional initial model, otherwise using the backend default."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    model: str = Field(default="", max_length=200)
    top_k: int | None = Field(default=None, ge=1, le=20)
    temperature: float | None = Field(default=None, ge=0, le=1)


class ConversationUpdate(BaseModel):
    """Validated partial edits to a conversation's title and preferences."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=120)
    folder: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    top_k: int | None = Field(default=None, ge=1, le=20)
    temperature: float | None = Field(default=None, ge=0, le=1)
    use_library: bool | None = None
    knowledge_base_ids: list[UUID] | None = None
    system_prompt: str | None = Field(default=None, max_length=12000)
    response_language: str | None = Field(default=None, max_length=80)
    retrieval: RetrievalOptions | None = None


class ConversationSend(BaseModel):
    """Idempotent submission of a question to one conversation."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    request_id: UUID
    message: str = Field(min_length=1, max_length=8000)


class ImportedMessage(HistoryMessage):
    """A message from the original session-only frontend."""

    content: str = Field(max_length=200000)
    sources: list[Source] = Field(default_factory=list, max_length=20)


class ConversationImport(ConversationCreate):
    """Idempotently preserve a pre-upgrade browser transcript."""

    conversation_id: UUID
    messages: list[ImportedMessage] = Field(min_length=1, max_length=1000)


class AssistantCreate(BaseModel):
    """A reusable configuration copied into chats when explicitly applied."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    system_prompt: str = Field(default="", max_length=12000)
    model: str = Field(default="", max_length=200)
    knowledge_base_ids: list[UUID] = Field(default_factory=list, max_length=100)
    temperature: float = Field(default=0.2, ge=0, le=1)
    top_k: int = Field(default=5, ge=1, le=20)
    retrieval: RetrievalOptions = Field(default_factory=RetrievalOptions)
    response_language: str = Field(default="", max_length=80)


class Assistant(AssistantCreate):
    owner_id: UUID | None = None
    profile_id: UUID
    created_at: datetime
    updated_at: datetime


class PromptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    content: str = Field(min_length=1, max_length=12000)


class PromptTemplate(PromptCreate):
    owner_id: UUID | None = None
    profile_id: UUID
    created_at: datetime
    updated_at: datetime


class ProfileApply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: UUID


class ConversationBranch(BaseModel):
    """Fork at a selected message or rerun a user turn in a new branch."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message_id: UUID | None = None
    mode: Literal["fork", "regenerate", "edit"] = "fork"
    content: str | None = Field(default=None, min_length=1, max_length=8000)
    model: str | None = Field(default=None, min_length=1, max_length=200)


class ModelCompare(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=8000)
    models: list[str] = Field(min_length=2, max_length=2)


class DocumentAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    document_ids: list[UUID] = Field(min_length=1, max_length=20)
    task: Literal["summarize", "compare", "extract"] = "summarize"
    output_format: Literal["markdown", "table", "json"] = "markdown"
    instructions: str = Field(default="", max_length=4000)
    model: str = Field(min_length=1, max_length=200)
    conversation_id: UUID | None = None
