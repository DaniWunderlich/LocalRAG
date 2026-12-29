"""Independent retrieval and exact, budgeted source context assembly."""

import asyncio
import json
import logging
from time import perf_counter
from uuid import UUID

from rag.config import Settings
from rag.errors import AppError
from rag.ingestion.chunker import count_tokens
from rag.models import HistoryMessage, Source
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.retrieval.reranker import (
    apply_min_score,
    bm25_rerank,
    deduplicate_sources,
    fuse_ranks,
    sparse_search,
)
from rag.storage.documents import DocumentRegistry

logger = logging.getLogger(__name__)


async def retrieve_chunks(
    query: str,
    top_k: int,
    ollama: OllamaClient,
    qdrant: QdrantProvider,
    registry: DocumentRegistry,
    settings: Settings,
    document_ids: set[UUID] | None = None,
    history: list[HistoryMessage] | None = None,
) -> list[Source]:
    """Embed a question and search only successfully indexed document IDs.

    When document_ids is None, all indexed library documents are searched.
    Pass an explicit set (possibly empty) to restrict to private attachments
    or a KB-resolved subset; an empty set returns no results.

    When settings.query_rewrite is True, follow-up questions are reformulated
    into standalone queries using the conversation history.
    When settings.hybrid_search is True, an independent BM25 search over the
    authorized corpus is combined with dense candidates using weighted RRF.
    """
    started = perf_counter()

    # 1 ── Optionally rewrite the query for follow-up questions
    effective_query = query
    if settings.query_rewrite and history:
        from rag.retrieval.query_rewriter import rewrite_query  # noqa: PLC0415

        effective_query = await rewrite_query(query, history, settings.ollama_chat_model, ollama)

    if document_ids is not None:
        ids = [
            meta.document_id
            for meta in registry.list()
            if meta.status == "indexed" and meta.document_id in document_ids
        ]
    else:
        ids = [
            meta.document_id
            for meta in registry.list()
            if meta.status == "indexed" and meta.in_library
        ]
    if not ids:
        return []

    info = await ollama.model_info(settings.ollama_embedding_model, "embedding")
    vectors = await ollama.embed(info.name, [effective_query])
    if not await qdrant.ensure_collection(info, len(vectors[0]), create=False):
        raise AppError(
            "The document index is missing. Rebuild it from the original documents.",
            409,
            "index_missing",
        )

    # 2 ── Dense retrieval (wider candidate set when hybrid search is enabled)
    candidate_k = top_k * 3 if settings.hybrid_search else top_k
    sources = await qdrant.search(vectors[0], candidate_k, info, ids)

    current = await ollama.model_info(settings.ollama_embedding_model, "embedding")
    if current.digest != info.digest:
        raise AppError(
            "The embedding model changed during retrieval. Retry the request.",
            409,
            "embedding_mismatch",
        )

    # 3 ── Apply minimum relevance score threshold
    sources = apply_min_score(sources, settings.rag_min_score)

    # 4 ── Hybrid reranking with BM25 + RRF
    if settings.hybrid_search:
        corpus = await qdrant.lexical_corpus(ids)
        sparse = await asyncio.to_thread(sparse_search, effective_query, corpus, candidate_k)
        sources = fuse_ranks(sources, sparse, settings.hybrid_bm25_weight)

    # 5 ── BM25-only reranker (without density hybrid)
    if settings.rag_reranker == "bm25" and sources:
        sources = bm25_rerank(effective_query, sources, bm25_weight=1.0)

    # 6 ── Deduplicate overlapping chunks
    sources = deduplicate_sources(sources)

    # 7 ── Trim to requested top_k
    sources = sources[:top_k]

    logger.info(
        "retrieval_completed",
        extra={
            "duration_ms": round((perf_counter() - started) * 1000),
            "result_count": len(sources),
            "hybrid": settings.hybrid_search,
            "reranker": settings.rag_reranker,
        },
    )
    return sources


def assemble_context(chunks: list[Source], token_budget: int) -> tuple[str, list[Source]]:
    """Fit complete excerpts and their labels, retaining only sources actually sent."""
    blocks: list[str] = []
    sources: list[Source] = []
    for chunk in chunks:
        source = chunk.model_copy(update={"source_id": len(sources) + 1})
        block = json.dumps(
            {
                "label": f"Source {source.source_id}",
                "filename": source.filename,
                "page": source.page,
                "section": source.section,
                "chunk_id": source.chunk_id,
                "text": source.text,
            },
            ensure_ascii=False,
        )
        candidate = "\n".join([*blocks, block])
        if count_tokens(candidate) <= token_budget:
            blocks.append(block)
            sources.append(source)
    return "\n".join(blocks), sources
