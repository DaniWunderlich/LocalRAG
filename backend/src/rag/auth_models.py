"""Public account schemas; password hashes and stored token digests stay private."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class AuthInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Login(AuthInput):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(max_length=1024, repr=False)


class UserCreate(AuthInput):
    username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$")
    password: SecretStr = Field(min_length=15, max_length=1024, repr=False)
    is_admin: bool = False
    source_roots: list[str] = Field(default_factory=list, max_length=20)


class UserUpdate(AuthInput):
    enabled: bool | None = None
    is_admin: bool | None = None
    password: SecretStr | None = Field(default=None, min_length=15, max_length=1024, repr=False)
    source_roots: list[str] | None = Field(default=None, max_length=20)


class UserInfo(BaseModel):
    user_id: UUID
    username: str
    is_admin: bool
    enabled: bool
    source_roots: list[str]
    created_at: datetime


class PasswordChange(AuthInput):
    current_password: SecretStr = Field(max_length=1024, repr=False)
    new_password: SecretStr = Field(min_length=15, max_length=1024, repr=False)


class Preferences(AuthInput):
    model: str | None = Field(default=None, max_length=200)
    top_k: int | None = Field(default=None, ge=1, le=20)
    temperature: float | None = Field(default=None, ge=0, le=1)
    language: str | None = Field(default=None, pattern=r"^(de|en)$")
    show_sources: bool | None = None


class TokenCreate(AuthInput):
    name: str = Field(default="API token", min_length=1, max_length=80)
    expires_days: int = Field(default=30, ge=1, le=90)


class TokenInfo(BaseModel):
    token_id: UUID
    name: str
    kind: str
    created_at: datetime
    expires_at: datetime


class Grant(BaseModel):
    access_token: str = Field(repr=False)
    token_id: UUID
    expires_at: datetime
    user: UserInfo
