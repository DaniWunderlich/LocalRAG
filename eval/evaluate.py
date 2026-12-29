#!/usr/bin/env python3
"""Offline evaluation script for the LocalRAG retrieval and generation pipeline.

Usage
-----
Requires a running LocalRAG backend at BACKEND_URL (default: http://localhost:8000).

    python eval/evaluate.py \\
        --questions eval/questions.json \\
        --docs-dir  eval/docs/ \\
        [--output   eval/results-<timestamp>.json] \\
        [--top-k    5] \\
        [--chat-model granite3.3:8b]

The script:
1. Uploads all documents from --docs-dir to the backend library.
2. For each question in --questions, runs a search and (optionally) a chat request.
3. Computes Precision@K, Recall@K, MRR, Hit Rate, term coverage and latencies.
4. Writes a JSON report and prints a summary table.

Output format
-------------
{
  "settings": { ... },
  "results": [ { "id": ..., "precision": ..., ... } ],
  "aggregate": { "precision": ..., "recall": ..., "mrr": ..., ... },
  "baseline_delta": { ... }   # only when --baseline is provided
}
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from eval.client import BackendClient, BackendError  # noqa: E402
from eval.metrics import (  # noqa: E402
    aggregate_metrics,
    answer_contains_terms,
    hit_rate,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)


def upload_docs(client: BackendClient, docs_dir: Path) -> dict[str, str]:
    """Upload all files and return filename → document_id mapping."""
    import mimetypes

    mapping: dict[str, str] = {}
    existing = {d["filename"]: d["document_id"] for d in client.documents()}
    for path in sorted(docs_dir.iterdir()):
        if path.is_file():
            if path.name in existing:
                mapping[path.name] = existing[path.name]
                continue
            ct = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            try:
                meta = client.upload(path.name, path.read_bytes(), ct)
                mapping[path.name] = meta["document_id"]
                print(f"  Uploaded: {path.name}")
            except BackendError as exc:
                print(f"  SKIP {path.name}: {exc}")
    return mapping


def wait_for_indexed(client: BackendClient, timeout: int = 60) -> None:
    """Wait until all documents leave the queued/processing state."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        docs = client.documents()
        pending = sum(1 for d in docs if d["status"] in {"queued", "processing"})
        if pending == 0:
            return
        print(f"  Waiting for {pending} document(s) to finish indexing…")
        time.sleep(2)
    raise BackendError("Evaluation indexing timed out; results would be incomplete.")


