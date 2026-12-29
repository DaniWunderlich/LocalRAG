"""Evaluation keeps failed cases and separates answerability from retrieval scores."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from eval.metrics import aggregate_metrics, recall_at_k


def test_undefined_metrics_do_not_inflate_answerable_recall():
    assert recall_at_k(["one", "one"], ["one", "one", "two"]) == 0.5
    result = aggregate_metrics(
        [
            {"recall": 0.5, "latency_ms": 10},
            {"recall": None, "latency_ms": 30},
            {"recall": 0, "latency_ms": 20},
        ]
    )
    assert result["recall"] == 0.25 and result["latency_ms"] == 20


def test_legacy_evaluation_retains_failures_and_generates_unsupported_answers():
    path = Path(__file__).parents[2] / "eval" / "evaluate.py"
    if not path.exists():
        path = Path("/eval/evaluate.py")
    spec = importlib.util.spec_from_file_location("legacy_evaluation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    def search(question, k):
        if question == "fails":
            raise module.BackendError("unavailable")
        return []

    client = SimpleNamespace(
        search=search,
        chat=lambda *args: calls.append(args) or {"answer": "No evidence", "sources": []},
    )
    rows = module.run_eval(
        client,
        [
            dict(id="failed", question="fails", expected_documents=["one"]),
            dict(id="unsupported", question="unknown", expected_documents=[], answerable=False),
        ],
        5,
        "local:test",
        {},
    )
    assert len(rows) == 2 and rows[0]["error"] == "retrieval_failed"
    assert rows[1]["recall"] is None and len(calls) == 1
