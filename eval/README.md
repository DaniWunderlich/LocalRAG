# Retrieval and answer evaluation

## Current comparison: 2026-12-29

The [complete report](reports/2026-12-29-roadmap-comparison.json) contains
63 real responses: three variants, 12 synthetic documents and 21 questions
(18 answerable, three unsupported). The corpus includes English and German,
CSV, a long document, exact codes, conflicting historical/current dates,
multi-document questions and absent information. No user documents are used.

Models were already installed in local Ollama; no models were downloaded:

| Role | Model | Digest |
|---|---|---|
| Embedding | qwen3-embedding:0.6b | ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d |
| Chat | granite3.3:8b | fd429f23b90980ed1bef53b990894e7b0199331f6ae90c5650240a7d5b70f1f7 |

Both digests were checked after the run. Chunk size was 100 tokens, overlap 15,
top-k 5, answer budget 256 tokens and temperature 0. The report retains model
metadata, configuration, per-question sources, raw answers and review annotations.

| Variant | Precision@5 | Document recall@5 | MRR | Retrieval mean ms | Generation mean ms | Request failures |
|---|---:|---:|---:|---:|---:|---:|
| Dense, fixed | 0.3093 | 1.0000 | 0.8889 | 193.8 | 5713.7 | 0 |
| Hybrid, fixed | 0.2778 | 1.0000 | 0.9444 | 195.1 | 5576.4 | 0 |
| Hybrid, recursive | 0.3333 | 1.0000 | 1.0000 | 190.2 | 5457.0 | 0 |

Precision counts relevant returned **chunks**, divided by the number returned
(up to five; some dense cases return three or four after context budgeting);
repeated chunks from a relevant document count as relevant. Recall counts
unique expected documents found among those five chunks. MRR uses the position
of the first relevant chunk. These metrics average only answerable questions;
unsupported cases have undefined recall and are reviewed for abstention instead.
Latencies average all 21 cases per variant on this machine, without statistical
confidence intervals. Timings are observations, not throughput guarantees.

Codex reviewed every answer against the synthetic facts and returned context;
there was no independent human review. All answerable factual responses were
supported, and all nine unsupported responses abstained. Citation formatting
passed for 16/18 dense-fixed, 16/18 hybrid-fixed and 14/18 hybrid-recursive
answers. Some responses used bare or unbracketed references. The dense-fixed
multi-document answer also cited an unrelated Aurora excerpt alongside the valid
staging excerpt. German ownership questions received English answers in all
variants. These are recorded model-quality warnings, not perfect citation or
language compliance. Automated expected-term coverage is only a proxy.

The hybrid fixed variant improves first-hit rank but reduces precision. The
recursive variant performs best on this small corpus, which does not establish
an advantage for other corpora or models. Dense retrieval remains the default;
no automatic configuration switch follows from this report.

## Reproduce with isolated storage

Start a disposable Qdrant without application volumes. Use only already installed
Ollama models. From the repository root in PowerShell:

```powershell
docker run -d --rm --name localrag-eval-qdrant -p 127.0.0.1:16333:6333 qdrant/qdrant:v1.20.0
uv run --project backend --frozen python -m eval.compare --qdrant-url http://127.0.0.1:16333 --ollama-url http://localhost:11434 --embedding-model qwen3-embedding:0.6b --chat-model granite3.3:8b --output .tmp/evaluation-new.json
docker stop localrag-eval-qdrant
```

Wait for the disposable Qdrant to answer `/readyz` before starting the evaluator.
`eval.compare` uses temporary document storage and random Qdrant collection names,
disables account/service authentication for its in-process fixture, and removes
its collections in a `finally` block. It refuses to overwrite an existing report.
Keep the endpoint disposable even with these safeguards. The API client and model
providers must be reachable; failures remain in the report. Model prose needs
review against actual sources; never interpret term matching as factual grading.

For native Windows, `uv` must be installed and backend dependencies synchronized.
Run the command from the repository root so the `eval` module is importable. Routine
CI uses synthetic providers and never runs local-model downloads or generation.
A CPU run may take several minutes; stop the disposable container after failures.

## Earlier smoke baseline


The 16 questions in `questions.json` refer to the four artificial documents
created by `scripts/acceptance.py initialise`. They cover exact facts,
paraphrases, technical names, two-document questions and unsupported questions.
Use an isolated acceptance stack; these documents contain no private information.

After initialising the acceptance corpus, copy the questions into its backend:

```powershell
docker compose --env-file .env -f deploy/compose.yaml -p localrag-acceptance cp eval/questions.json backend:/tmp/questions.json
Get-Content -Raw scripts/evaluate.py | docker compose --env-file .env -f deploy/compose.yaml -p localrag-acceptance exec -T backend python - --questions /tmp/questions.json
```

Add `--model granite3.3:8b` to collect answers for human review. The script
does not automatically grade model prose. Record the embedding model, digest,
chat model, configuration and test date alongside each saved report.

For each answer, check that the relevant excerpts were retrieved, source IDs
refer to the supplied excerpts, every factual statement is supported and
unsupported questions produce an explicit acknowledgement of missing evidence.
The expected terms are reviewer aids rather than exact answer strings.

The [2026-11-10 baseline](baseline-2026-11-10.json) records a live run with
`qwen3-embedding:4b` and `granite3.3:8b`, including both model digests.
All 14 answerable retrieval cases found the expected documents, and both
unsupported questions produced appropriate abstentions. Manual review found
grounded answers and correct source mapping. One answer used a plain
`Source 1` reference rather than the requested bracketed citation format.

A high retrieval score on four short documents is a smoke baseline. It does
not establish performance on long, multilingual or ambiguous real documents.
Dense retrieval still returns the nearest excerpts for unsupported questions;
abstention must therefore be checked separately during answer review.
