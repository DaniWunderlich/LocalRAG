"""Session-scoped workspace commands; durable records remain in the backend."""

import mimetypes
import os
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from api_client import BackendClient, BackendError
from configuration import upload_limit
from identity import server_mode
from localization import translate

FILE_TYPES = [
    ".pdf",
    ".docx",
    ".txt",
    ".md",
    ".markdown",
    ".html",
    ".htm",
    ".csv",
    ".xlsx",
    ".pptx",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".bmp",
]


@dataclass
class Draft:
    """An unsent question and temporary Gradio uploads belonging to one chat."""

    text: str = ""
    files: list[str] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        """Return the native multimodal input value without reading file contents."""
        return {"text": self.text, "files": self.files.copy()}


@dataclass
class Submission:
    """Retain the same request ID and only the uploads still awaiting success."""

    draft: Draft
    request_id: str = field(default_factory=lambda: str(uuid4()))


@dataclass
class Session:
    """Isolated browser-session state; no business records are stored globally."""

    active_id: str | None = None
    auth_user_id: str | None = None
    preferences_loaded: bool = False
    requested_chat: str | None = None
    conversation: dict[str, Any] | None = None
    summaries: list[dict[str, Any]] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)
    kbs: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    assistants: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    chat_matches: set[str] | None = None
    attachments: list[dict[str, Any]] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    model: str = ""
    top_k: int = 5
    temperature: float = 0.2
    max_upload_bytes: int = field(default_factory=upload_limit)
    show_sources: bool = True
    new_use_library: bool = False
    new_kb_ids: list[str] = field(default_factory=list)
    initialised: bool = False
    error: str = ""
    service_notice: str = ""
    chat_query: str = ""
    library_query: str = ""
    kb_filter: str = ""
    metadata_filters: dict[str, Any] = field(default_factory=dict)
    selected_document: str | None = None
    selected_kb_id: str | None = None
    selected_source: str = ""
    selected_attachment: str | None = None
    language: str = "en"
    managed_id: str | None = None
    managed_action: str = "rename"
    managed_folders: list[str] = field(default_factory=list)
    drafts: dict[str, Draft] = field(default_factory=dict)
    pending: dict[str, Submission] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Keep an unsaved composer separate from every durable conversation."""
        return self.active_id or "new"

    @property
    def use_library(self) -> bool:
        """Resolve evidence scope from the saved chat or the unsaved composer."""
        return bool(self.conversation["use_library"]) if self.conversation else self.new_use_library

    def remember(self, payload: dict[str, Any] | None) -> None:
        """Capture the live composer before an action can change conversations."""
        if self.key not in self.pending:
            self.drafts[self.key] = read_draft(payload)


def read_draft(payload: dict[str, Any] | None) -> Draft:
    """Normalise Gradio's preprocessed, text-and-files composer value."""
    value = payload or {}
    return Draft(str(value.get("text") or ""), [str(path) for path in value.get("files", [])])


def source_details(sources: list[dict[str, Any]], show_text: bool, language: str = "en") -> str:
    """Escape evidence snapshots before adding a compact, accessible disclosure."""
    if not sources:
        return ""
    entries = []
    for index, source in enumerate(sources, 1):
        label = f"[{source.get('source_id') or index}] {source['filename']}"
        if source.get("page"):
            label += f" - {translate('page', language)} {source['page']}"
        location = (
            source.get("section") or f"{translate('Chunk', language)} {source['chunk_index'] + 1}"
        )
        entries.append(
            f"<p><strong>{escape(label)}</strong><br>{escape(location)} - {('BM25' if source.get('score_kind') == 'bm25' else translate('similarity', language))} {source['score']:.3f}</p>"
        )
        try:
            key = str(UUID(source["document_id"]))
            prefix = "/account/document/" if server_mode() else "/document/"
            fragment = "#page=" + str(int(source["page"])) if source.get("page") else ""
            entries.append(
                f'<a href="{prefix}{key}{fragment}" target="_blank" rel="noopener">{translate("Open original", language)}</a>'
            )
        except ValueError, KeyError, TypeError:
            pass
        if show_text:
            entries.append(f"<pre>{escape(source['text'])}</pre>")
    return f"\n\n<details><summary>{translate('Sources', language)} ({len(sources)})</summary>{''.join(entries)}</details>"


