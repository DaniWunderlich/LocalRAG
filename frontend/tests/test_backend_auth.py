"""Internal application credentials stay at the server-side HTTP boundary."""

from unittest.mock import patch

import httpx
import pytest

from api_client import BackendClient, BackendError

pytestmark = pytest.mark.real_transport


def test_internal_token_is_sent_for_json_stream_and_export(monkeypatch: pytest.MonkeyPatch) -> None:
    token = "synthetic-internal-token"
    monkeypatch.setenv("INTERNAL_API_TOKEN", token)
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, text='data: {"type":"done","conversation":{}}\n\n')
        if request.url.path.endswith("/export"):
            return httpx.Response(200, text="# Export")
        return httpx.Response(200, json=[])

    real_client = httpx.Client
    with patch(
        "api_client.httpx.Client",
        side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs),
    ):
        client = BackendClient()
        assert client.documents() == []
        assert list(client.stream_message("chat", "hello", "request"))[-1]["type"] == "done"
        assert client.export_conversation("chat", "markdown") == "# Export"
    assert len(seen) == 3 and all(
        request.headers["Authorization"] == f"Bearer {token}" for request in seen
    )
    assert all(
        token not in str(request.url) and token not in request.content.decode() for request in seen
    )


def test_streaming_auth_failure_is_actionable_without_exposing_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INTERNAL_API_TOKEN", "synthetic-internal-token")
    real_client = httpx.Client
    transport = httpx.MockTransport(
        lambda request: httpx.Response(401, json={"detail": "A valid bearer token is required."})
    )
    with (
        patch(
            "api_client.httpx.Client",
            side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
        ),
        pytest.raises(BackendError, match="bearer token"),
    ):
        list(BackendClient().stream_message("chat", "question", "request"))
