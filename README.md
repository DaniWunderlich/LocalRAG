# Local RAG

**English (UK)** | [Deutsch](README.de.md)

[![Release](https://img.shields.io/github/v/release/DaniWunderlich/LocalRAG)](https://github.com/DaniWunderlich/LocalRAG/releases/latest)
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](backend/pyproject.toml)
[![Gradio](https://img.shields.io/badge/UI-Gradio-F97316?logo=gradio&logoColor=white)](frontend/pyproject.toml)
[![Docker Compose](https://img.shields.io/badge/Deployment-Docker_Compose-2496ED?logo=docker&logoColor=white)](deploy/compose.yaml)
[![Tests: pytest](https://img.shields.io/badge/Tests-pytest-0A9EDC?logo=pytest&logoColor=white)](#tests)
[![CI](https://github.com/DaniWunderlich/LocalRAG/actions/workflows/ci.yml/badge.svg)](https://github.com/DaniWunderlich/LocalRAG/actions/workflows/ci.yml)

Chat with your documents, entirely on your own infrastructure. A Gradio interface
connects FastAPI, Qdrant and your existing Ollama installation. No cloud AI account
is required.

Current release: **v0.8.0** - [Changelog](CHANGELOG.md).

## What you can do

- Ask a local LLM general questions, or attach PDF, DOCX, TXT and Markdown files
  for document-based answers with inspectable source excerpts.
- Organise library documents into **Knowledge Bases** – create, rename and delete them from
  the Library tab. Each chat can search one or more specific knowledge bases.
- **Watch local directories** as document sources – new and changed files are picked up
  automatically; unchanged content is never re-embedded. Configure include/exclude patterns,
  auto-sync intervals and deletion behaviour per source.
- Upload **PDF, DOCX, TXT, Markdown, HTML, CSV, XLSX and PPTX** documents. Indexing
  runs in the background so the app stays responsive; queued and failed documents
  can be retried or cancelled from the Library tab.
- Preview the extracted text of any library document directly in the Library tab.
- Use **Assistants & tools** to save independent assistant profiles and prompt
  templates, then apply their model, system prompt, knowledge bases, response
  language and retrieval settings to a chat. Applying a profile copies its values;
  later profile edits or deletion leave existing chats unchanged.
- Search saved message content with **Find a chat**. Fork at a selected message,
  edit a user message or regenerate an answer in a new branch, and download chats
  as Markdown or JSON with their original source excerpts.
- Compare two installed local models without changing the saved transcript.
  This also works directly after **New chat**, using general model knowledge.
  A selected saved chat supplies its history, document scope and settings.
- Optionally share selected Knowledge Bases through a **token-protected REST API
  and MCP server** for local tools and automations. Integration clients cannot
  access private chats or attachments. See the [integration guide](INTEGRATION.md).
- Enable **private server accounts**, named read-only KB sharing and personal
  API/MCP tokens. Back up originals, chats, accounts and the Qdrant index together
  and restore into new targets. See the [server guide](SERVER.md).
- Summarise, compare or extract information from selected indexed documents,
  using Markdown, tables or validated JSON. Analysis uses all selected chunks;
  oversized selections return a context-limit message. Select fewer/smaller
  documents or increase `RAG_CONTEXT_TOKENS` within your model's capacity.
- Keep separate saved chats, rename them, group them in folders and delete them
  through the sidebar menu.
- Use private chat attachments or deliberately include documents from the shared
  library. Files still used by other chats are retained when a chat is deleted.
- Switch between German and English and Light, Dark or System appearance.
- Send with **Enter**, add a line with **Shift+Enter**, and keep focus in the
  composer when sending. Answers stream token by token; click **Stop generating**
  to cancel at any time. Failed questions remain available for retry.

## Using assistants and chat tools

Open **Assistants & tools** and choose **New profile** to create an assistant or
prompt template. Select a saved profile to edit it; **Apply assistant to chat** or
**Apply prompt to chat** copies it into the current chat (or creates a chat).
An assistant with no selected knowledge bases uses private attachments and general
chat; selecting knowledge bases enables those library documents. A blank response
language follows the question's language. `inherit` keeps the backend retrieval
default. Reranking currently uses BM25 over dense search candidates.

**Current chat preferences** changes only that chat's prompt and response language.
Under **Chat branches and export**, select a message to choose the branch point;
regeneration and editing operate on user turns. Leaving the selection empty uses
the latest user turn. The original chat stays intact. A failed generation leaves
the new branch available for retry. The usual model context budget retains recent
complete turns for long chats; full transcripts remain saved and exported.

Document analysis accepts explicitly selected library documents and attachments
from the current chat. Compare requires at least two documents. JSON output is
validated for document fields and source references; unsupported model output
returns an error. Tables and factual accuracy still depend on the local model.
Model comparisons show both answers and their evidence without adding chat turns.

Profiles are stored in `assistants/` and `prompts/` beside the existing `chats/`
directory on the document volume. Include these directories in backups. Existing
chat records load with empty prompts and inherited retrieval defaults; no reindex
or manual migration is required. No additional services or dependencies are needed.

## Development progress

Slices 1–8 are integrated on `main`. The remaining requirements from slices 2–5
are implemented in the roadmap completion change: metadata and tags, local OCR,
optional Docling, background attachments, independent sparse retrieval and safe
source versioning. See the [ingestion guide](INGESTION.md) and the
[measured local-model comparison](eval/README.md) for configuration and limits.

## A look inside

Real application screenshots captured with Playwright in an isolated demo
instance. Documents, conversations and the prepared example answer are fictional.

**Chat and sources, light appearance**

![Light chat view with saved folders, a document-based answer and its source excerpt](assets/screenshots/chat-light.png)

**Chat management, dark appearance**

![Dark chat view with sidebar folders and the rename, move and delete menu](assets/screenshots/chat-dark.png)

**Shared document library**

![Document library with upload controls, indexed example documents and a file-size limit](assets/screenshots/library.png)

## Start on Windows or Linux

You need Git, Docker with Compose v2, and a running Ollama instance with a local
chat model and an embedding model installed. Windows users can use Docker Desktop
with Linux containers; Linux users can use Docker Engine with the Compose plugin.
Model downloads and image builds need internet access; normal use calls your
local services.

### 1. Clone and configure

```sh
git clone https://github.com/DaniWunderlich/LocalRAG.git
cd LocalRAG
```

Copy the example configuration once, keeping an existing `.env` when updating.

Windows (PowerShell):

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Linux (Bash):

```bash
[ -f .env ] || cp .env.example .env
```

Edit `.env` in your editor:

| Setting | What to enter |
| --- | --- |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` for Ollama on the Docker host, or your Ollama server's local network URL |
| `OLLAMA_EMBEDDING_MODEL` | An installed embedding model; the example defaults to `embeddinggemma:300m` |
| `OLLAMA_CHAT_MODEL` | An installed chat model, or leave blank and select one in the interface |
| `FRONTEND_PORT` | Browser port, default `8501` |
| `MAX_UPLOAD_BYTES` | Per-file limit shared by frontend and backend, default `20971520` (20 MiB) |

Compose maps `host.docker.internal` on Linux too. Ollama must listen on an
interface reachable from the containers; a host-only `127.0.0.1` listener may
need adjusting, especially on Linux. Keep its access restricted to your trusted
network. The app never downloads models automatically.

### 2. Start the application

The same command works in PowerShell and Bash:

```sh
docker compose --env-file .env -f deploy/compose.yaml -p localrag up -d --build --wait
```

Open **[http://localhost:8501](http://localhost:8501)**, choose a chat model, and ask
a question. Use the **+** in the composer to attach documents, or upload shared
documents under **Library** and enable **Include shared library** for the chat.

Only the browser interface is published, on loopback. The default local mode has
no login. For private server access, enable accounts and HTTPS as described in
the [server guide](SERVER.md).

## Update, stop and troubleshoot

After pulling changes, run the start command again to rebuild. A plain restart
does not pick up source changes.

```sh
git pull
docker compose --env-file .env -f deploy/compose.yaml -p localrag up -d --build --wait
```

Inspect service status or logs:

```sh
docker compose --env-file .env -f deploy/compose.yaml -p localrag ps
docker compose --env-file .env -f deploy/compose.yaml -p localrag logs --tail=100
```

Stop while keeping saved chats, documents and the vector index:

```sh
docker compose --env-file .env -f deploy/compose.yaml -p localrag down
```

Do not add `--volumes` when keeping your data. Back up the document and Qdrant
volumes together. Changing the embedding model requires a controlled reindex.

## Limits

Library uploads and private chat attachments are indexed in the background,
with progress, cancellation and retry. Answers stream as they are generated. Large documents or
slower models can take time. The backend serialises mutations per chat and runs
as a single instance. Local OCR requires Tesseract and Poppler (included in the
backend image); Docling is an explicit optional service. Optional server accounts isolate users;
shared KBs grant named read access and remain managed by their owner. The optional
knowledge service uses separate operator/read/write tokens and explicit KB sharing.
Source excerpts show the evidence supplied to the model; answer quality and
citation compliance still depend on the chosen model.

## Tests

The [backend](backend/tests) and [frontend](frontend/tests) have automated pytest
test suites. GitHub Actions runs lint/format checks, backend coverage, frontend
unit and Playwright tests, image builds and Compose validation on pushes and PRs.
Regular tests use synthetic documents and Ollama doubles, without downloading models.