def transcript(session: Session) -> list[dict[str, str]]:
    """Present saved prose with its original evidence, never a recomputed source list."""
    if not session.conversation:
        return []
    return [
        {
            "role": message["role"],
            "content": (
                translate(message["content"], session.language)
                if message["role"] == "assistant"
                and not message.get("sources")
                and message["content"]
                == "The documents do not provide enough context to answer this question."
                else message["content"]
            )
            + source_details(message.get("sources", []), session.show_sources, session.language),
        }
        for message in session.conversation["messages"]
    ]


def document_rows(documents: list[dict[str, Any]], language: str = "en") -> list[list[str | int]]:
    """Keep document selection aligned with the visible, deterministic row order."""
    return [
        [
            item["filename"],
            f"{item['size_bytes'] / 1024:.1f} KiB"
            if item["size_bytes"] >= 1024
            else f"{item['size_bytes']} B",
            item["chunk_count"],
            translate(item["status"], language)
            + (
                f" ({item.get('progress', 0)}%)"
                if item["status"] in {"queued", "processing"}
                else ""
            ),
            translate(item.get("error") or "", language),
        ]
        for item in documents
    ]


class Workspace:
    """Coordinate HTTP operations without embedding retrieval or generation logic."""

    def __init__(
        self, client: BackendClient | None = None, upload_root: Path | None = None
    ) -> None:
        self.client = client or BackendClient()
        self.upload_root = (
            upload_root
            or Path(os.environ.get("GRADIO_TEMP_DIR", str(Path(tempfile.gettempdir()) / "gradio")))
        ).resolve()

    def initialise(self, session: Session, requested_chat: str | None = None) -> None:
        """Restore records first, allowing saved chats to remain useful during model outages."""
        session.error = ""
        if requested_chat is not None:
            session.requested_chat = requested_chat
        self.refresh(session)
        try:
            data = self.client.models()
            session.models = data["models"]
            defaults = data["defaults"]
            session.max_upload_bytes = defaults["max_upload_bytes"]
            if not session.initialised:
                session.top_k = defaults["top_k"]
                session.temperature = defaults["temperature"]
            if session.model not in session.models:
                preferred = data.get("default_model")
                session.model = (
                    preferred if preferred in session.models else next(iter(session.models), "")
                )
            session.service_notice = (
                "" if session.models else "No installed local chat models are available."
            )
        except BackendError as error:
            session.service_notice = str(error)
        session.initialised = True
        if server_mode() and not getattr(session, "preferences_loaded", False):
            preferences = self.client.request("GET", "/api/v1/auth/preferences")
            for key in ("model", "top_k", "temperature", "language", "show_sources"):
                if preferences.get(key) is not None:
                    setattr(session, key, preferences[key])
            session.preferences_loaded = True
        requested = session.requested_chat
        if (
            session.active_id is None
            and requested
            and requested in {item["conversation_id"] for item in session.summaries}
        ):
            self.select(session, requested, None)

    def refresh(self, session: Session) -> None:
        """Read current backend records while preserving drafts and unfinished requests."""
        session.summaries = self.client.conversations()
        session.documents = self.client.documents()
        session.kbs = self.client.knowledge_bases()
        session.sources = self.client.sources()
        if session.chat_query.strip():
            session.chat_matches = {
                item["conversation_id"]
                for item in self.client.search_conversations(session.chat_query)
            }
        else:
            session.chat_matches = None
        if session.active_id:
            if session.active_id not in {item["conversation_id"] for item in session.summaries}:
                session.active_id = None
                session.conversation = None
                session.attachments = []
            else:
                target = session.active_id
                conversation = self.client.conversation(target)
                attachments = self.client.attachments(target)
                if session.active_id == target:
                    session.conversation = conversation
                    session.attachments = attachments

    def select(
        self, session: Session, conversation_id: str, payload: dict[str, Any] | None
    ) -> None:
        """Switch explicitly to a listed chat, retaining the outgoing unsent draft."""
        if conversation_id not in {item["conversation_id"] for item in session.summaries}:
            raise BackendError("This chat is no longer available. Refresh the conversation list.")
        session.remember(payload)
        conversation = self.client.conversation(conversation_id)
        attachments = self.client.attachments(conversation_id)
        session.active_id = conversation_id
        session.requested_chat = conversation_id
        session.conversation = conversation
        session.attachments = attachments
        session.selected_attachment = None
        session.error = ""

    def new(self, session: Session, payload: dict[str, Any] | None) -> None:
        """Create a durable chat without altering any existing conversation."""
        session.remember(payload)
        conversation = self.client.create_conversation(
            session.model, session.top_k, session.temperature
        )
        if session.new_use_library:
            conversation = self.client.update_conversation(
                conversation["conversation_id"], use_library=True
            )
        session.active_id = conversation["conversation_id"]
        session.requested_chat = session.active_id
        session.conversation = conversation
        session.attachments = []
        session.selected_attachment = None
        session.new_use_library = False
        session.drafts.pop("new", None)
        session.error = ""
        self.refresh(session)

    def validate(self, session: Session, draft: Draft) -> None:
        """Reject unsupported, oversized or non-upload paths before creating records."""
        if len(draft.text) > 8000:
            raise BackendError("Questions may contain up to 8,000 characters.")
        for filename in draft.files:
            path = Path(filename).resolve()
            if not path.is_relative_to(self.upload_root) or not path.is_file():
                raise BackendError("The temporary upload is unavailable. Attach the file again.")
            if path.suffix.lower() not in FILE_TYPES:
                raise BackendError("Use PDF, DOCX, UTF-8 text or Markdown files.")
            if path.stat().st_size > session.max_upload_bytes:
                raise BackendError("An attachment exceeds the backend upload limit.")

    def submit(self, session: Session, payload: dict[str, Any] | None) -> None:
        """Accept text, files or both, and keep a recoverable submission on failure."""
        draft = read_draft(payload)
        if not draft.text.strip() and not draft.files:
            return
        if session.key in session.pending:
            raise BackendError(
                "Retry or discard the unfinished submission before sending another question."
            )
        self.validate(session, draft)
        if not session.active_id:
            self.new(session, payload)
        if session.conversation and session.conversation["status"] != "active":
            raise BackendError("This conversation is awaiting deletion.")
        session.drafts[session.key] = Draft(draft.text, draft.files.copy())
        session.pending[session.key] = Submission(draft)
        self.retry(session)

    def retry(self, session: Session) -> None:
        """Resume remaining uploads and reuse the message's idempotency key."""
        if not session.active_id or session.active_id not in session.pending:
            return
        target = session.active_id
        pending = session.pending[target]
        while pending.draft.files:
            path = Path(pending.draft.files[0])
            self.validate(session, Draft(files=[str(path)]))
            self.client.upload_attachment(
                target,
                path.name,
                path.read_bytes(),
                mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            )
            pending.draft.files.pop(0)
        for item in self.client.attachments(target):
            if item["status"] in {"failed", "cancelled"}:
                self.client.retry_document(item["document_id"])
        for _ in self.wait_attachments(session, target):
            pass
        if pending.draft.text.strip():
            self.client.send_message(target, pending.draft.text, pending.request_id)
        session.pending.pop(target, None)
        session.drafts.pop(target, None)
        session.error = ""
        self.refresh(session)

    def submit_stream(
        self, session: Session, payload: dict[str, Any] | None
    ) -> Iterator[tuple[str, Any]]:
        """Like submit, but yields (type, data) tuples as the response streams.

        Yields:
        - ("status", "uploading") while uploading files
        - ("status", "retrieving") while the backend retrieves context
        - ("status", "generating") when LLM generation starts
        - ("token", partial_answer_str) for each arriving token
        - ("done", session) when the exchange is complete and saved
        Raises BackendError on failure (caller should convert to session.error).
        """
        draft = read_draft(payload)
        if not draft.text.strip() and not draft.files:
            return
        if session.key in session.pending:
            raise BackendError(
                "Retry or discard the unfinished submission before sending another question."
            )
        self.validate(session, draft)
        if not session.active_id:
            self.new(session, payload)
        if session.conversation and session.conversation["status"] != "active":
            raise BackendError("This conversation is awaiting deletion.")

        session.drafts[session.key] = Draft(draft.text, draft.files.copy())
        sub = Submission(draft)
        target = session.active_id
        session.pending[target] = sub

        # Upload originals quickly; indexing runs independently in backend workers.
        while sub.draft.files:
            path = Path(sub.draft.files[0])
            self.validate(session, Draft(files=[str(path)]))
            yield ("status", "uploading")
            self.client.upload_attachment(
                target,
                path.name,
                path.read_bytes(),
                mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            )
            sub.draft.files.pop(0)
            self.refresh(session)

        yield from self.wait_attachments(session, target)

        if not sub.draft.text.strip():
            session.pending.pop(target, None)
            session.drafts.pop(target, None)
            return

        partial = ""
        completed = False
        try:
            for event in self.client.stream_message(
                target,
                sub.draft.text,
                sub.request_id,
            ):
                event_type = event.get("type")
                if event_type == "status":
                    yield ("status", event.get("status", ""))
                elif event_type == "token":
                    partial += event.get("content", "")
                    yield ("token", partial)
                elif event_type == "done":
                    completed = True
                    session.pending.pop(target, None)
                    session.drafts.pop(target, None)
                    session.error = ""
                    # Update session from the returned conversation.
                    conversation = event.get("conversation")
                    if isinstance(conversation, dict) and session.active_id == target:
                        session.conversation = conversation
                    self.refresh(session)
                    yield ("done", session)
                    break
                elif event_type == "error":
                    raise BackendError(event.get("detail", "Generation failed. Please retry."))
        finally:
            if not completed:
                # Stream aborted or error — pending stays so user can retry/discard.
                pass

    def wait_attachments(self, session: Session, target: str):
        deadline = (
            time.monotonic() + self.client.timeout
            if hasattr(self.client, "timeout")
            else time.monotonic() + 600
        )
        while True:
            attachments = self.client.attachments(target)
            if session.active_id == target:
                session.attachments = attachments
            failed = [item for item in attachments if item["status"] in {"failed", "cancelled"}]
            if failed:
                raise BackendError(
                    "An attachment could not be indexed. Retry it or remove it before sending."
                )
            if not any(item["status"] in {"queued", "processing"} for item in attachments):
                return
            if time.monotonic() >= deadline:
                raise BackendError(
                    "Attachments are still indexing. Retry this submission when they finish."
                )
            yield ("status", "indexing")
            time.sleep(0.25)

    def discard(self, session: Session) -> None:
        """Discard only the selected chat's transient failed request."""
        session.pending.pop(session.key, None)
        session.drafts.pop(session.key, None)
        session.error = ""

    def toggle_library(self, session: Session) -> None:
        """Persist evidence opt-in only on the selected conversation."""
        if session.active_id:
            session.conversation = self.client.update_conversation(
                session.active_id, use_library=not session.use_library
            )
        else:
            session.new_use_library = not session.new_use_library

    def save_settings(
        self, session: Session, title: str, model: str | None, top_k: int, temperature: float
    ) -> None:
        """Keep a saved chat's settings independent from new-chat defaults."""
        if not 1 <= top_k <= 20 or not 0 <= temperature <= 1:
            raise BackendError("Choose valid retrieval and generation settings.")
        if session.active_id:
            fields: dict[str, Any] = {"title": title, "top_k": top_k, "temperature": temperature}
            if model:
                fields["model"] = model
            session.conversation = self.client.update_conversation(session.active_id, **fields)
            self.refresh(session)
        else:
            session.model = model or ""
            session.top_k, session.temperature = top_k, temperature

    def delete_chat(self, session: Session, confirmed: bool) -> None:
        """Require explicit confirmation before removing a chat and private originals."""
        if not confirmed or not session.active_id:
            raise BackendError(
                "Confirm that this chat and its unshared private files should be deleted."
            )
        removed = session.active_id
        self.client.delete_conversation(removed)
        session.pending.pop(removed, None)
        session.drafts.pop(removed, None)
        session.active_id = None
        session.requested_chat = None
        session.conversation = None
        session.attachments = []
        session.selected_attachment = None
        session.error = ""
        self.refresh(session)

    def manage_chat(self, session: Session, title: str, folder: str) -> None:
        """Edit the explicitly targeted sidebar chat, independently of the open transcript."""
        target = session.managed_id
        if target not in {item["conversation_id"] for item in session.summaries}:
            raise BackendError("This chat is no longer available. Refresh the conversation list.")
        if not title.strip() or len(title.strip()) > 120:
            raise BackendError("Use a chat name with 1 to 120 characters.")
        if len(folder.strip()) > 80:
            raise BackendError("Folder names may contain up to 80 characters.")
        current = next(item for item in session.summaries if item["conversation_id"] == target)
        fields = {"folder": folder.strip()}
        if current["title"] != title.strip():
            fields["title"] = title.strip()
        self.client.update_conversation(str(target), **fields)
        self.refresh(session)

    def delete_managed_chat(self, session: Session, confirmed: bool) -> None:
        """Delete the menu's target without switching chats or losing another chat's draft."""
        target = session.managed_id
        if not confirmed or target not in {item["conversation_id"] for item in session.summaries}:
            raise BackendError(
                "Confirm that this chat and its unshared private files should be deleted."
            )
        self.client.delete_conversation(str(target))
        session.pending.pop(str(target), None)
        session.drafts.pop(str(target), None)
        self.refresh(session)
        session.managed_id = None

    def visible_documents(self, session: Session) -> list[dict[str, Any]]:
        """Apply the same filter to the library table and its selection mapping."""
        return self.visible_documents_in_kb(session)

    def upload_library(self, session: Session, files: list[str] | None) -> None:
        """Index shared originals through the existing backend upload endpoint."""
        draft = Draft(files=files or [])
        self.validate(session, draft)
        for filename in draft.files:
            path = Path(filename)
            self.client.upload(
                path.name,
                path.read_bytes(),
                mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            )
        self.refresh(session)

    def delete_document(self, session: Session, confirmed: bool) -> None:
        """Delete only the explicitly selected library record, never a row offset."""
        if not confirmed or session.selected_document not in {
            item["document_id"] for item in session.documents
        }:
            raise BackendError("Select a library document and confirm its deletion.")
        self.client.delete(str(session.selected_document))
        session.selected_document = None
        self.refresh(session)

    def detach(self, session: Session, confirmed: bool) -> None:
        """Bind attachment removal to both the selected chat and a current document ID."""
        if (
            not confirmed
            or not session.active_id
            or session.selected_attachment
            not in {item["document_id"] for item in session.attachments}
        ):
            raise BackendError("Select a chat attachment and confirm its removal.")
        self.client.detach(session.active_id, str(session.selected_attachment))
        session.selected_attachment = None
        self.refresh(session)

    def visible_documents_in_kb(self, session: Session) -> list[dict[str, Any]]:
        """Apply text filter and optional KB filter to the library table."""
        filters = session.metadata_filters

        def matches(item):
            if filters.get("status") and item["status"] != filters["status"]:
                return False
            if filters.get("content_type") and item["content_type"] != filters["content_type"]:
                return False
            if filters.get("tag") and filters["tag"].casefold() not in {
                tag.casefold() for tag in item.get("tags", [])
            }:
                return False
            if filters.get("source_id") and filters["source_id"] not in item.get("source_ids", []):
                return False
            imported = item.get("uploaded_at", "")[:10]
            if filters.get("since") and imported < filters["since"]:
                return False
            if filters.get("until") and imported > filters["until"]:
                return False
            return item["size_bytes"] >= filters.get("min_bytes", 0) and (
                filters.get("max_bytes") is None or item["size_bytes"] <= filters["max_bytes"]
            )

        return [
            item
            for item in session.documents
            if session.library_query.casefold() in item["filename"].casefold()
            and (not session.kb_filter or session.kb_filter in item.get("knowledge_base_ids", []))
            and matches(item)
        ]

    def create_kb(self, session: Session, name: str, description: str) -> None:
        """Create a new knowledge base and refresh the KB list."""
        name = name.strip()
        if not name:
            raise BackendError("Enter a name for the knowledge base.")
        if len(name) > 120:
            raise BackendError("Knowledge base names may contain up to 120 characters.")
        self.client.create_knowledge_base(name, description.strip())
        self.refresh(session)

    def delete_kb(self, session: Session, kb_id: str, confirmed: bool) -> None:
        """Delete a knowledge base after explicit confirmation."""
        if not confirmed or not kb_id:
            raise BackendError("Select a knowledge base and confirm that it should be deleted.")
        if kb_id not in {item["knowledge_base_id"] for item in session.kbs}:
            raise BackendError("This knowledge base is no longer available.")
        self.client.delete_knowledge_base(kb_id)
        if session.kb_filter == kb_id:
            session.kb_filter = ""
        self.refresh(session)

    def rename_kb(self, session: Session, kb_id: str, name: str) -> None:
        """Rename an existing knowledge base."""
        name = name.strip()
        if not name:
            raise BackendError("Enter a name for the knowledge base.")
        if len(name) > 120:
            raise BackendError("Knowledge base names may contain up to 120 characters.")
        self.client.update_knowledge_base(kb_id, name=name)
        self.refresh(session)

    def assign_document_to_kb(
        self, session: Session, document_id: str, kb_id: str, assign: bool
    ) -> None:
        """Add or remove a library document from a knowledge base."""
        if assign:
            self.client.add_document_to_kb(kb_id, document_id)
        else:
            self.client.remove_document_from_kb(kb_id, document_id)
        self.refresh(session)

    def retry_document(self, session: Session, confirmed: bool) -> None:
        """Re-queue the selected failed or cancelled document."""
        if not confirmed or session.selected_document not in {
            item["document_id"] for item in session.documents
        }:
            raise BackendError("Select a failed document and confirm the retry.")
        self.client.retry_document(str(session.selected_document))
        self.refresh(session)

    def cancel_document_indexing(self, session: Session, confirmed: bool) -> None:
        """Cancel the selected queued indexing job."""
        if not confirmed or session.selected_document not in {
            item["document_id"] for item in session.documents
        }:
            raise BackendError("Select a queued document and confirm the cancellation.")
        self.client.cancel_indexing(str(session.selected_document))
        self.refresh(session)

    def add_source(self, session: Session, name: str, path: str, kb_ids: list[str]) -> None:
        """Create a new document source and refresh."""
        name = name.strip()
        path = path.strip()
        if not name:
            raise BackendError("Enter a name for the source.")
        if not path:
            raise BackendError("Enter the directory path for the source.")
        self.client.create_source(name, path, knowledge_base_ids=kb_ids)
        self.refresh(session)

    def sync_source(self, session: Session, source_id: str) -> dict:
        """Trigger a manual synchronisation for one source."""
        if source_id not in {s["source_id"] for s in session.sources}:
            raise BackendError("Source not found.")
        result = self.client.sync_source(source_id)
        self.refresh(session)
        return result

    def delete_source(self, session: Session, source_id: str, confirmed: bool) -> None:
        """Delete the selected document source."""
        if not confirmed:
            raise BackendError("Confirm that this source should be deleted.")
        if source_id not in {s["source_id"] for s in session.sources}:
            raise BackendError("Source not found.")
        self.client.delete_source(source_id)
        self.refresh(session)

    def toggle_source_auto_sync(self, session: Session, source_id: str) -> None:
        """Toggle auto-sync on or off for a source."""
        source = next((s for s in session.sources if s["source_id"] == source_id), None)
        if source is None:
            raise BackendError("Source not found.")
        self.client.update_source(source_id, auto_sync=not source["auto_sync"])
        self.refresh(session)
