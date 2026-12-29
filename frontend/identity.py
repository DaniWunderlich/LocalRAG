"""Server-side per-invocation API credentials, never Gradio session state."""

import os
from contextlib import contextmanager
from contextvars import ContextVar

api_token: ContextVar[str] = ContextVar("localrag_api_token", default="")


def server_mode() -> bool:
    return os.environ.get("AUTH_ENABLED", "false").casefold() in {"true", "1", "yes", "on"}


@contextmanager
def api_identity(token: str):
    state = api_token.set(token)
    try:
        yield
    finally:
        api_token.reset(state)
