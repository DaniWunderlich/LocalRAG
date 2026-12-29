"""Offline account recovery uses the same durable store and revokes sessions."""

import sys

import pytest

from rag.accounts import AccountStore
from rag.auth_cli import main
from rag.config import Settings
from rag.errors import AppError
from rag.instance import InstanceLock


def test_offline_bootstrap_and_reset_revoke_existing_tokens(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, document_storage_path=tmp_path)
    monkeypatch.setattr("rag.auth_cli.Settings", lambda: settings)
    monkeypatch.setattr("rag.auth_cli.getpass.getpass", lambda _: "synthetic-initial-password")
    monkeypatch.setattr(sys, "argv", ["accounts", "create", "admin", "--admin"])
    main()
    store = AccountStore(tmp_path / "accounts.sqlite3")
    admin = store.users()[0]
    assert store.meta("legacy_owner") == str(admin.user_id)
    token = store.issue(admin.user_id, "Before reset", "api", 3600)
    monkeypatch.setattr("rag.auth_cli.getpass.getpass", lambda _: "synthetic-replacement-password")
    monkeypatch.setattr(sys, "argv", ["accounts", "reset-password", "admin"])
    main()
    assert store.resolve(token.access_token) is None
    assert store.check_password(admin.user_id, "synthetic-replacement-password")
    assert not store.check_password(admin.user_id, "synthetic-initial-password")


def test_offline_cli_rejects_live_storage_and_nonadmin_initial_user(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, document_storage_path=tmp_path)
    monkeypatch.setattr("rag.auth_cli.Settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["accounts", "list"])
    with InstanceLock(tmp_path), pytest.raises(AppError):
        main()
    monkeypatch.setattr("rag.auth_cli.getpass.getpass", lambda _: "synthetic-initial-password")
    monkeypatch.setattr(sys, "argv", ["accounts", "create", "alice"])
    with pytest.raises(SystemExit):
        main()
    assert AccountStore(tmp_path / "accounts.sqlite3").users() == []
