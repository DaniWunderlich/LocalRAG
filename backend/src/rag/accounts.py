"""SQLite accounts, Argon2id passwords and revocable opaque credentials."""

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from rag.auth_models import Grant, Preferences, TokenInfo, UserCreate, UserInfo, UserUpdate
from rag.errors import AppError


@dataclass(frozen=True)
class Principal:
    kind: str
    user_id: UUID | None = None
    is_admin: bool = False


@lru_cache(maxsize=1)
def password_tools() -> tuple[PasswordHasher, str]:
    hasher = PasswordHasher()
    return hasher, hasher.hash("unused dummy password for unknown accounts")


class AccountStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._password_lock = threading.RLock()
        with self.connect() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in {0, 1}:
                raise AppError("Unsupported account database version.", 409, "account_version")
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL,
                    enabled INTEGER NOT NULL, source_roots TEXT NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS tokens (
                    token_id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(user_id), name TEXT NOT NULL,
                    kind TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS preferences (
                    user_id TEXT PRIMARY KEY REFERENCES users(user_id), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS login_attempts (key TEXT PRIMARY KEY, attempts INTEGER NOT NULL, started INTEGER NOT NULL);
                PRAGMA user_version=1;
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def public(row) -> UserInfo:
        return UserInfo(
            user_id=row["user_id"],
            username=row["username"],
            is_admin=bool(row["is_admin"]),
            enabled=bool(row["enabled"]),
            source_roots=json.loads(row["source_roots"]),
            created_at=datetime.fromtimestamp(row["created_at"], UTC),
        )

    def users(self) -> list[UserInfo]:
        with self.connect() as db:
            return [self.public(row) for row in db.execute("SELECT * FROM users ORDER BY username")]

    def user(self, user_id: UUID) -> UserInfo | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM users WHERE user_id=?", (str(user_id),)).fetchone()
        return self.public(row) if row else None

    def meta(self, key: str, value: str | None = None) -> str | None:
        with self.connect() as db:
            if value is not None:
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def create(self, request: UserCreate) -> UserInfo:
        with self._password_lock:
            encoded = password_tools()[0].hash(request.password.get_secret_value())
        user_id = uuid4()
        try:
            with self.connect() as db:
                db.execute(
                    "INSERT INTO users VALUES (?,?,?,?,?,?,?)",
                    (
                        str(user_id),
                        request.username.casefold(),
                        encoded,
                        int(request.is_admin),
                        1,
                        json.dumps(request.source_roots),
                        int(time.time()),
                    ),
                )
        except sqlite3.IntegrityError:
            raise AppError("This username is already in use.", 409, "username_exists") from None
        return self.user(user_id)

    def update(self, user_id: UUID, request: UserUpdate) -> UserInfo:
        encoded = None
        if request.password is not None:
            with self._password_lock:
                encoded = password_tools()[0].hash(request.password.get_secret_value())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM users WHERE user_id=?", (str(user_id),)).fetchone()
            if not row:
                raise AppError("User not found.", 404, "user_not_found")
            enabled = bool(row["enabled"]) if request.enabled is None else request.enabled
            admin = bool(row["is_admin"]) if request.is_admin is None else request.is_admin
            if (
                row["is_admin"]
                and row["enabled"]
                and not (enabled and admin)
                and (
                    db.execute(
                        "SELECT COUNT(*) FROM users WHERE enabled=1 AND is_admin=1"
                    ).fetchone()[0]
                    <= 1
                )
            ):
                raise AppError("Keep at least one enabled administrator.", 409, "last_admin")
            roots = (
                request.source_roots
                if request.source_roots is not None
                else json.loads(row["source_roots"])
            )
            db.execute(
                "UPDATE users SET enabled=?, is_admin=?, source_roots=?, password_hash=? WHERE user_id=?",
                (
                    int(enabled),
                    int(admin),
                    json.dumps(roots),
                    encoded or row["password_hash"],
                    str(user_id),
                ),
            )
            if encoded or not enabled or admin != bool(row["is_admin"]):
                db.execute("DELETE FROM tokens WHERE user_id=?", (str(user_id),))
        return self.user(user_id)

    def check_password(self, user_id: UUID, password: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT password_hash FROM users WHERE user_id=? AND enabled=1", (str(user_id),)
            ).fetchone()
        with self._password_lock:
            try:
                return bool(row and password_tools()[0].verify(row[0], password))
            except VerificationError, InvalidHashError:
                return False

    def authenticate(self, username: str, password: str, peer: str, hours: int) -> Grant:
        now = int(time.time())
        keys = ("user:" + username.casefold(), "peer:" + peer)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_attempts WHERE started<?", (now - 60,))
            if db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] > 10000:
                raise AppError("Login is busy. Retry later.", 429, "login_throttled")
            for key, limit in zip(keys, (10, 60), strict=True):
                row = db.execute(
                    "SELECT attempts FROM login_attempts WHERE key=?", (key,)
                ).fetchone()
                if row and row[0] >= limit:
                    raise AppError(
                        "Too many login attempts. Retry in a minute.", 429, "login_throttled"
                    )
                db.execute(
                    "INSERT INTO login_attempts VALUES (?,1,?) ON CONFLICT(key) DO UPDATE SET attempts=attempts+1",
                    (key, now),
                )
            row = db.execute(
                "SELECT * FROM users WHERE username=?", (username.casefold(),)
            ).fetchone()
        with self._password_lock:
            hasher, dummy = password_tools()
            try:
                valid = hasher.verify(row["password_hash"] if row else dummy, password)
            except VerificationError, InvalidHashError:
                valid = False
            if not row or not valid or not row["enabled"]:
                raise AppError("Invalid username or password.", 401, "invalid_login")
            verified_hash = row["password_hash"]
            if hasher.check_needs_rehash(verified_hash):
                replacement = hasher.hash(password)
                with self.connect() as db:
                    changed = db.execute(
                        "UPDATE users SET password_hash=? WHERE user_id=? AND password_hash=?",
                        (replacement, row["user_id"], verified_hash),
                    ).rowcount
                if not changed:
                    raise AppError("Sign in again.", 401, "invalid_login")
                verified_hash = replacement
        with self.connect() as db:
            db.execute("DELETE FROM login_attempts WHERE key=?", (keys[0],))
        return self.issue(
            UUID(row["user_id"]),
            "Browser session",
            "web",
            hours * 3600,
            expected_hash=verified_hash,
        )

    def issue(
        self, user_id: UUID, name: str, kind: str, seconds: int, *, expected_hash: str | None = None
    ) -> Grant:
        now = int(time.time())
        token, token_id = secrets.token_urlsafe(32), uuid4()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM users WHERE user_id=? AND enabled=1", (str(user_id),)
            ).fetchone()
            if not row or (expected_hash is not None and row["password_hash"] != expected_hash):
                raise AppError("Sign in again.", 401, "invalid_login")
            user = self.public(row)
            db.execute("DELETE FROM tokens WHERE expires_at<=?", (now,))
            if (
                db.execute(
                    "SELECT COUNT(*) FROM tokens WHERE user_id=?", (str(user_id),)
                ).fetchone()[0]
                >= 100
            ):
                raise AppError("Revoke unused tokens before creating another.", 429, "token_limit")
            db.execute(
                "INSERT INTO tokens VALUES (?,?,?,?,?,?,?)",
                (
                    str(token_id),
                    hashlib.sha256(token.encode()).hexdigest(),
                    str(user_id),
                    name,
                    kind,
                    now,
                    now + seconds,
                ),
            )
        return Grant(
            access_token=token,
            token_id=token_id,
            expires_at=datetime.fromtimestamp(now + seconds, UTC),
            user=user,
        )

    def resolve(self, token: str) -> Principal | None:
        if not token or len(token) > 512:
            return None
        with self.connect() as db:
            row = db.execute(
                "SELECT users.* FROM tokens JOIN users USING(user_id) WHERE token_hash=? AND expires_at>? AND enabled=1",
                (hashlib.sha256(token.encode()).hexdigest(), int(time.time())),
            ).fetchone()
        return Principal("user", UUID(row["user_id"]), bool(row["is_admin"])) if row else None

    def tokens(self, user_id: UUID) -> list[TokenInfo]:
        with self.connect() as db:
            return [
                TokenInfo(
                    token_id=row["token_id"],
                    name=row["name"],
                    kind=row["kind"],
                    created_at=datetime.fromtimestamp(row["created_at"], UTC),
                    expires_at=datetime.fromtimestamp(row["expires_at"], UTC),
                )
                for row in db.execute(
                    "SELECT * FROM tokens WHERE user_id=? AND expires_at>? ORDER BY created_at",
                    (str(user_id), int(time.time())),
                )
            ]

    def revoke(self, user_id: UUID, token_id: UUID | None = None, raw: str | None = None) -> None:
        with self.connect() as db:
            if token_id is not None:
                db.execute(
                    "DELETE FROM tokens WHERE user_id=? AND token_id=?",
                    (str(user_id), str(token_id)),
                )
            elif raw is not None:
                db.execute(
                    "DELETE FROM tokens WHERE user_id=? AND token_hash=?",
                    (str(user_id), hashlib.sha256(raw.encode()).hexdigest()),
                )
            else:
                db.execute("DELETE FROM tokens WHERE user_id=?", (str(user_id),))

    def preferences(self, user_id: UUID, value: Preferences | None = None) -> Preferences:
        with self.connect() as db:
            if value is not None:
                db.execute(
                    "INSERT OR REPLACE INTO preferences VALUES (?,?)",
                    (str(user_id), value.model_dump_json()),
                )
            row = db.execute(
                "SELECT value FROM preferences WHERE user_id=?", (str(user_id),)
            ).fetchone()
        return Preferences.model_validate_json(row[0]) if row else Preferences()
