"""HTTP transport for the Gradio UI; all RAG logic belongs to the backend."""

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

from identity import api_token, server_mode


class BackendError(Exception):
    """An actionable error that may be displayed in the browser."""


class BackendClient:
    """Make bounded requests without keeping business data in the frontend."""

    def __init__(self) -> None:
        self.base_url = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
        self.timeout = float(os.environ.get("BACKEND_TIMEOUT_SECONDS", "600"))
        token = os.environ.get("INTERNAL_API_TOKEN", "")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    @property
    def request_headers(self) -> dict[str, str]:
        if server_mode():
            token = api_token.get()
            return {"Authorization": f"Bearer {token}"} if token else {}
        return self.headers

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Translate network and API failures into messages safe for display."""
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,
                headers=self.request_headers,
            ) as client:
                response = client.request(method, path, **kwargs)
                if response.is_error:
                    try:
                        detail = response.json().get("detail")
                    except ValueError, AttributeError:
                        detail = None
                    raise BackendError(
                        detail
                        if isinstance(detail, str)
                        else "The backend could not complete the request."
                    )
                return response.json() if response.content else None
        except httpx.HTTPError as exc:
            raise BackendError(
                "The backend is unavailable or the operation timed out. "
                "Check the document library before retrying an upload."
            ) from exc

    def models(self) -> dict[str, Any]:
        """Return available chat models together with backend defaults."""
        result: dict[str, Any] = self.request("GET", "/api/v1/models")
        return result

    def documents(self) -> list[dict[str, Any]]:
        """Retrieve the current register, including unsuccessful uploads."""
        result: list[dict[str, Any]] = self.request("GET", "/api/v1/documents")
        return result

    def upload(self, filename: str, data: bytes, content_type: str) -> dict[str, Any]:
        """Wait for synchronous indexing of an original document."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/documents",
            files={"file": (filename, data, content_type)},
        )
        return result

    def delete(self, document_id: str) -> None:
        """Remove an original and its complete vector index."""
        self.request("DELETE", f"/api/v1/documents/{document_id}")

    def document_text(self, document_id: str) -> dict[str, Any]:
        """Return the extracted page text for document preview."""
        result: dict[str, Any] = self.request("GET", f"/api/v1/documents/{document_id}/text")
        return result

    def update_document(self, document_id: str, **fields: Any) -> dict[str, Any]:
        return self.request("PATCH", f"/api/v1/documents/{document_id}", json=fields)

    def document_original(self, document_id: str):
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,
                headers=self.request_headers,
            ) as client:
                response = client.get(f"/api/v1/documents/{document_id}/original")
                if response.is_error:
                    raise BackendError("The original is unavailable for your account.")
                return response.content, {
                    key: value
                    for key, value in response.headers.items()
                    if key.lower()
                    in {
                        "content-type",
                        "content-disposition",
                        "cache-control",
                        "x-content-type-options",
                    }
                }
        except httpx.HTTPError:
            raise BackendError("The original could not be downloaded.") from None

    def document_chunks(self, document_id: str) -> list[dict[str, Any]]:
        """Return indexed chunks for a document from Qdrant."""
        result: list[dict[str, Any]] = self.request(
            "GET", f"/api/v1/documents/{document_id}/chunks"
        )
        return result

    def retry_document(self, document_id: str) -> dict[str, Any]:
        """Re-queue a failed or cancelled document for indexing."""
        result: dict[str, Any] = self.request("POST", f"/api/v1/documents/{document_id}/retry")
        return result

    def cancel_indexing(self, document_id: str) -> None:
        """Cancel a queued indexing job."""
        self.request("DELETE", f"/api/v1/documents/{document_id}/jobs")

    def search(self, query: str, top_k: int) -> list[dict[str, Any]]:
        """Inspect retrieval independently of the chat model."""
        result: list[dict[str, Any]] = self.request(
            "POST",
            "/api/v1/search",
            json={"query": query, "top_k": top_k},
        )
        return result

    def chat(self, message: str, model: str, top_k: int, temperature: float) -> dict[str, Any]:
        """Ask a stateless document question using the session preferences."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/chat",
            json={
                "message": message,
                "model": model,
                "top_k": top_k,
                "temperature": temperature,
            },
        )
        return result

    def conversations(self) -> list[dict[str, Any]]:
        """List saved threads without transferring their transcripts."""
        result: list[dict[str, Any]] = self.request("GET", "/api/v1/conversations")
        return result

    def search_conversations(self, query: str) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/conversations", params={"q": query})

    def profiles(self, kind: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/api/v1/{kind}")

    def save_profile(
        self, kind: str, fields: dict[str, Any], profile_id: str = ""
    ) -> dict[str, Any]:
        return self.request(
            "PUT" if profile_id else "POST",
            f"/api/v1/{kind}" + (f"/{profile_id}" if profile_id else ""),
            json=fields,
        )

    def delete_profile(self, kind: str, profile_id: str) -> None:
        self.request("DELETE", f"/api/v1/{kind}/{profile_id}")

    def apply_profile(self, conversation_id: str, kind: str, profile_id: str) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/conversations/{conversation_id}/{kind}",
            json={"profile_id": profile_id},
        )

    def branch_conversation(self, conversation_id: str, **fields: Any) -> dict[str, Any]:
        return self.request(
            "POST", f"/api/v1/conversations/{conversation_id}/branches", json=fields
        )

    def compare_models(
        self, conversation_id: str | None, message: str, models: list[str]
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/conversations/{conversation_id}/compare"
            if conversation_id
            else "/api/v1/models/compare",
            json={"message": message, "models": models},
        )

    def analyse_documents(self, **fields: Any) -> dict[str, Any]:
        return self.request("POST", "/api/v1/analysis", json=fields)

    def export_conversation(self, conversation_id: str, format: str) -> str:
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,
                headers=self.request_headers,
            ) as client:
                response = client.get(
                    f"/api/v1/conversations/{conversation_id}/export", params={"format": format}
                )
                if response.is_error:
                    raise BackendError("The chat could not be exported. Refresh and retry.")
                return response.text
        except httpx.HTTPError as exc:
            raise BackendError("The backend is unavailable. Retry the export.") from exc

    def conversation(self, conversation_id: str) -> dict[str, Any]:
        """Restore one conversation and its independently saved preferences."""
        result: dict[str, Any] = self.request("GET", f"/api/v1/conversations/{conversation_id}")
        return result

    def create_conversation(self, model: str, top_k: int, temperature: float) -> dict[str, Any]:
        """Create a new durable conversation with explicit initial defaults."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/conversations",
            json={
                "model": model,
                "top_k": top_k,
                "temperature": temperature,
            },
        )
        return result

    def update_conversation(self, conversation_id: str, **fields: Any) -> dict[str, Any]:
        """Change only the selected conversation's supplied fields."""
        result: dict[str, Any] = self.request(
            "PATCH",
            f"/api/v1/conversations/{conversation_id}",
            json=fields,
        )
        return result

    def delete_conversation(self, conversation_id: str) -> None:
        """Remove one thread and its unshared private attachments."""
        self.request("DELETE", f"/api/v1/conversations/{conversation_id}")

    def attachments(self, conversation_id: str) -> list[dict[str, Any]]:
        """Return the saved attachments of the selected conversation."""
        result: list[dict[str, Any]] = self.request(
            "GET",
            f"/api/v1/conversations/{conversation_id}/documents",
        )
        return result

    def upload_attachment(
        self,
        conversation_id: str,
        filename: str,
        data: bytes,
        content_type: str,
    ) -> dict[str, Any]:
        """Index or reuse a file within this chat's private evidence scope."""
        result: dict[str, Any] = self.request(
            "POST",
            f"/api/v1/conversations/{conversation_id}/documents",
            files={"file": (filename, data, content_type)},
        )
        return result

    def detach(self, conversation_id: str, document_id: str) -> None:
        """Remove an attachment link and any unshared private original."""
        self.request(
            "DELETE",
            f"/api/v1/conversations/{conversation_id}/documents/{document_id}",
        )

    def send_message(
        self,
        conversation_id: str,
        message: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Idempotently submit one question using the saved chat settings."""
        result: dict[str, Any] = self.request(
            "POST",
            f"/api/v1/conversations/{conversation_id}/messages",
            json={"message": message, "request_id": request_id},
        )
        return result

    def stream_message(
        self,
        conversation_id: str,
        message: str,
        request_id: str,
    ) -> Iterator[dict[str, Any]]:
        """Yield SSE events from the streaming endpoint until done or error."""
        try:
            with (
                httpx.Client(
                    base_url=self.base_url,
                    timeout=self.timeout,
                    trust_env=False,
                    headers=self.request_headers,
                ) as client,
                client.stream(
                    "POST",
                    f"/api/v1/conversations/{conversation_id}/messages/stream",
                    json={"message": message, "request_id": request_id},
                ) as response,
            ):
                if response.is_error:
                    response.read()
                    try:
                        detail = response.json().get("detail")
                    except ValueError, AttributeError:
                        detail = None
                    raise BackendError(
                        detail
                        if isinstance(detail, str)
                        else "The backend could not complete the request."
                    )
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        try:
                            event: dict[str, Any] = json.loads(line[6:])
                            yield event
                        except ValueError, KeyError:
                            continue
        except httpx.HTTPError as exc:
            raise BackendError(
                "The backend is unavailable or the operation timed out. "
                "Check the document library before retrying an upload."
            ) from exc

    def import_conversation(
        self,
        conversation_id: str,
        messages: list[dict[str, Any]],
        model: str,
        top_k: int,
        temperature: float,
    ) -> dict[str, Any]:
        """Preserve a session-only transcript without regenerating its answers."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/conversations/import",
            json={
                "conversation_id": conversation_id,
                "messages": messages,
                "model": model,
                "top_k": top_k,
                "temperature": temperature,
            },
        )
        return result

    # ── Knowledge Bases ──────────────────────────────────────────────────────

    def knowledge_bases(self) -> list[dict[str, Any]]:
        """List all knowledge bases with their document counts."""
        result: list[dict[str, Any]] = self.request("GET", "/api/v1/knowledge-bases")
        return result

    def create_knowledge_base(self, name: str, description: str = "") -> dict[str, Any]:
        """Create a new, empty knowledge base."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/knowledge-bases",
            json={"name": name, "description": description},
        )
        return result

    def update_knowledge_base(self, knowledge_base_id: str, **fields: Any) -> dict[str, Any]:
        """Rename or update the description of a knowledge base."""
        result: dict[str, Any] = self.request(
            "PATCH",
            f"/api/v1/knowledge-bases/{knowledge_base_id}",
            json=fields,
        )
        return result

    def delete_knowledge_base(self, knowledge_base_id: str) -> None:
        """Delete a knowledge base; documents stay in the library."""
        self.request("DELETE", f"/api/v1/knowledge-bases/{knowledge_base_id}")

    def add_document_to_kb(self, knowledge_base_id: str, document_id: str) -> None:
        """Add a library document to a knowledge base."""
        self.request(
            "POST",
            f"/api/v1/knowledge-bases/{knowledge_base_id}/documents/{document_id}",
        )

    def remove_document_from_kb(self, knowledge_base_id: str, document_id: str) -> None:
        """Remove a document from a knowledge base without deleting the document."""
        self.request(
            "DELETE",
            f"/api/v1/knowledge-bases/{knowledge_base_id}/documents/{document_id}",
        )

    # ── Document Sources ─────────────────────────────────────────────────────

    def sources(self) -> list[dict[str, Any]]:
        """List all document sources."""
        result: list[dict[str, Any]] = self.request("GET", "/api/v1/sources")
        return result

    def create_source(
        self,
        name: str,
        path: str,
        knowledge_base_ids: list[str] | None = None,
        auto_sync: bool = False,
        sync_interval_minutes: int = 60,
        include_patterns: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
        on_delete: str = "remove",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Create a new document source pointing to a local directory."""
        result: dict[str, Any] = self.request(
            "POST",
            "/api/v1/sources",
            json={
                "name": name,
                "path": path,
                "knowledge_base_ids": knowledge_base_ids or [],
                "auto_sync": auto_sync,
                "sync_interval_minutes": sync_interval_minutes,
                "include_patterns": include_patterns or ["*"],
                "exclude_patterns": exclude_patterns or [],
                "on_delete": on_delete,
                "enabled": enabled,
            },
        )
        return result

    def update_source(self, source_id: str, **fields: Any) -> dict[str, Any]:
        """Update configuration of a document source."""
        result: dict[str, Any] = self.request("PATCH", f"/api/v1/sources/{source_id}", json=fields)
        return result

    def delete_source(self, source_id: str, remove_documents: bool = False) -> None:
        """Delete a document source."""
        self.request(
            "DELETE",
            f"/api/v1/sources/{source_id}",
            params={"remove_documents": remove_documents},
        )

    def sync_source(self, source_id: str) -> dict[str, Any]:
        """Manually trigger a synchronisation for one source."""
        result: dict[str, Any] = self.request("POST", f"/api/v1/sources/{source_id}/sync")
        return result

    def source_history(self, source_id: str) -> list[dict[str, Any]]:
        """Return the synchronisation history for one source."""
        result: list[dict[str, Any]] = self.request("GET", f"/api/v1/sources/{source_id}/history")
        return result
