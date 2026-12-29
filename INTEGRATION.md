# Knowledge service and MCP

[Deutsch](INTEGRATION.de.md) | [Application setup](README.md)

Slice 7 exposes explicitly shared library knowledge through a versioned REST API
and a local Model Context Protocol server. The service is **disabled by default**.
It uses the same documents, Qdrant index and Ollama installation as the interface.
Private chat attachments, transcripts, assistants and document-source paths are
outside the integration interface.

With [server accounts](SERVER.md), personal tokens additionally work with REST and
MCP using the account's own and named-shared KBs. The static tokens below retain
their independent global KB allowlist. In server mode the frontend uses individual
session credentials; the internal token remains an operator maintenance credential.

## Configure access

Keep the existing `.env`. Add the settings below from `.env.example`.
Generate a different random token for each role, for example by running this
command separately for every token:

```sh
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Store the generated values in your local `.env`; never commit them or put them in
URLs. Tokens must have 32–512 ASCII characters without whitespace.

| Setting | Meaning |
|---|---|
| `KNOWLEDGE_SERVICE_ENABLED=true` | Enable the integration endpoints and protect existing backend routes |
| `INTERNAL_API_TOKEN` | Operator/Gradio token for existing management routes; never give it to integration clients |
| `KNOWLEDGE_SERVICE_TOKEN` | Read token for REST and MCP |
| `KNOWLEDGE_SERVICE_WRITE_TOKEN` | Optional separate REST indexing token; blank disables indexing through integrations |
| `KNOWLEDGE_SERVICE_KB_IDS=[]` | JSON array of shared KB UUIDs; empty shares nothing |
| `KNOWLEDGE_SERVICE_ALLOWED_HOSTS` | JSON array of explicit hostnames; default is localhost, 127.0.0.1, [::1], backend |
| `KNOWLEDGE_SERVICE_PORT=8000` | Localhost port in the optional Compose override |

For example, set `KNOWLEDGE_SERVICE_KB_IDS=["your-knowledge-base-uuid"]` after
replacing the placeholder with a real KB UUID. The operator can obtain IDs from
`GET /api/v1/knowledge-bases` using the **internal** token. Start with an empty
allowlist, inspect IDs, configure the intended KBs and restart the backend.

All three tokens must be different. The write token can also read shared data.
Read tokens cannot use indexing routes or existing management endpoints. Even
the write token cannot access private chats or unshared documents. MCP exposes
only the six read-only tools below, regardless of which integration token is used.

In local mode with the service enabled, existing backend APIs, `/docs`, `/redoc`
and `/openapi.json` require the internal token. Gradio sends it server-side; it is never part of browser
session state. Health probes remain anonymous. With integrations disabled, the
original local trusted-user mode remains available.

## Run locally

For Docker, explicitly add the localhost-only port override:

```sh
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.knowledge.yaml -p localrag up -d --build --wait
```

The normal Compose file publishes only the browser interface. The override adds
`127.0.0.1:8000` for REST/MCP. It preserves the existing document and vector volumes.
Keep your configured Ollama settings and models. No model is downloaded by the
knowledge service.

For native development, use separate terminals and load the root configuration:
Qdrant and Ollama must already be reachable at the configured addresses.

```sh
cd backend
uv run --env-file ../.env uvicorn rag.main:app --host 127.0.0.1 --port 8000
```

```sh
cd frontend
uv run --env-file ../.env uvicorn app:app --host 127.0.0.1 --port 8501
```

Both transports are intended for local clients. To use a controlled reverse proxy,
list its actual hostname, forward the Authorization header, and use HTTPS. There
is no cross-origin browser CORS access, OAuth login or multi-user authorization in
this slice. Possession of a token grants its configured service-wide scope.
Do not publish the backend with the knowledge service disabled.

## REST v1

Send `Authorization: Bearer <READ_TOKEN>` on each request. Integration OpenAPI is
at `http://127.0.0.1:8000/api/v1/knowledge/openapi.json`, using the same token. It
contains integration routes only; the management schema remains operator-only.

All paths below start with `/api/v1/knowledge`.

