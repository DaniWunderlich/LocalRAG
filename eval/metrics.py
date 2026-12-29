"""Retrieval and generation evaluation metrics for reproducible pipeline comparison.

Metrics
-------
precision_at_k     Fraction of retrieved documents that are relevant.
recall_at_k        Fraction of relevant documents retrieved.
mrr                Mean Reciprocal Rank of the first relevant result.
hit_rate           Whether any relevant document was retrieved.
answer_contains    Whether the generated answer contains all expected terms.
"""

from __future__ import annotations

import re


def precision_at_k(retrieved: list[str], relevant: list[str]) -> float:
    """P@K: fraction of retrieved doc names that appear in the relevant set."""
    if not retrieved:
        return 0.0
    hit = sum(1 for doc in retrieved if doc in set(relevant))
    return hit / len(retrieved)


def recall_at_k(retrieved: list[str], relevant: list[str]) -> float:
    """R@K: fraction of relevant docs found in the retrieved set."""
    if not relevant:
        return 1.0
    expected = set(relevant)
    return len(expected.intersection(retrieved)) / len(expected)


def reciprocal_rank(retrieved: list[str], relevant: list[str]) -> float:
    """Reciprocal rank of the first relevant document in the retrieved list."""
    for i, doc in enumerate(retrieved, 1):
        if doc in set(relevant):
            return 1.0 / i
    return 0.0


def hit_rate(retrieved: list[str], relevant: list[str]) -> bool:
    """True when at least one relevant document was retrieved."""
    return any(doc in set(relevant) for doc in retrieved)


def answer_contains_terms(answer: str, expected_terms: list[str]) -> dict[str, bool]:
    """Check which expected terms appear (case-insensitive) in the answer."""
    answer_lower = answer.lower()
    return {
        term: re.search(re.escape(term.lower()), answer_lower) is not None
        for term in expected_terms
    }


def aggregate_metrics(results: list[dict]) -> dict[str, float]:
    """Compute mean metrics across all evaluation results.

    Each result dict must have keys:
      precision, recall, reciprocal_rank, hit_rate, term_hit_rate, latency_ms
    """
    if not results:
        return {}
    keys = ["precision", "recall", "reciprocal_rank", "hit_rate", "term_hit_rate", "latency_ms"]
    values = {key: [row[key] for row in results if row.get(key) is not None] for key in keys}
    return {key: sum(items) / len(items) for key, items in values.items() if items}
