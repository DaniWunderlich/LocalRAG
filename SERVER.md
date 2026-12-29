# Private server operation

[Deutsch](SERVER.de.md) | [Application setup](README.md) | [REST and MCP](INTEGRATION.md)

Slice 8 adds optional accounts, private records, named read access to Knowledge
Bases and offline backup/restore. Docker Compose remains the deployment target.
Run one backend worker and one frontend process per installation, with local
block storage. PostgreSQL, distributed workers and Kubernetes are outside this slice.

## Enable accounts and migrate existing data

Keep your existing `.env` and volumes. First make an offline backup as described
below. Add these settings from `.env.example`:

```dotenv
AUTH_ENABLED=true
AUTH_ADMIN_USERNAME=admin
AUTH_ADMIN_PASSWORD=<unique password with at least 15 characters>
AUTH_COOKIE_SECURE=true
AUTH_SESSION_HOURS=12
```

Rebuild and start the stack. On the first start, the initial administrator owns
the existing documents, chats, KBs, sources, assistants and prompts. Original
document bytes and record IDs remain intact. JSON records are copied into
`documents/.migrations/ownership-<timestamp>/` before ownership fields are added.
The migration is restartable. Remove `AUTH_ADMIN_PASSWORD` from `.env` after the
first successful start and recreate the containers to remove it from their environment.
Later starts never reset an existing password from this variable.

Accounts, Argon2id password hashes, token digests and personal preferences live in
`documents/accounts.sqlite3`. Existing business records stay in atomic JSON files;
there is no unrelated database migration. Keep the SQLite database together with
those records. Startup rejects an unsupported account schema or a silent return
to login-free mode. `ALLOW_LOCAL_MODE_WITH_USERS=true` explicitly bypasses that
guard and exposes all records to the trusted local operator; use it deliberately.

Without `AUTH_ENABLED`, the existing local workflow remains available on loopback.
For an HTTP-only loopback test, also set `AUTH_COOKIE_SECURE=false`. On a private
server use HTTPS and keep secure cookies enabled.

## Accounts, sharing and source directories

Sign in at `/login`. Open **Settings → Account** or `/account` to change your
password, create/revoke personal API tokens and grant named users read access to
your KBs. Administrators can create accounts, reset passwords, change roles and
disable users there. The final enabled administrator cannot be disabled or demoted.

Chats, attachments, assistant profiles, prompt templates and sources are private.
Library documents can be read through their owner's explicitly shared KB. Shared
KBs are read-only: the owner manages their contents and sharing. Duplicate uploads
are reused only within the same owner's data. Removing a share blocks future
document access and retrieval; excerpts already saved in a reader's chat remain
part of that reader's transcript. Disabling users preserves their data and sharing
records so re-enabling an account can restore access. Administrator status permits
account management; it does not grant access to other users' private records.

Administrators assign absolute **source roots** per account. New accounts start
with no filesystem access, including new administrators. Mount approved directories
read-only into the backend, then assign their container paths, for example
`/sources/alice`. A source must stay under an assigned root. Internal application
storage and escaping file symlinks are excluded. Scheduled syncs use their owner's
permissions; a disabled owner or removed source-root grant stops subsequent runs.
The optional static operator token is a full installation-maintenance credential.

Browser sessions expire after `AUTH_SESSION_HOURS`; personal tokens expire after
1–90 days. Tokens are displayed once, stored as digests and can be individually
revoked. Password changes/resets, role changes and disabling an account revoke all
its tokens. Login attempts are limited per username and backend peer address.
The frontend shares a backend peer address, so the peer limit is installation-wide.
Cookies are HttpOnly and SameSite Strict; account forms validate CSRF and Origin.
Gradio state, event queues and uploads are bound to account IDs. Chat downloads
use authenticated routes; raw private Gradio cache downloads are blocked.
Unsubmitted drafts and temporary uploads are session data, not durable backups.
Reload and reattach temporary files after restarting the frontend.

For offline bootstrap or password recovery, stop the backend and use its data
volume with the account CLI. Passwords are read without echo, not command arguments:

```sh
docker compose --env-file .env -f deploy/compose.yaml stop frontend backend
docker compose --env-file .env -f deploy/compose.yaml run --rm --no-deps backend python -m rag.auth_cli reset-password admin
# Before the first server start, alternatively:
# ... python -m rag.auth_cli create admin --admin
```

## Personal REST and MCP access

Send a personal token as `Authorization: Bearer <token>` to the existing `/api/v1`
routes. It has exactly that account's permissions. Enable
`KNOWLEDGE_SERVICE_ENABLED=true` as described in [INTEGRATION.md](INTEGRATION.md)
to use the knowledge API and MCP. Personal tokens see their own and named-shared
KBs; the static integration tokens retain their separate global KB allowlist.
MCP remains read-only. Configure explicit allowed integration hostnames.
The server-mode frontend never substitutes `INTERNAL_API_TOKEN` for a user's token.

## Create an offline backup

Stop frontend and backend, leave Qdrant running, and ensure no other writer uses
this installation's Qdrant collection. The backend, account CLI, reindexer and
backup commands share an OS-level instance lock. A second writer is rejected.
Use the **same image/code version** as the stopped installation for maintenance.

Create a host backup directory. From the repository root, for example:

