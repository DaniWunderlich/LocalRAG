"""Actual local-model comparisons in fresh collections; never touch an app volume."""

import argparse
import json
import re
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from fastapi.testclient import TestClient

from eval.corpus import corpus
from eval.metrics import answer_contains_terms, precision_at_k, recall_at_k, reciprocal_rank
from rag.config import Settings
from rag.main import create_app
from rag.providers.ollama import OllamaClient
from rag.providers.qdrant import QdrantProvider
from rag.services import Services
from rag.storage.documents import DocumentRegistry

VARIANTS = [
    ("dense-fixed", dict(hybrid_search=False, chunking_strategy="fixed_size")),
    ("hybrid-fixed", dict(hybrid_search=True, chunking_strategy="fixed_size")),
    ("hybrid-recursive", dict(hybrid_search=True, chunking_strategy="recursive")),
]


def evaluate(args):
    documents, questions = corpus()
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "corpus": "synthetic-bilingual-v2",
        "document_count": len(documents),
        "question_count": len(questions),
        "notes": "Real installed local models. Term coverage and abstention detection are proxies, not factual-quality grades. No user volume is accessed.",
        "variants": [],
    }
    for name, options in VARIANTS:
        with tempfile.TemporaryDirectory(prefix="localrag-evaluation-") as temporary:
            settings = Settings(
                _env_file=None,
                auth_enabled=False,
                knowledge_service_enabled=False,
                document_storage_path=Path(temporary),
                qdrant_url=args.qdrant_url,
                qdrant_collection="evaluation_" + uuid4().hex,
                ollama_base_url=args.ollama_url,
                ollama_chat_model=args.chat_model,
                ollama_embedding_model=args.embedding_model,
                ollama_timeout_seconds=600,
                rag_chunk_size=100,
                rag_chunk_overlap=15,
                rag_answer_tokens=256,
                rag_temperature=0,
                **options,
            )
            provider = QdrantProvider(args.qdrant_url, settings.qdrant_collection)
            ollama = OllamaClient(args.ollama_url, 600)
            services = Services(settings, DocumentRegistry(Path(temporary)), ollama, provider)
            with TestClient(create_app(services=services)) as client:
                identities = {
                    "embedding": asdict(
                        client.portal.call(ollama.model_info, args.embedding_model, "embedding")
                    ),
                    "chat": asdict(
                        client.portal.call(ollama.model_info, args.chat_model, "completion")
                    ),
                }
                variant = {
                    "name": name,
                    "models": identities,
                    "configuration": {
                        **options,
                        "top_k": 5,
                        "chunk_size": 100,
                        "chunk_overlap": 15,
                        "bm25_weight": settings.hybrid_bm25_weight,
                    },
                    "results": [],
                }
                try:
                    for filename, text in documents.items():
                        response = client.post(
                            "/api/v1/documents",
                            files={
                                "file": (
                                    filename,
                                    text.encode(),
                                    "text/csv" if filename.endswith(".csv") else "text/markdown",
                                )
                            },
                        )
                        if response.status_code != 201 or response.json()["status"] != "indexed":
                            raise RuntimeError("The isolated evaluation corpus failed to index.")
                    for question in questions:
                        row = dict(question)
                        begin = perf_counter()
                        response = client.post(
                            "/api/v1/search",
                            json={"query": question["question"], "top_k": question["top_k"]},
                        )
                        row["retrieval_ms"] = (perf_counter() - begin) * 1000
                        if response.is_error:
                            row.update(
                                error="retrieval_failed", retrieval_status=response.status_code
                            )
                        else:
                            sources = response.json()
                            names = list(dict.fromkeys(source["filename"] for source in sources))
                            row.update(retrieved_documents=names, sources=sources)
                            ranked = [source["filename"] for source in sources]
                            if question["answerable"]:
                                row.update(
                                    precision=precision_at_k(
                                        ranked, question["expected_documents"]
                                    ),
                                    recall=recall_at_k(ranked, question["expected_documents"]),
                                    reciprocal_rank=reciprocal_rank(
                                        ranked, question["expected_documents"]
                                    ),
                                )
                            begin = perf_counter()
                            answer = client.post(
                                "/api/v1/chat",
                                json={
                                    "message": question["question"],
                                    "model": args.chat_model,
                                    "top_k": question["top_k"],
                                    "temperature": 0,
                                },
                            )
                            row["generation_ms"] = (perf_counter() - begin) * 1000
                            if answer.is_error:
                                row.update(
                                    error="generation_failed", generation_status=answer.status_code
                                )
                            else:
                                payload = answer.json()
                                row.update(
                                    response=payload,
                                    term_coverage=answer_contains_terms(
                                        payload["answer"], question["expected_terms"]
                                    ),
                                    review="pending",
                                )
                                labels = [
                                    int(value)
                                    for value in re.findall(r"\[Source (\d+)\]", payload["answer"])
                                ]
                                row["citation_ids_valid"] = all(
                                    1 <= label <= len(payload["sources"]) for label in labels
                                )
                                row["has_citations"] = bool(labels)
                        variant["results"].append(row)
                        print(
                            name,
                            question["id"],
                            row.get("recall"),
                            row.get("error", "ok"),
                            flush=True,
                        )
                        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
                        Path(args.output).write_text(
                            json.dumps(
                                report | {"variants": report["variants"] + [variant]},
                                indent=2,
                                ensure_ascii=False,
                            ),
                            encoding="utf-8",
                        )
                    scored = [row for row in variant["results"] if row["answerable"]]
                    variant["aggregate"] = {
                        key: sum(row.get(key, 0) for row in scored) / len(scored)
                        for key in ("precision", "recall", "reciprocal_rank")
                    }
                    variant["aggregate"]["failures"] = sum(
                        "error" in row for row in variant["results"]
                    )
                    variant["aggregate"]["retrieval_ms"] = sum(
                        row["retrieval_ms"] for row in variant["results"]
                    ) / len(questions)
                    variant["aggregate"]["generation_ms"] = sum(
                        row.get("generation_ms", 0) for row in variant["results"]
                    ) / len(questions)
                    report["variants"].append(variant)
                finally:
                    client.portal.call(
                        provider.client.delete_collection, settings.qdrant_collection
                    )
        Path(args.output).write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--qdrant-url", required=True, help="Use only a disposable evaluation Qdrant instance"
    )
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--embedding-model", required=True)
    parser.add_argument("--chat-model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new report path; existing evaluation evidence is preserved.")
    evaluate(args)


if __name__ == "__main__":
    main()