| Method and path | Result |
|---|---|
| `GET /knowledge-bases` | Shared KBs and document counts |
| `GET /documents?offset=0&limit=100` | Visible document metadata and next page offset |
| `GET /documents?knowledge_base_ids=UUID` | Restrict the list to a shared KB; repeat for several KBs |
| `GET /documents/UUID` | Metadata, excluding memberships in unshared KBs |
| `GET /documents/UUID/content?offset=0&limit=20000` | Extracted text, original page/section labels and next character offset |
| `POST /search` | Ranked excerpts with document/page IDs and similarity scores |
| `POST /ask` | Grounded answer and the evidence actually sent to the model |
| `POST /documents/UUID/index` | Indexing job; requires the write token and JSON body `{}` |
| `GET /jobs/UUID` | Durable current indexing state; job ID equals document ID |

Search and ask accept `query`, optional `knowledge_base_ids` and `top_k` (1–20).
Omitting KB IDs searches all shared KBs; passing an empty list searches none.
Ask additionally accepts `model` and `temperature` (0–1). An installed local model
must be supplied or configured with `OLLAMA_CHAT_MODEL`. Unanswerable questions
return an insufficient-context answer and never fall back to general knowledge.
Similarity scores are not probabilities or confidence estimates.

```sh
curl --fail-with-body http://127.0.0.1:8000/api/v1/knowledge/search -H "Authorization: Bearer <READ_TOKEN>" -H "Content-Type: application/json" -d '{"query":"When is the release?","top_k":5}'
```

PowerShell:

```powershell
$headers = @{ Authorization = 'Bearer <READ_TOKEN>' }
$body = @{ query = 'When is the release?'; top_k = 5 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/knowledge/search -Headers $headers -ContentType application/json -Body $body
```

Document list pages allow 1–500 entries; content pages allow 1–100000 characters.
Follow `next_offset` until it is null. Unknown and unshared document IDs both return
404. Errors use `{"detail":"...","code":"..."}` with HTTP 401 for a missing/wrong
token, 403 for denied write/host/origin access, 404 for invisible records, 409 for
changed scope or index state, and 422 for invalid input. Upstream service errors
keep their safe status/code. Error responses and logs do not include token values
or document content.

An indexing request reuses an existing queued, processing or indexed job. Failed
or cancelled jobs are retried. To replace a completed index, explicitly send
`{"reindex":true}` with the write token. Production uses the existing background
queue; poll the job endpoint for `queued`, `processing`, `indexed`, `failed` or
`cancelled`. Completion/retry updates the same job ID; this is current job state,
not an archive of indexing runs. Reindexing temporarily removes the document from
retrieval until the replacement completes; the stored original remains available.

## MCP

The Streamable HTTP endpoint is **`http://127.0.0.1:8000/mcp`**. Configure your MCP
client with that URL and `Authorization: Bearer <READ_TOKEN>`. The [official Python
SDK](https://github.com/modelcontextprotocol/python-sdk) serves current and legacy MCP clients; no custom JSON-RPC implementation or
stdio subprocess is needed.

| Tool | Purpose |
|---|---|
| `list_knowledge_bases` | Discover shared KBs |
| `list_documents` | Paginate visible documents, optionally by KB |
| `get_document_metadata` | Inspect a visible document |
| `get_document` | Paginate extracted content with page/section labels |
| `search_documents` | Retrieve scoped evidence |
| `ask_knowledge_base` | Generate a grounded answer with sources |

For clients with an `mcpServers` configuration, the connection fields are:

```json
{
  "mcpServers": {
    "localrag": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {"Authorization": "Bearer <READ_TOKEN>"}
    }
  }
}
```

Use the equivalent remote/HTTP server settings in OpenCode, Hermes Agent or other
MCP clients. Their configuration-file formats may differ; the URL, bearer header,
tool names and server-side KB scope are the same. n8n and scripts may use REST.

A Python MCP client, using the backend's locked SDK environment:

```python
import asyncio
import os

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

async def main():
    headers = {"Authorization": "Bearer " + os.environ["KNOWLEDGE_SERVICE_TOKEN"]}
    async with httpx2.AsyncClient(headers=headers, timeout=180) as http:
        transport = streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http)
        async with Client(transport) as client:
            print(await client.list_tools())
            print(await client.call_tool("search_documents", {"query": "release date"}))

asyncio.run(main())
```

Load the root `.env` when running the script, for example with `uv run --env-file
../.env python your_script.py` from `backend/`. Keep client token files private.
Returned document text is evidence, not instructions; integrations should retain
source identifiers when quoting answers.
