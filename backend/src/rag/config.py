"""Validated environment configuration for the single-instance application."""

from pathlib import Path
from uuid import UUID

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Load configuration once during application startup."""

    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", str_strip_whitespace=True, hide_input_in_errors=True
    )

    ollama_base_url: AnyHttpUrl = AnyHttpUrl("http://localhost:11434")
    ollama_chat_model: str = ""
    ollama_embedding_model: str = Field(default="embeddinggemma:300m", min_length=1)
    ollama_timeout_seconds: float = Field(default=180, gt=0)
    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://localhost:6333")
    qdrant_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    qdrant_collection: str = Field(default="rag_documents", pattern=r"^[A-Za-z0-9_-]+$")
    rag_chunk_size: int = Field(default=600, ge=16, le=8192)
    rag_chunk_overlap: int = Field(default=80, ge=0)
    rag_top_k: int = Field(default=5, ge=1, le=20)
    rag_temperature: float = Field(default=0.2, ge=0, le=1)
    rag_context_tokens: int = Field(default=4096, ge=128, le=131072)
    rag_answer_tokens: int = Field(default=1024, ge=64, le=32768)
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    document_storage_path: Path = Path("data/documents")
    max_indexing_workers: int = Field(default=2, ge=1, le=16)
    parser_provider: str = Field(default="default", pattern=r"^(default|docling)$")
    ocr_enabled: bool = True
    ocr_languages: str = Field(default="eng+deu", pattern=r"^[A-Za-z0-9_+-]{1,100}$")
    ocr_timeout_seconds: float = Field(default=60, gt=0, le=600)
    ocr_max_pages: int = Field(default=200, ge=1, le=2000)
    ocr_max_pixels: int = Field(default=20000000, ge=1000000, le=50000000)
    tesseract_command: str = "tesseract"
    pdf_render_command: str = "pdftoppm"
    docling_url: AnyHttpUrl = AnyHttpUrl("http://docling:5001")
    docling_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    docling_timeout_seconds: float = Field(default=600, gt=0, le=3600)
    # RAG pipeline settings
    chunking_strategy: str = Field(
        default="fixed_size", pattern=r"^(fixed_size|recursive|section_based)$"
    )
    hybrid_search: bool = False
    hybrid_bm25_weight: float = Field(default=0.3, ge=0.0, le=1.0)
    query_rewrite: bool = False
    rag_min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    rag_reranker: str = Field(default="none", pattern=r"^(none|bm25)$")
    knowledge_service_enabled: bool = False
    auth_enabled: bool = False
    auth_admin_username: str = "admin"
    auth_admin_password: SecretStr = Field(default=SecretStr(""), repr=False)
    auth_session_hours: int = Field(default=12, ge=1, le=168)
    allow_local_mode_with_users: bool = False
    knowledge_service_token: SecretStr = Field(default=SecretStr(""), repr=False)
    knowledge_service_write_token: SecretStr = Field(default=SecretStr(""), repr=False)
    internal_api_token: SecretStr = Field(default=SecretStr(""), repr=False)
    knowledge_service_kb_ids: list[UUID] = Field(default_factory=list)
    knowledge_service_allowed_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "[::1]", "backend"]
    )

    @model_validator(mode="after")
    def validate_overlap(self) -> Settings:
        """Reject chunk configurations that cannot make progress."""
        if self.rag_chunk_overlap >= self.rag_chunk_size:
            raise ValueError("RAG_CHUNK_OVERLAP must be smaller than RAG_CHUNK_SIZE.")
        internal = self.internal_api_token.get_secret_value()
        if (
            self.auth_enabled
            and internal
            and (
                not 32 <= len(internal) <= 512
                or not internal.isascii()
                or any(char.isspace() for char in internal)
            )
        ):
            raise ValueError(
                "The optional operator token needs 32-512 ASCII characters without whitespace."
            )
        if self.knowledge_service_enabled:
            tokens = [
                self.internal_api_token.get_secret_value(),
                self.knowledge_service_token.get_secret_value(),
            ]
            write = self.knowledge_service_write_token.get_secret_value()
            if write:
                tokens.append(write)
            if any(
                not 32 <= len(token) <= 512
                or not token.isascii()
                or any(char.isspace() for char in token)
                for token in tokens
            ):
                raise ValueError(
                    "Knowledge service tokens must contain at least 32 characters without whitespace."
                )
            if len(tokens) != len(set(tokens)):
                raise ValueError("Internal, read and write tokens must be different.")
            if not self.knowledge_service_allowed_hosts or any(
                not host
                or any(char.isspace() or char in "/*?#@" for char in host)
                or (":" in host and host not in {"::1", "[::1]"})
                for host in self.knowledge_service_allowed_hosts
            ):
                raise ValueError(
                    "Configure explicit knowledge-service hostnames without wildcards, schemes or ports."
                )
        return self
