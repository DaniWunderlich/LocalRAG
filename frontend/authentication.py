"""Cookie login and ownership-bound Gradio callbacks for private server mode."""

import inspect
import json
import os
import secrets
import time
from contextlib import suppress
from datetime import UTC, datetime
from functools import wraps
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

import gradio as gr
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from api_client import BackendClient, BackendError
from identity import api_identity

COOKIE = "localrag_session"
CSRF = "localrag_csrf"


def secure_cookie() -> bool:
    return os.environ.get("AUTH_COOKIE_SECURE", "true").casefold() not in {
        "false",
        "0",
        "no",
        "off",
    }


def bind_identity(fn, check_uploads=None):
    from workspace import Session

    def invoke(request, args):
        token = request.cookies.get(COOKIE, "") if request else ""
        user = request.username if request else None
        if not token or not user:
            raise gr.Error("Sign in again before continuing.")
        for value in args:
            if isinstance(value, Session):
                if value.auth_user_id is not None and value.auth_user_id != user:
                    raise gr.Error(
                        "This browser session belongs to another account. Reload the page."
                    )
                value.auth_user_id = user
            elif check_uploads:
                check_uploads(value, user)
        return token

    if inspect.isgeneratorfunction(fn):

        @wraps(fn)
        def wrapped(request, *args, **kwargs):
            token = invoke(request, args)
            iterator = fn(*args, **kwargs)
            try:
                while True:
                    with api_identity(token):
                        try:
                            item = next(iterator)
                        except StopIteration:
                            return
                    yield item
            finally:
                with api_identity(token):
                    iterator.close()
    else:

        @wraps(fn)
        def wrapped(request, *args, **kwargs):
            token = invoke(request, args)
            with api_identity(token):
                return fn(*args, **kwargs)

    signature = inspect.signature(fn)
    wrapped.__signature__ = signature.replace(
        parameters=[
            inspect.Parameter(
                "_auth_request", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=gr.Request
            ),
            *signature.parameters.values(),
        ]
    )
    wrapped.__annotations__ = {**getattr(fn, "__annotations__", {}), "_auth_request": gr.Request}
    return wrapped


