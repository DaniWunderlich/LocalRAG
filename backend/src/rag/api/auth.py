"""Local account administration and revocable per-user bearer credentials."""

import asyncio
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Request, Response

from rag.auth_models import (
    Grant,
    Login,
    PasswordChange,
    Preferences,
    TokenCreate,
    TokenInfo,
    UserCreate,
    UserInfo,
    UserUpdate,
)
from rag.errors import AppError

router = APIRouter(prefix="/api/v1/auth", tags=["accounts"])


def store(request: Request):
    bundle = request.app.state.services
    if not bundle.settings.auth_enabled or bundle.accounts is None:
        raise AppError("Server accounts are disabled.", 404, "auth_disabled")
    return bundle.accounts


def principal(request: Request, admin: bool = False):
    user = getattr(request.state, "principal", None)
    if not user or user.kind not in {"user", "operator"} or user.user_id is None:
        raise AppError("Authentication is required.", 401, "unauthorized")
    if admin and not user.is_admin:
        raise AppError("Administrator access is required.", 403, "admin_required")
    return user


def validate_roots(roots: list[str] | None) -> None:
    if roots is not None and any(not Path(root).is_absolute() for root in roots):
        raise AppError("Source roots must be absolute server paths.", 422, "invalid_source_roots")


@router.post("/login", response_model=Grant)
async def login(payload: Login, request: Request) -> Grant:
    accounts = store(request)
    peer = request.client.host if request.client else "local"
    return await asyncio.to_thread(
        accounts.authenticate,
        payload.username,
        payload.password.get_secret_value(),
        peer,
        request.app.state.services.settings.auth_session_hours,
    )


@router.get("/me", response_model=UserInfo)
async def me(request: Request) -> UserInfo:
    return store(request).user(principal(request).user_id)


@router.post("/logout", status_code=204)
async def logout(request: Request) -> Response:
    store(request).revoke(
        principal(request).user_id, raw=request.headers.get("authorization", "").partition(" ")[2]
    )
    return Response(status_code=204)


@router.get("/users", response_model=list[UserInfo])
async def users(request: Request) -> list[UserInfo]:
    principal(request, admin=True)
    return store(request).users()


@router.get("/directory")
async def directory(request: Request) -> list[dict[str, str]]:
    principal(request)
    return [
        {"user_id": str(user.user_id), "username": user.username}
        for user in store(request).users()
        if user.enabled
    ]


@router.post("/users", response_model=UserInfo, status_code=201)
async def create_user(payload: UserCreate, request: Request) -> UserInfo:
    principal(request, admin=True)
    validate_roots(payload.source_roots)
    return await asyncio.to_thread(store(request).create, payload)


@router.patch("/users/{user_id}", response_model=UserInfo)
async def update_user(user_id: UUID, payload: UserUpdate, request: Request) -> UserInfo:
    principal(request, admin=True)
    validate_roots(payload.source_roots)
    return await asyncio.to_thread(store(request).update, user_id, payload)


@router.post("/password", status_code=204)
async def password(payload: PasswordChange, request: Request) -> Response:
    accounts, who = store(request), principal(request)
    if not await asyncio.to_thread(
        accounts.check_password, who.user_id, payload.current_password.get_secret_value()
    ):
        raise AppError("Current password is incorrect.", 401, "invalid_password")
    await asyncio.to_thread(accounts.update, who.user_id, UserUpdate(password=payload.new_password))
    return Response(status_code=204)


@router.get("/preferences", response_model=Preferences)
async def get_preferences(request: Request) -> Preferences:
    return store(request).preferences(principal(request).user_id)


@router.put("/preferences", response_model=Preferences)
async def put_preferences(payload: Preferences, request: Request) -> Preferences:
    return store(request).preferences(principal(request).user_id, payload)


@router.get("/tokens", response_model=list[TokenInfo])
async def tokens(request: Request) -> list[TokenInfo]:
    return store(request).tokens(principal(request).user_id)


@router.post("/tokens", response_model=Grant, status_code=201)
async def create_token(payload: TokenCreate, request: Request) -> Grant:
    return store(request).issue(
        principal(request).user_id, payload.name, "api", payload.expires_days * 86400
    )


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_token(token_id: UUID, request: Request) -> Response:
    store(request).revoke(principal(request).user_id, token_id=token_id)
    return Response(status_code=204)