```sh
mkdir -p backups
docker compose --env-file .env -f deploy/compose.yaml stop frontend backend
docker compose --env-file .env -f deploy/compose.yaml run --rm --no-deps -v "${PWD}/backups:/backups" backend python -m rag.backup create /backups/localrag-before-update.zip
```

The mounted directory must be writable by container UID 10001. In PowerShell,
create it with `New-Item -ItemType Directory -Force backups` instead of `mkdir -p`.
Each backup path must be new and outside the data directory. On native installations,
run `uv run --env-file ../.env python -m rag.backup ...` from `backend/`.

The archive contains originals, all data-volume JSON records, a consistent SQLite
backup, a Qdrant collection snapshot and a manifest with sizes and SHA-256 digests.
Non-secret retrieval/model/auth configuration is included. `.env`, provider
credentials, Docker volume names and the external Ollama model files are excluded;
back those up separately with access controls. Missing or mismatching original
files cause validation to fail; repair/remove the affected failed record first.
The temporary Qdrant snapshot created by this command is removed afterwards.

Treat the archive as sensitive: it contains private text and account password
hashes. It is not encrypted. Store it on protected offline/encrypted storage.
For a backup intended solely for rebuilding the index, use `create ... --without-index`.
Restart the original installation after backup if no update is planned.

## Restore without overwriting an installation

Prepare a **new empty data directory/volume** and a **new Qdrant collection name**.
Keep all backend writers stopped. For native maintenance, from `backend/`:

```sh
uv run --env-file ../.env python -m rag.backup restore /path/localrag-before-update.zip --target /path/restored-documents --collection localrag_restored_20261229
```

With Compose, mount the new writable data volume/directory at `/restore` and the
archive at `/backups`, then use the same `run --rm --no-deps backend python -m
rag.backup restore ... --target /restore --collection <new-name>` command.
The restore validates every archive path, digest, document hash, metadata record
and account schema **before** writing the target. Existing data directories,
archives and Qdrant collections are never overwritten. The default uncompressed
archive limit is 10 GiB; `restore --max-bytes <bytes>` explicitly raises it.
Digests detect corruption; use only archives from trusted operators.

After restore, all sources are paused and all browser/API tokens are revoked.
Passwords, ownership, named shares, profiles, chats and personal preferences are
preserved. Inspect `restore-info.json`, point `DOCUMENT_STORAGE_PATH` (or the
Compose document-volume mapping) and `QDRANT_COLLECTION` at the new targets, and
restore the recorded embedding/chunking configuration. Enable `AUTH_ENABLED` for
a restored multi-user database. Start and check readiness, sign in, inspect a saved
chat and retrieve a known document before switching traffic. Review source paths
and explicitly re-enable the intended sources.

Use `restore ... --rebuild` to ignore the snapshot and mark all documents queued,
or restore a `--without-index` archive. Starting the backend then rebuilds using
the recorded embedding model from the original documents. The offline
`python -m rag.reindex --target-collection <another-new-name> --embedding-model
<installed-model>` command is also available. Keep the previous data and collection
until verification succeeds. Rebuilding requires the original Ollama model to be
installed; the archive does not download one.

## Proxy, external services and updates

The Compose frontend stays bound to `127.0.0.1`. Terminate HTTPS at your existing
reverse proxy and proxy the application at the **domain root**, retaining Host
and Origin, streaming responses and requests up to your upload limit. For nginx,
the location within your existing TLS virtual host can be:

```nginx
location / {
    proxy_pass http://127.0.0.1:8501;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_buffering off;
    proxy_read_timeout 600s;
    client_max_body_size 100m;
}
```

Only trust forwarded headers from your proxy when configuring uvicorn. For REST/MCP
publication, use the loopback knowledge override and a separately protected proxy
location; keep bearer authentication and the explicit hostname allowlist. Do not
publish Qdrant or Ollama directly. Subpath hosting is not configured in this slice.

`OLLAMA_BASE_URL` and native `QDRANT_URL` accept external service URLs;
`QDRANT_SERVICE_URL` overrides Qdrant for Compose without changing existing native
development settings. `QDRANT_API_KEY` authenticates to an externally secured
Qdrant. Leave `QDRANT_SERVICE_URL` blank for bundled Compose Qdrant. For external
Qdrant, build frontend/backend and start only these
with `up -d --no-deps --wait backend frontend` so the unused bundled Qdrant is not
started. The document volume remains required. Default resource caps are 1 CPU /
1 GiB frontend and 2 CPUs / 2 GiB each for backend and Qdrant, configurable in
`.env.example`. Ollama needs its own memory/accelerator budget.

`/health/live` checks process liveness; `/health/ready` on the backend checks Ollama,
the configured embedding model and Qdrant. These endpoints are anonymous and do
not return documents or credentials. Compose startup checks liveness; verify
readiness separately before routing traffic. Failed model/service readiness should
not trigger a process restart loop.

For updates: stop writers, create an offline backup, record the current commit and
configuration, check out the intended reviewed version, rebuild, start and perform
the readiness/document/chat checks above. A plain restart does not rebuild code.
To roll back after a migration, restore the backup into fresh targets with its
matching older code rather than downgrading an account database in place. Never use
`down --volumes` when preserving data.