def run_eval(
    client: BackendClient,
    questions: list[dict],
    top_k: int,
    chat_model: str | None,
    doc_mapping: dict[str, str],
) -> list[dict]:
    """Evaluate each question and return per-question result dicts."""
    results = []
    for q in questions:
        q_id = q["id"]
        question = q["question"]
        expected_docs = q.get("expected_documents", [])
        expected_terms = q.get("expected_terms", [])
        answerable = q.get("answerable", True)
        k = q.get("top_k", top_k)

        # ── Retrieval ──────────────────────────────────────────────────────
        t0 = time.perf_counter()
        try:
            sources = client.search(question, k)
            retrieval_ms = (time.perf_counter() - t0) * 1000
        except BackendError as exc:
            print(f"  [{q_id}] retrieval FAILED: {exc}")
            results.append(
                {
                    "id": q_id,
                    "question": question,
                    "answerable": answerable,
                    "error": "retrieval_failed",
                    "precision": 0 if answerable else None,
                    "recall": 0 if answerable else None,
                    "reciprocal_rank": 0 if answerable else None,
                    "hit_rate": 0 if answerable else None,
                    "latency_ms": (time.perf_counter() - t0) * 1000,
                }
            )
            continue

        retrieved_names = [s["filename"] for s in sources]
        prec = precision_at_k(retrieved_names, expected_docs)
        rec = recall_at_k(retrieved_names, expected_docs)
        rr = reciprocal_rank(retrieved_names, expected_docs)
        hr = hit_rate(retrieved_names, expected_docs)

        # ── Generation (optional) ──────────────────────────────────────────
        answer = ""
        generation_ms = 0.0
        term_coverage: dict[str, bool] = {}
        generation_error = None
        if chat_model:
            try:
                t1 = time.perf_counter()
                resp = client.chat(question, chat_model, k, 0.0)
                generation_ms = (time.perf_counter() - t1) * 1000
                answer = resp.get("answer", "")
                term_coverage = answer_contains_terms(answer, expected_terms)
            except BackendError as exc:
                print(f"  [{q_id}] generation FAILED: {exc}")
                generation_error = "generation_failed"

        term_hit = (
            sum(term_coverage.values()) / max(len(term_coverage), 1) if term_coverage else 0.0
        )
        result = {
            "id": q_id,
            "question": question,
            "answerable": answerable,
            "error": generation_error,
            "expected_docs": expected_docs,
            "retrieved_docs": retrieved_names,
            "precision": prec if answerable else None,
            "recall": rec if answerable else None,
            "reciprocal_rank": rr if answerable else None,
            "hit_rate": float(hr) if answerable else None,
            "term_coverage": term_coverage,
            "term_hit_rate": term_hit if answerable and chat_model else None,
            "latency_ms": retrieval_ms,
            "generation_ms": generation_ms,
            "answer_excerpt": answer[:200] if answer else "",
        }
        results.append(result)
        status = "✓" if hr else "✗"
        print(
            f"  [{status}] {q_id}: P@K={prec:.2f}  R@K={rec:.2f}  RR={rr:.2f}"
            f"  terms={term_hit:.0%}  {retrieval_ms:.0f}ms"
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate LocalRAG retrieval and generation.")
    parser.add_argument("--questions", default="eval/questions.json")
    parser.add_argument("--docs-dir", default="eval/docs")
    parser.add_argument("--output", default="")
    parser.add_argument("--baseline", default="")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--chat-model", default="")
    parser.add_argument("--backend-url", default="http://localhost:8000")
    args = parser.parse_args()

    import os

    os.environ["BACKEND_URL"] = args.backend_url

    client = BackendClient()
    questions_path = Path(args.questions)
    questions = json.loads(questions_path.read_text(encoding="utf-8"))

    docs_dir = Path(args.docs_dir)
    print("Uploading documents…")
    doc_mapping = upload_docs(client, docs_dir) if docs_dir.exists() else {}
    wait_for_indexed(client)

    print(f"\nRunning {len(questions)} question(s)…")
    results = run_eval(client, questions, args.top_k, args.chat_model or None, doc_mapping)
    agg = aggregate_metrics(results)

    report: dict = {
        "timestamp": datetime.now(UTC).isoformat(),
        "settings": {
            "questions": args.questions,
            "docs_dir": args.docs_dir,
            "top_k": args.top_k,
            "chat_model": args.chat_model,
            "backend_url": args.backend_url,
        },
        "results": results,
        "aggregate": agg,
    }

    # Compare with baseline
    if args.baseline and Path(args.baseline).exists():
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        base_agg = baseline.get("aggregate", {})
        delta = {k: round(agg.get(k, 0) - base_agg.get(k, 0), 4) for k in agg}
        report["baseline_delta"] = delta

    output_path = args.output or f"eval/results-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.json"
    Path(output_path).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n── Aggregate ──────────────────────────")
    for metric, value in agg.items():
        print(f"  {metric:<20} {value:.4f}")
    if "baseline_delta" in report:
        print("\n── Delta vs baseline ──────────────────")
        for metric, delta in report["baseline_delta"].items():
            sign = "+" if delta >= 0 else ""
            print(f"  {metric:<20} {sign}{delta:.4f}")
    print(f"\nReport saved to: {output_path}")


if __name__ == "__main__":
    main()
