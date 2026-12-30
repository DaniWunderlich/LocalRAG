# Changelog

## Unreleased

### UI language and guidance

- Keep the chat-model dropdown anchored to its field in the settings dialog,
  including short/scrolled windows and high-density displays.
- Complete German library/source labels, status messages and selectable options;
  language switching retains user content and the original API option values.
- Place the clear-chat-view icon beside settings and library controls in the
  composer, retaining saved conversations and drafts.
- Explain every library accordion at the top of its expanded content and in a
  hover tooltip when collapsed, with accessible descriptions.
- Explain Light/Dark/System appearance and add consistent temperature guidance
  to new-chat defaults, chat settings and assistant profiles. Low temperature
  reduces variation; it does not guarantee factual accuracy.

### Roadmap completion — remaining requirements from slices 2–5

- Editable document tags and KB assignments, metadata and source filters,
  library statistics, persisted parser/model provenance and protected originals.
- Bounded local Tesseract/Poppler OCR, optional offline Docling HTTP integration,
  cached parsed previews and cancellable background indexing for private attachments.
- Independent authorized-corpus BM25 search combined with dense retrieval using
  weighted RRF; scores retain their dense/BM25 meaning and request overrides stay local.
- Editable source settings and history; immutable replacements preserve shared
  references, manual KB assignments, chat evidence and the last successful version.
- Reproducible 12-document, 21-question comparison with installed local models,
  three retrieval variants, raw answers, measurements and explicit review limitations.
- Synthetic browser/account/recovery coverage and non-root, network-isolated
  container tests with real OCR. No automatic model downloads or AI opt-in.

### Slice 8 — Private server and recovery

- Optional accounts with Argon2id passwords, revocable browser/API credentials,
  administrator account management and personal preferences in SQLite.
- Per-user ownership across REST, MCP and Gradio; named read-only KB sharing,
  per-user deduplication and administrator-assigned source directories.
- Restartable ownership migration with original JSON backups and a guard against
  silently disabling authentication on an existing multi-user installation.
- Offline backups with originals, chats, profiles, accounts, safe configuration
  and Qdrant snapshots; validated restores into fresh targets, session revocation,
  paused sources and an explicit original-file rebuild mode.
- Exclusive writer/maintenance locks, configurable Compose resource limits and
  external Qdrant access, with bilingual server, proxy and update runbooks.

### Slice 7 — Knowledge service

- Opt-in REST v1 integration API for explicitly shared KBs: discovery, paginated
  documents/content, scoped retrieval, grounded answers and persistent job status.
- A standard MCP Streamable HTTP endpoint with six read-only tools, using the
  official Python SDK (locked to 2.4.1). Current and legacy clients are supported.
- Independent operator, read and optional indexing-write tokens; enabling the
  service also protects legacy management endpoints. Gradio sends its operator
  token server-side for normal, streaming and export requests.
- Deny-by-default KB sharing, private-attachment isolation, host/origin validation,
  scope rechecks and safe error handling. Explicit REST reindex requests reuse the
  background queue; MCP exposes no writing tools.
- Localhost-only Compose publication override, `.env.example` settings and English/
  German integration guides. No user login, multi-user permissions or automatic
  model downloads. Existing installations remain in local mode unless enabled.

### Added

- Slice 6: persistent assistant profiles and reusable prompt templates with local
  CRUD APIs and a bilingual **Assistants & tools** tab. Applying a profile copies
  its settings into a chat; profiles remain independent of saved transcripts.
- Per-chat system prompt, response language and retrieval/reranking overrides in
  both blocking and streamed generation, within the existing context budget.
- Full-text saved-chat search, Markdown/JSON exports with source snapshots,
  message branching, user-message editing and answer regeneration in new branches.
  Original histories and attachment references are retained on model errors.
- Comparison of two installed local models without changing the transcript.
- Explicit document summaries, comparisons and structured extraction from library
  documents or current-chat attachments. Analysis rejects oversized selections
  instead of silently omitting chunks; JSON fields and citations are validated.

