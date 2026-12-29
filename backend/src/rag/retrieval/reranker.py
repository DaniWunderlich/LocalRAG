"""BM25-based reranking and Reciprocal Rank Fusion for hybrid retrieval.

Dense vector search retrieves a broad candidate set.  BM25 re-scores
those candidates using term-based relevance, and the two rank lists are
merged with Reciprocal Rank Fusion (RRF).

References
----------
Cormack et al. (2009): "Reciprocal Rank Fusion outperforms Condorcet and
individual Rank Learning Methods." SIGIR '09.
"""

import re

from rank_bm25 import BM25Okapi

from rag.models import Source

_WORD = re.compile(r"\w+", re.UNICODE | re.IGNORECASE)


def _tokenise(text: str) -> list[str]:
    """Lower-case word tokenisation for BM25 corpus and query."""
    return [m.group().lower() for m in _WORD.finditer(text)]


def bm25_rerank(
    query: str,
    sources: list[Source],
    bm25_weight: float = 0.3,
    rrf_k: int = 60,
) -> list[Source]:
    """Re-rank retrieved sources using BM25 and merge with RRF.

    Args:
        query: The search query.
        sources: Dense-retrieval results sorted by descending similarity score.
        bm25_weight: Weight of BM25 ranks in RRF (0 = dense-only, 1 = BM25-only).
        rrf_k: Constant for RRF score computation (higher = smoother).

    Returns:
        Sources reordered by combined RRF score, highest first.
    """
    if not sources or not query.strip():
        return sources

    tokenised_corpus = [_tokenise(s.text) for s in sources]
    bm25 = BM25Okapi(tokenised_corpus)
    bm25_scores = bm25.get_scores(_tokenise(query))

    # Rank sources by BM25 score (descending)
    bm25_ranks = [0] * len(sources)
    for rank, idx in enumerate(
        sorted(range(len(sources)), key=lambda i: bm25_scores[i], reverse=True)
    ):
        bm25_ranks[idx] = rank

    # Dense ranks are already 0-based by position in the input list
    dense_ranks = list(range(len(sources)))

    # Reciprocal Rank Fusion
    dense_w = 1.0 - bm25_weight
    rrf_scores = [
        dense_w * (1.0 / (rrf_k + dense_ranks[i])) + bm25_weight * (1.0 / (rrf_k + bm25_ranks[i]))
        for i in range(len(sources))
    ]

    ranked = sorted(range(len(sources)), key=lambda i: rrf_scores[i], reverse=True)
    return [sources[i] for i in ranked]


def apply_min_score(sources: list[Source], min_score: float) -> list[Source]:
    """Remove sources whose similarity score falls below the threshold."""
    if min_score <= 0.0:
        return sources
    return [s for s in sources if s.score >= min_score]


def deduplicate_sources(sources: list[Source], overlap_threshold: float = 0.85) -> list[Source]:
    """Remove chunks that are near-duplicates of a higher-ranked chunk.

    Two chunks are considered duplicates when the shorter one is almost
    entirely contained in the longer one (character overlap / shorter length).
    """
    unique: list[Source] = []
    for candidate in sources:
        c_text = candidate.text.lower()
        is_dup = False
        for kept in unique:
            k_text = kept.text.lower()
            shorter, longer = (c_text, k_text) if len(c_text) <= len(k_text) else (k_text, c_text)
            if len(shorter) == 0:
                continue
            # Count shared character bigrams as a lightweight similarity measure
            shared = sum(1 for i in range(len(shorter) - 1) if shorter[i : i + 2] in longer)
            bigrams = max(len(shorter) - 1, 1)
            if shared / bigrams >= overlap_threshold:
                is_dup = True
                break
        if not is_dup:
            unique.append(candidate)
    return unique
