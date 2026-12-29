"""Tests for the enhanced RAG pipeline: chunking, BM25, dedup and query rewriting."""

import sys
from pathlib import Path
from uuid import uuid4

import pytest

# Add repo root to path so eval/ is importable
sys.path.insert(0, str(Path(__file__).parents[2]))

from rag.ingestion.chunker import ChunkingStrategy, chunk_pages
from rag.models import PageContent, Source
from rag.retrieval.reranker import apply_min_score, bm25_rerank, deduplicate_sources
from tests.conftest import Harness

# ── Chunking strategy tests ───────────────────────────────────────────────────


def _page(text: str, section: str | None = None) -> PageContent:
    return PageContent(text=text, section=section)


@pytest.mark.parametrize("strategy", ["fixed_size", "recursive", "section_based"])
def test_chunking_strategy_produces_non_empty_chunks(strategy: ChunkingStrategy) -> None:
    pages = [_page("The release is on Friday. Alice manages it. The deadline is at 18:00 UTC.")]
    chunks = chunk_pages(pages, chunk_size=12, overlap=2, strategy=strategy)
    assert chunks
    assert all(c.text.strip() for c in chunks)
    assert all(c.token_count > 0 for c in chunks)


def test_fixed_size_respects_chunk_size() -> None:
    long_text = " ".join(["word"] * 200)
    chunks = chunk_pages([_page(long_text)], chunk_size=20, overlap=4, strategy="fixed_size")
    assert all(c.token_count <= 24 for c in chunks), "chunks should not greatly exceed chunk_size"


def test_section_based_keeps_short_section_intact() -> None:
    pages = [
        _page("Introduction text", section="Intro"),
        _page("More introduction", section="Intro"),
        _page("Body content here with more words", section="Body"),
    ]
    chunks = chunk_pages(pages, chunk_size=50, overlap=5, strategy="section_based")
    sections = [c.section for c in chunks]
    assert "Intro" in sections
    assert "Body" in sections


def test_recursive_overlap_carries_context() -> None:
    pages = [_page("First sentence. Second sentence. Third sentence.")]
    chunks = chunk_pages(pages, chunk_size=4, overlap=2, strategy="recursive")
    assert len(chunks) >= 2


def test_invalid_overlap_raises() -> None:
    with pytest.raises(ValueError):
        chunk_pages([_page("text")], chunk_size=10, overlap=10)


# ── BM25 reranker tests ───────────────────────────────────────────────────────


def _source(text: str, score: float = 0.9) -> Source:
    return Source(
        source_id=0,
        chunk_id=str(uuid4()),
        document_id=uuid4(),
        filename="test.txt",
        chunk_index=0,
        score=score,
        embedding_model="test",
        text=text,
    )


def test_bm25_rerank_prioritises_keyword_match() -> None:
    # Dense scores deliberately equal; BM25 (via RRF) should distinguish on keywords.
    sources = [
        _source("Jupiter is the largest planet in the solar system.", score=0.9),
        _source("The release is scheduled for Friday evening. Alice manages it.", score=0.9),
        _source("Project Orion launches on Friday. The deadline is 18:00 UTC.", score=0.9),
    ]
    # Use bm25_weight=1.0 so only BM25 determines the ranking.
    reranked = bm25_rerank("When is the release on Friday?", sources, bm25_weight=1.0)
    assert reranked[0].text != sources[0].text, "unrelated planet document should not rank first"


def test_bm25_rerank_returns_same_count() -> None:
    sources = [_source(f"document {i}") for i in range(5)]
    reranked = bm25_rerank("document query", sources)
    assert len(reranked) == len(sources)


def test_bm25_rerank_empty_input() -> None:
    assert bm25_rerank("query", []) == []


def test_apply_min_score_filters_low_scores() -> None:
    sources = [_source("hi", score=0.9), _source("low", score=0.3), _source("mid", score=0.6)]
    filtered = apply_min_score(sources, min_score=0.5)
    assert len(filtered) == 2
    assert all(s.score >= 0.5 for s in filtered)


def test_apply_min_score_zero_returns_all() -> None:
    sources = [_source("x", score=0.1)]
    assert apply_min_score(sources, min_score=0.0) == sources


def test_deduplicate_removes_near_identical_chunks() -> None:
    text = "The release is on Friday and Alice manages it for Project Orion."
    sources = [_source(text), _source(text + " Extra sentence."), _source("Completely different.")]
    deduped = deduplicate_sources(sources, overlap_threshold=0.8)
    assert len(deduped) == 2
    assert any("Completely different" in s.text for s in deduped)


def test_deduplicate_keeps_all_distinct_chunks() -> None:
    sources = [_source("Apple"), _source("Banana"), _source("Cherry")]
    assert len(deduplicate_sources(sources)) == 3


# ── Retrieval quality via API ─────────────────────────────────────────────────


def test_min_score_config_zero_returns_all_results(harness: Harness) -> None:
    """With min_score=0 (default) all results come through."""
    harness.client.post(
        "/api/v1/documents",
        files={"file": ("release.txt", b"The release is on Friday.", "text/plain")},
    )
    result = harness.client.post("/api/v1/search", json={"query": "Friday", "top_k": 5})
    assert result.status_code == 200
    assert len(result.json()) > 0


# ── Evaluation metrics tests ─────────────────────────────────────────────────


def test_precision_at_k() -> None:
    from eval.metrics import precision_at_k

    assert precision_at_k(["a", "b", "c"], ["a", "c"]) == pytest.approx(2 / 3)
    assert precision_at_k([], ["a"]) == 0.0


def test_recall_at_k() -> None:
    from eval.metrics import recall_at_k

    assert recall_at_k(["a", "c"], ["a", "b", "c"]) == pytest.approx(2 / 3)
    assert recall_at_k(["a"], []) == 1.0


def test_mrr() -> None:
    from eval.metrics import reciprocal_rank

    assert reciprocal_rank(["x", "a", "b"], ["a"]) == pytest.approx(1 / 2)
    assert reciprocal_rank(["a"], ["a"]) == pytest.approx(1.0)
    assert reciprocal_rank(["x"], ["a"]) == 0.0


def test_answer_contains_terms() -> None:
    from eval.metrics import answer_contains_terms

    result = answer_contains_terms("The release happens on Friday at 18:00.", ["Friday", "Alice"])
    assert result["Friday"] is True
    assert result["Alice"] is False


def test_aggregate_metrics() -> None:
    from eval.metrics import aggregate_metrics

    results = [
        {
            "precision": 1.0,
            "recall": 0.5,
            "reciprocal_rank": 1.0,
            "hit_rate": 1.0,
            "term_hit_rate": 0.8,
            "latency_ms": 100,
        },
        {
            "precision": 0.5,
            "recall": 1.0,
            "reciprocal_rank": 0.5,
            "hit_rate": 1.0,
            "term_hit_rate": 0.6,
            "latency_ms": 200,
        },
    ]
    agg = aggregate_metrics(results)
    assert agg["precision"] == pytest.approx(0.75)
    assert agg["recall"] == pytest.approx(0.75)
    assert agg["latency_ms"] == pytest.approx(150)