### Changed

- Streaming saves check the conversation revision and reject intervening changes
  instead of adding an answer based on stale settings or history.
- Existing chats load with compatible defaults. Assistant and prompt records use
  the existing document volume; include their directories in backups. No new
  dependencies, environment variables, model downloads or reindexing required.

## v0.8.0 — 2026-12-29

### Added

- **Document Sources** – watch local directories and sync them automatically into the library.

  - `POST /api/v1/sources` – create a source pointing to a local directory (path is validated on the server).
  - `GET / PATCH / DELETE /api/v1/sources/{id}` – manage sources.
  - `POST /api/v1/sources/{id}/sync` – manually trigger a synchronisation; returns the event summary.
  - `GET /api/v1/sources/{id}/history` – recent sync events (most recent first, last 50 kept).

- **Sync engine** (`sync/engine.py`):
  - Discovers all supported file types recursively in the configured directory.
  - Skips unchanged files using SHA-256 content hashing (no re-embedding of identical content).
  - Detects changed files and re-indexes them (old vectors removed first).
  - Detects deleted files and removes them from the library (configurable via `on_delete`: `remove` or `keep`).
  - Respects configurable `include_patterns` and `exclude_patterns` (glob).
  - Deduplicates content across sources: files already indexed elsewhere are linked by hash.

- **Automatic sync scheduler** (`sync/scheduler.py`) – checks every minute whether any source with `auto_sync=true` is due; respects per-source `sync_interval_minutes`.

- **Sources tab** in the Library UI:
  - Shows all sources with their document count, last sync time and status.
  - _Sync now_ button for manual trigger.
  - _Add source_ form (name + path).
  - _Delete source_ with confirmation.

- 13 new backend tests covering the full source lifecycle.

### Upgrade

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

No reindexing required. Document sources are independent of existing library documents.
## v0.7.0 — 2026-12-29

### Added

- **Three chunking strategies** (configurable via `CHUNKING_STRATEGY`):
  - `fixed_size` (default) – existing boundary-aware chunking
  - `recursive` – hierarchical split at paragraph → sentence → word level with configurable overlap
  - `section_based` – preserves section content intact; oversized sections fall back to fixed-size

- **Hybrid search with BM25 + RRF** (`HYBRID_SEARCH=true`, `HYBRID_BM25_WEIGHT`, default `0.3`):
  - Dense vector retrieval runs with a wider candidate set (top_k × 3)
  - BM25 re-scores candidates using `rank-bm25` (pure Python, no external service)
  - Reciprocal Rank Fusion combines dense ranks and BM25 ranks
  - Also available as a standalone BM25 reranker (`RAG_RERANKER=bm25`)

- **BM25 reranker as standalone option** (`RAG_RERANKER=bm25`) – applies BM25 scoring without changing the retrieval candidate count.

- **Minimum relevance score filter** (`RAG_MIN_SCORE`, default `0.0`) – chunks below threshold are discarded before context assembly.

- **Near-duplicate chunk deduplication** – character bigram similarity removes overlapping excerpts from the context window automatically.

- **LLM-based query rewriting** (`QUERY_REWRITE=true`) – follow-up questions are reformulated into self-contained search queries using the conversation history. Falls back to the original question on any error.

- **Evaluation framework** (`eval/`):
  - `eval/metrics.py` – Precision@K, Recall@K, MRR, Hit Rate, term coverage, latency
  - `eval/evaluate.py` – offline evaluation script with document upload, search + generation runs, JSON report, and optional baseline comparison

- 20 new backend tests covering chunking strategies, BM25 reranking, score filtering, deduplication, and evaluation metrics.

### Configuration

| Variable | Default | Description |
|---|---|---|
| `CHUNKING_STRATEGY` | `fixed_size` | `fixed_size`, `recursive` or `section_based` |
| `HYBRID_SEARCH` | `false` | Enable BM25 + RRF hybrid retrieval |
| `HYBRID_BM25_WEIGHT` | `0.3` | BM25 contribution weight in RRF (0–1) |
| `RAG_RERANKER` | `none` | `none` or `bm25` |
| `RAG_MIN_SCORE` | `0.0` | Minimum cosine similarity for retrieved chunks |
| `QUERY_REWRITE` | `false` | Rewrite follow-up questions before retrieval |

