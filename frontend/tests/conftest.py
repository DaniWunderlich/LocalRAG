"""Shared fixtures for all frontend tests.

The autouse fixture redirects BackendClient.stream_message to the existing
send_message endpoint so tests that patch send_message continue to work without
modification even though the UI now calls stream_message internally.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from api_client import BackendClient


@pytest.fixture(autouse=True)
def stream_message_uses_send_message(request: pytest.FixtureRequest):
    """Fallback: stream_message calls send_message when no streaming server is available.

    In the isolated test environment there is no real backend, so the streaming
    HTTP call would fail immediately.  This fixture replaces stream_message with
    a generator that delegates to send_message (already mocked by fake_backend or
    an individual test's patch.object) and wraps the result in SSE-like events.
    Tests that additionally patch send_message (e.g. delayed-send behaviour
    checks) automatically inherit their patch because the fallback calls
    self.send_message at invocation time, not at fixture-setup time.
    """

    if request.node.get_closest_marker("real_transport"):
        yield
        return

    def _fallback(
        self: BackendClient,
        conversation_id: str,
        message: str,
        request_id: str,
    ) -> Iterator[dict[str, Any]]:
        result = self.send_message(conversation_id, message, request_id)
        messages: list[dict[str, Any]] = result.get("messages", [])
        answer = messages[-1].get("content", "") if messages else ""
        if answer:
            yield {"type": "token", "content": answer}
        yield {"type": "done", "conversation": result}

    with patch.object(BackendClient, "stream_message", _fallback):
        yield