def configure_auth(app: FastAPI, demo: gr.Blocks):
    uploads = {}
    sessions = {}
    events = {}
    upload_ids = {}
    root = Path(os.environ.get("GRADIO_TEMP_DIR", "")).resolve()

    def check_uploads(value, user):
        if isinstance(value, dict):
            for item in value.values():
                check_uploads(item, user)
        elif isinstance(value, (list, tuple)):
            for item in value:
                check_uploads(item, user)
        elif isinstance(value, str):
            path = Path(value)
            if path.is_absolute() and path.resolve().is_relative_to(root):
                entry = uploads.get(str(path.resolve()))
                if not entry or user not in entry[0]:
                    raise gr.Error(
                        "This upload is unavailable for your account. Attach the file again."
                    )

    for function in demo.fns.values():
        if function.fn is not None:
            function.fn = bind_identity(function.fn, check_uploads)
    client = BackendClient()

    def backend(request: Request, method: str, path: str, **kwargs):
        with api_identity(request.cookies.get(COOKIE, "")):
            return client.request(method, path, **kwargs)

    def identity(request: Request):
        if hasattr(request.state, "account"):
            return request.state.account
        try:
            account = backend(request, "GET", "/api/v1/auth/me")
        except BackendError:
            account = None
        request.state.account = account
        return account

    def dependency(request: Request) -> str | None:
        account = identity(request)
        return account["user_id"] if account else None

    def page(body: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>LocalRAG account</title><style>body{font:16px system-ui;max-width:760px;margin:3rem auto;padding:1rem;background:#faf9f6;color:#232c28}input,button,textarea,select{font:inherit;margin:.3rem;padding:.5rem}label{display:block}fieldset{margin:1rem 0}pre{white-space:pre-wrap;overflow-wrap:anywhere}a{color:#245b49}</style><body><h1>LocalRAG</h1>'
            + body
            + "</body></html>",
            status_code=status,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            },
        )

    def nonce(request: Request) -> str:
        if not hasattr(request.state, "csrf_nonce"):
            request.state.csrf_nonce = request.cookies.get(CSRF) or secrets.token_urlsafe(32)
        return request.state.csrf_nonce

    def csrf_form(request: Request) -> str:
        return (
            '<input type="hidden" name="csrf" value="' + escape(nonce(request), quote=True) + '">'
        )

    def set_csrf(response: Response, request: Request) -> Response:
        response.set_cookie(
            CSRF, nonce(request), httponly=True, secure=secure_cookie(), samesite="strict", path="/"
        )
        return response

    def valid_form(request: Request, form) -> bool:
        origin = request.headers.get("origin", "")
        parsed = urlsplit(origin)
        expected = urlsplit(str(request.base_url))
        return bool(
            parsed.scheme in {"http", "https"}
            and parsed.netloc == expected.netloc
            and not parsed.path
            and secrets.compare_digest(str(form.get("csrf", "")), request.cookies.get(CSRF, ""))
            and request.cookies.get(CSRF)
        )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path == "/" and not identity(request):
            return RedirectResponse("/login", status_code=303)
        resource_owner = None
        if request.url.path.startswith("/gradio_api/"):
            account = identity(request)
            if not account:
                return Response(status_code=401)
            resource_owner = account["user_id"]
            relative = request.url.path.removeprefix("/gradio_api/")
            # The browser uses the queue API. Disable alternate public polling
            # and unused media routes, which have independent event caches.
            if relative.startswith(("call/", "stream/")):
                return Response(status_code=404)
            values = {}
            if request.method == "POST" and request.headers.get("content-type", "").startswith(
                "application/json"
            ):
                try:
                    values = await request.json()
                except ValueError:
                    return Response(status_code=400)
                if not isinstance(values, dict):
                    return Response(status_code=400)
            session_hash = values.get("session_hash") or request.query_params.get("session_hash")
            if relative.startswith("heartbeat/"):
                session_hash = relative.split("/", 1)[1]
            now = time.time()
            for mapping in (sessions, events, upload_ids):
                for key in list(mapping):
                    if mapping[key][1] < now - 86400:
                        mapping.pop(key, None)

            def bind(mapping, key):
                if not isinstance(key, str) or not key or len(key) > 200:
                    return False
                existing = mapping.get(key)
                if existing and existing[0] != resource_owner:
                    return False
                if not existing and len(mapping) >= 10000:
                    return False
                mapping[key] = (resource_owner, now)
                return True

            if session_hash is not None and not bind(sessions, session_hash):
                return Response(status_code=403)
            event_id = values.get("event_id")
            if event_id and (event_id not in events or events[event_id][0] != resource_owner):
                return Response(status_code=403)
            upload_id = request.query_params.get("upload_id")
            if upload_id and not bind(upload_ids, upload_id):
                return Response(status_code=403)
        if "/file/" in request.url.path:
            return Response(status_code=403)
        if "/file=" in request.url.path:
            # Runtime uploads/exports are private. Only the application's exact
            # public icon bytes may use Gradio's shared cache-serving route.
            from hashlib import sha256

            path = Path(unquote(request.url.path.split("/file=", 1)[1])).resolve()
            assets = Path(__file__).parent / "assets"
            original = assets / path.name
            root = Path(os.environ.get("GRADIO_TEMP_DIR", "")).resolve()
            allowed = (
                (path.is_relative_to(root) or path.is_relative_to(assets.resolve()))
                and original.is_file()
                and path.is_file()
                and path.stat().st_size <= 65536
            )
            if (
                not allowed
                or sha256(path.read_bytes()).digest() != sha256(original.read_bytes()).digest()
            ):
                return Response(status_code=403)
        response = await call_next(request)
        if (
            request.url.path.endswith("/queue/join")
            and response.status_code == 200
            and resource_owner
        ):
            body = b"".join([part async for part in response.body_iterator])
            event_id = json.loads(body).get("event_id")
            if event_id:
                events[event_id] = (resource_owner, time.time())
            response = Response(
                body,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )
        if (
            request.method == "POST"
            and request.url.path.endswith("/upload")
            and response.status_code == 200
        ):
            account = identity(request)
            body = b"".join([part async for part in response.body_iterator])
            if account:
                now = time.time()
                for key in list(uploads):
                    if uploads[key][1] < now - 86400:
                        uploads.pop(key, None)
                if len(uploads) >= 10000:
                    return Response("Upload capacity reached. Retry later.", status_code=429)
                for filename in json.loads(body):
                    path = str(Path(filename).resolve())
                    previous = uploads.get(path, (set(), now))[0]
                    uploads[path] = (previous | {account["user_id"]}, now)
            response = Response(
                body,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/login")
    def login_page(request: Request):
        return set_csrf(
            page(
                '<h2>Sign in / Anmelden</h2><form method="post">'
                + csrf_form(request)
                + '<label>Username / Benutzername <input name="username" autocomplete="username" required maxlength="64"></label><label>Password / Passwort <input name="password" type="password" autocomplete="current-password" required maxlength="1024"></label><button>Sign in / Anmelden</button></form>'
            ),
            request,
        )

    @app.post("/login")
    async def login_submit(request: Request):
        form = await request.form()
        if not valid_form(request, form):
            return page("Invalid form. Reload the login page.", 403)
        try:
            grant = client.request(
                "POST",
                "/api/v1/auth/login",
                json={
                    "username": str(form.get("username", "")),
                    "password": str(form.get("password", "")),
                },
            )
        except BackendError as exc:
            return page(escape(str(exc)) + ' <a href="/login">Sign in</a>', 401)
        response = RedirectResponse("/", status_code=303)
        expires = datetime.fromisoformat(grant["expires_at"].replace("Z", "+00:00"))
        response.set_cookie(
            COOKIE,
            grant["access_token"],
            httponly=True,
            secure=secure_cookie(),
            samesite="strict",
            path="/",
            max_age=max(1, int((expires - datetime.now(UTC)).total_seconds())),
        )
        return response

    @app.get("/logout")
    def logout_page(request: Request):
        return set_csrf(
            page(
                '<form method="post">'
                + csrf_form(request)
                + "<button>Sign out / Abmelden</button></form>"
            ),
            request,
        )

    @app.post("/logout")
    async def logout(request: Request):
        form = await request.form()
        if not valid_form(request, form):
            return page("Invalid form.", 403)
        with suppress(BackendError):
            backend(request, "POST", "/api/v1/auth/logout")
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        response.delete_cookie(CSRF, path="/")
        return response

    @app.get("/account/export/{chat_id}")
    def export(request: Request, chat_id: UUID, format: Literal["markdown", "json"] = "markdown"):
        if not identity(request):
            return RedirectResponse("/login", status_code=303)
        try:
            with api_identity(request.cookies.get(COOKIE, "")):
                content = client.export_conversation(str(chat_id), format)
        except BackendError as exc:
            return page(escape(str(exc)), 404)
        return Response(
            content,
            media_type="application/json" if format == "json" else "text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="chat-{chat_id}.{"json" if format == "json" else "md"}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/account/document/{document_id}")
    def document_original(request: Request, document_id: UUID):
        if not identity(request):
            return RedirectResponse("/login", status_code=303)
        try:
            with api_identity(request.cookies.get(COOKIE, "")):
                content, headers = client.document_original(str(document_id))
            return Response(content, headers=headers)
        except BackendError:
            return page("Original unavailable.", 404)

    @app.get("/account")
    def account(request: Request):
        user = identity(request)
        if not user:
            return RedirectResponse("/login", status_code=303)
        body = (
            "<p>"
            + escape(user["username"])
            + ' · <a href="/">Workspace</a> · <a href="/logout">Sign out / Abmelden</a></p>'
        )

        def form(action: str, fields: str, label: str) -> str:
            return (
                '<form method="post" action="/account/action">'
                + csrf_form(request)
                + '<input type="hidden" name="action" value="'
                + action
                + '">'
                + fields
                + "<button>"
                + label
                + "</button></form>"
            )

        body += "<h2>Password / Passwort</h2>" + form(
            "password",
            '<label>Current password <input type="password" name="current_password" required></label><label>New password (15+ characters) <input type="password" name="new_password" minlength="15" required></label>',
            "Change password / Ändern",
        )
        body += "<h2>Personal API tokens / Persönliche API-Tokens</h2>" + form(
            "token",
            '<label>Name <input name="name" required maxlength="80"></label><label>Days / Tage <input name="expires_days" type="number" min="1" max="90" value="30"></label>',
            "Create token / Erstellen",
        )
        for item in backend(request, "GET", "/api/v1/auth/tokens"):
            body += form(
                "revoke",
                '<input type="hidden" name="token_id" value="'
                + item["token_id"]
                + '"><span>'
                + escape(item["name"] + " · " + item["expires_at"])
                + "</span>",
                "Revoke / Widerrufen",
            )
        directory = backend(request, "GET", "/api/v1/auth/directory")
        body += "<h2>Knowledge base sharing / KB-Freigaben</h2>"
        for kb in backend(request, "GET", "/api/v1/knowledge-bases"):
            if not kb.get("can_edit", True):
                continue
            fields = (
                '<input type="hidden" name="kb_id" value="'
                + kb["knowledge_base_id"]
                + '"><strong>'
                + escape(kb["name"])
                + "</strong>"
            )
            for other in directory:
                if other["user_id"] != user["user_id"]:
                    fields += (
                        '<label><input type="checkbox" name="shared_with" value="'
                        + other["user_id"]
                        + '"'
                        + (" checked" if other["user_id"] in kb.get("shared_with", []) else "")
                        + ">"
                        + escape(other["username"])
                        + "</label>"
                    )
            body += form("share", fields, "Save read access / Lesezugriff speichern")
        if user["is_admin"]:
            body += "<h2>Users / Benutzer</h2>" + form(
                "create_user",
                '<label>Username <input name="username" required></label><label>Password <input type="password" name="password" minlength="15" required></label><label><input type="checkbox" name="is_admin">Administrator</label><label>Allowed source roots, one per line <textarea name="source_roots"></textarea></label>',
                "Create user / Benutzer anlegen",
            )
            for other in backend(request, "GET", "/api/v1/auth/users"):
                fields = (
                    "<strong>"
                    + escape(other["username"])
                    + '</strong><input type="hidden" name="user_id" value="'
                    + other["user_id"]
                    + '">'
                )
                for key in ("enabled", "is_admin"):
                    fields += (
                        '<label><input type="checkbox" name="'
                        + key
                        + '"'
                        + (" checked" if other[key] else "")
                        + ">"
                        + key
                        + "</label>"
                    )
                fields += (
                    '<label>Reset password (optional) <input type="password" name="password" minlength="15"></label><label>Allowed source roots <textarea name="source_roots">'
                    + escape("\n".join(other["source_roots"]))
                    + "</textarea></label>"
                )
                body += form("update_user", fields, "Save user / Speichern")
        return set_csrf(page(body), request)

    @app.post("/account/action")
    async def action(request: Request):
        if not identity(request):
            return RedirectResponse("/login", status_code=303)
        values = await request.form()
        if not valid_form(request, values):
            return page("Invalid form.", 403)
        command = str(values.get("action", ""))
        try:
            if command == "password":
                backend(
                    request,
                    "POST",
                    "/api/v1/auth/password",
                    json={
                        key: str(values.get(key, ""))
                        for key in ("current_password", "new_password")
                    },
                )
                response = RedirectResponse("/login", status_code=303)
                response.delete_cookie(COOKIE)
                return response
            if command == "token":
                grant = backend(
                    request,
                    "POST",
                    "/api/v1/auth/tokens",
                    json={
                        "name": str(values.get("name", "")),
                        "expires_days": int(values.get("expires_days", 30)),
                    },
                )
                return page(
                    "<h2>Copy this token once / Token jetzt kopieren</h2><pre>"
                    + escape(grant["access_token"])
                    + '</pre><a href="/account">Account</a>'
                )
            if command == "revoke":
                backend(request, "DELETE", "/api/v1/auth/tokens/" + str(UUID(values["token_id"])))
            elif command == "share":
                backend(
                    request,
                    "PATCH",
                    "/api/v1/knowledge-bases/" + str(UUID(values["kb_id"])),
                    json={"shared_with": values.getlist("shared_with")},
                )
            elif command in {"create_user", "update_user"}:
                payload = {
                    "is_admin": "is_admin" in values,
                    "source_roots": [
                        line.strip()
                        for line in str(values.get("source_roots", "")).splitlines()
                        if line.strip()
                    ],
                }
                if values.get("password"):
                    payload["password"] = str(values["password"])
                if command == "create_user":
                    payload["username"] = str(values.get("username", ""))
                    backend(request, "POST", "/api/v1/auth/users", json=payload)
                else:
                    payload["enabled"] = "enabled" in values
                    backend(
                        request,
                        "PATCH",
                        "/api/v1/auth/users/" + str(UUID(values["user_id"])),
                        json=payload,
                    )
            else:
                return page("Unknown action.", 422)
        except (BackendError, ValueError, KeyError) as exc:
            return page(escape(str(exc)) + ' <a href="/account">Account</a>', 400)
        return RedirectResponse("/account", status_code=303)

    return dependency