### Upgrade

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

No reindexing required. All new features are opt-in via environment variables.
## v0.6.0 — 2026-12-29

### Added

- **New document formats**: HTML (`.html`/`.htm`), CSV (`.csv`), XLSX (`.xlsx`), PPTX (`.pptx`) are now indexed alongside existing PDF, DOCX, TXT and Markdown.
- **Pluggable parser interface**: `DocumentParser` protocol with `DefaultParser` as the built-in implementation. Docling can be wired in as an alternative provider via `PARSER_PROVIDER=docling` once the service is available.
- **Background indexing queue**: Document uploads return immediately with `queued` status and are processed by configurable background workers (`MAX_INDEXING_WORKERS`, default 2). The application stays responsive during indexing.
- **Document status lifecycle**: `queued → processing → indexed / failed / cancelled`. Interrupted jobs (`processing` on restart) are marked `failed`; `queued` jobs are re-enqueued on restart.
- **Retry endpoint**: `POST /api/v1/documents/{id}/retry` re-queues a `failed` or `cancelled` document.
- **Cancel endpoint**: `DELETE /api/v1/documents/{id}/jobs` cancels a queued job.
- **Document text preview**: `GET /api/v1/documents/{id}/text` returns extracted page content; accessible from the document detail panel in the Library tab.
- **Chunk preview**: `GET /api/v1/documents/{id}/chunks` returns all indexed vector chunks from Qdrant.
- **Improved OCR detection**: Image-only PDF pages are detected and reported clearly with guidance to enable Docling for OCR support.
- 14 new backend tests for formats, queue lifecycle, cancel, retry and preview endpoints.
- Preview accordion with _Show document preview_ button added to the Library tab.
- Retry and cancel buttons added to the library document panel.

### Configuration

New `.env` variables (all optional with safe defaults):

| Variable | Default | Description |
|---|---|---|
| `MAX_INDEXING_WORKERS` | `2` | Concurrent background indexing workers |
| `PARSER_PROVIDER` | `default` | Parser provider: `default` or `docling` |

### Upgrade

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

Existing documents with `processing` status are marked `failed` and can be retried. No reindexing required for already-indexed documents.
## v0.5.0 — 2026-12-28

### Added

- **Knowledge Bases**: Logical groups to organise library documents.
  - Create, rename and delete knowledge bases from the Library tab.
  - Assign or remove documents from multiple knowledge bases.
  - Every newly uploaded library document is automatically assigned to the **Default Library** knowledge base.
  - Existing library documents are migrated to Default Library on first startup after the upgrade.
  - Filter the document table by knowledge base.
- **Per-chat KB selection**: Each saved chat can target specific knowledge bases from its settings panel. When no KBs are selected but *Include shared library* is on, all library documents are searched (backward-compatible behaviour).
- **Document tags**: `tags` field on `DocumentMeta` for future filtering (populated via API).
- 12 new backend tests covering KB CRUD, document assignment, KB-filtered retrieval and migration.

### API

