"""One HTTP authentication boundary, including mounted MCP applications."""

import asyncio
import logging
from secrets import compare_digest
from urllib.parse import urlsplit

from pydantic import SecretStr
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from rag.accounts import Principal
from rag.config import Settings
from rag.scope import current_principal


def accepts_token(authorization: str, expected: SecretStr) -> bool:
    scheme, _, supplied = authorization.partition(" ")
    secret = expected.get_secret_value()
    return bool(
        secret
        and scheme.casefold() == "bearer"
        and len(supplied) <= 512
        and compare_digest(supplied.encode("utf-8"), secret.encode("utf-8"))
    )


class AccessBoundary:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app, self.settings = app, settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (
            self.settings.knowledge_service_enabled or self.settings.auth_enabled
        ):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path in {"/health/live", "/health/ready"} or (
            self.settings.auth_enabled and path == "/api/v1/auth/login"
        ):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        authorization = headers.get("authorization", "")
        integration = (
            path == "/mcp"
            or path.startswith("/mcp/")
            or path == "/api/v1/knowledge"
            or path.startswith("/api/v1/knowledge/")
        )
        principal = None
        bundle = scope["app"].state.services
        if len(headers.getlist("authorization")) == 1:
            if (
                integration
                and self.settings.knowledge_service_enabled
                and any(
                    accepts_token(authorization, token)
                    for token in (
                        self.settings.knowledge_service_token,
                        self.settings.knowledge_service_write_token,
                    )
                )
            ):
                principal = Principal("integration")
            elif not integration and accepts_token(authorization, self.settings.internal_api_token):
                owner = bundle.accounts.meta("legacy_owner") if bundle.accounts else None
                from uuid import UUID

                principal = Principal("operator", UUID(owner) if owner else None, True)
            elif self.settings.auth_enabled and bundle.accounts:
                scheme, _, value = authorization.partition(" ")
                if scheme.casefold() == "bearer":
                    principal = await asyncio.to_thread(bundle.accounts.resolve, value)
        if principal is None:
            await JSONResponse(
                {"detail": "A valid bearer token is required.", "code": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        if integration and not self.trusted_request(headers):
            await JSONResponse(
                {"detail": "Request host or origin is not allowed.", "code": "untrusted_origin"},
                status_code=403,
            )(scope, receive, send)
            return
        scope.setdefault("state", {})["principal"] = principal
        token = current_principal.set(principal)
        started = False

        async def track(message):
            nonlocal started
            started |= message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, track)
        except Exception as exc:
            if not self.settings.auth_enabled:
                raise
            logging.getLogger("rag").error(
                "server_request_failed", extra={"error_type": type(exc).__name__}
            )
            if not started:
                await JSONResponse(
                    {
                        "detail": "The operation failed. Check local storage and service availability.",
                        "code": "internal_error",
                    },
                    status_code=500,
                )(scope, receive, send)
        finally:
            current_principal.reset(token)

    def trusted_request(self, headers: Headers) -> bool:
        allowed = {
            host.strip("[]").casefold() for host in self.settings.knowledge_service_allowed_hosts
        }
        try:
            host = urlsplit("//" + headers.get("host", ""))
            if (
                not host.hostname
                or host.hostname.casefold() not in allowed
                or host.username
                or host.password
            ):
                return False
            origin = headers.get("origin")
            if origin is not None:
                parsed = urlsplit(origin)
                if (
                    parsed.scheme not in {"http", "https"}
                    or not parsed.hostname
                    or parsed.hostname.casefold() not in allowed
                    or parsed.username
                    or parsed.password
                    or parsed.path not in {"", "/"}
                    or parsed.query
                    or parsed.fragment
                ):
                    return False
        except ValueError:
            return False
        return True