New endpoints under `/api/v1/knowledge-bases`:

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/knowledge-bases` | List all KBs with document counts |
| POST | `/api/v1/knowledge-bases` | Create a KB |
| GET | `/api/v1/knowledge-bases/{id}` | Get a KB |
| PATCH | `/api/v1/knowledge-bases/{id}` | Rename / update description |
| DELETE | `/api/v1/knowledge-bases/{id}` | Delete a KB |
| POST | `/api/v1/knowledge-bases/{id}/documents/{doc_id}` | Add document to KB |
| DELETE | `/api/v1/knowledge-bases/{id}/documents/{doc_id}` | Remove document from KB |

### Upgrade

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

Existing documents are automatically assigned to **Default Library** at startup. No reindexing is required. Existing chats continue to work: `use_library=True` with no KB selection still searches all library documents.
- Keep healthy chats and startup recovery available when a saved chat record is corrupt or unreadable; retain damaged originals, log only record identifiers, and block unsafe private-file cleanup until all references can be checked.
- Apply `MAX_UPLOAD_BYTES` consistently to Gradio ingress and backend validation in Compose, and show the actual backend limit in German and English.

## v0.4.0 — 2026-12-28

### Added

- **GitHub Actions CI**: Automated checks on every push and pull request, covering backend lint (ruff), backend tests with coverage, frontend lint, frontend unit tests, Playwright browser tests, Docker image builds and Compose configuration validation. CI status badge in both READMEs.
- **Token streaming**: LLM responses stream token by token via a new `POST /api/v1/conversations/{id}/messages/stream` SSE endpoint. The frontend shows progressive output with live status labels (Retrieving context… / Generating…) and a Stop button that cancels in-flight generation without corrupting conversation history.
- **Lock-free concurrency**: Replaced the global operation lock with per-conversation locks. Retrieval and generation now run fully concurrently across different conversations; only the final message save is serialised per conversation. Document uploads, deletions and library searches no longer block chat endpoints.

### Changed

- `BackendClient.stream_message()` added for SSE consumption.
- `Workspace.submit_stream()` replaces the blocking `submit()`/`retry()` path for the chat composer.
- `Services.lock` removed; `Services.conversation_lock(id)` and `Services.release_conversation_lock(id)` introduced.

### Upgrade

Rebuild both images; existing conversations, documents and vectors are unaffected:

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

## v0.3.0 — 2026-11-13

- Send chat messages with Enter and insert newlines with Shift+Enter, preserving input composition and preventing repeated-key submissions.
- Show an animated response indicator above the composer while submitting, retain input focus after Enter or the submit icon, and keep questions available for retry after a failure. Respect deliberate focus changes and reduced-motion preferences.
- Answer general questions with the selected local LLM when no documents are selected, retaining chat history and switching automatically to grounded answers when documents are included.
- Show general-chat guidance and localize the standard no-context response for unsupported document questions.

## v0.2.0 — 2026-11-12

### Added

- German and English interface selection using flag icons, remembered by the browser.
- Persistent chat folders with a compact destination picker, folder creation and removal from folders.
- Per-chat sidebar menus and separate dialogs for renaming, moving and confirmed deletion.
- Isolated browser checks for chat management, dialog geometry and scrolling at desktop, mobile and 1.25 device scale.

### Changed

- Replaced the Streamlit frontend with Gradio, retaining the local FastAPI, Qdrant and Ollama architecture.
- Retained addressable saved chats, private attachments, explicit shared-library opt-in, source disclosures, independent drafts and idempotent retries.
- Replaced appearance text buttons with sun, moon and monitor icons for Light, Dark and System.
- Used complete selection borders for chats, appearance icons and language flags, with visible keyboard focus.
- Moved sidebar action menus into a floating layer so they remain visible without adding sidebar overflow.

### Fixed

- Removed the contrasting sidebar search box border.
- Corrected dialog layering, composer icon alignment and cached library icons.
- Let Library and Settings panels grow with their content to prevent clipped headings and upload controls.
- Removed overlapping folder dropdown elements and unrelated actions from the move dialog.

### Upgrade

Rebuild frontend and backend together, preserving the existing volumes and Qdrant service:

```powershell
docker compose up -d --build --no-deps --wait backend frontend
```

Existing chats, documents, evidence snapshots and vectors remain usable. Older
chat records load without a folder; no conversion or reindexing is required.
The browser address remains `http://localhost:8501` unless configured otherwise.
The backend package and API metadata now report 0.2.0, matching the frontend.

## v0.1.0 — 2026-11-10

Initial release with Streamlit, local document ingestion and retrieval,
persistent conversations, private attachments, shared-library opt-in and
Light, Dark and System appearances.
