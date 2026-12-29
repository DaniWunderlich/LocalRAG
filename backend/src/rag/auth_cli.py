"""Offline account bootstrap/repair; passwords are read without echo."""

import argparse
import getpass
import sys

from pydantic import ValidationError

from rag.accounts import AccountStore
from rag.auth_models import UserCreate, UserUpdate
from rag.config import Settings
from rag.errors import AppError
from rag.instance import InstanceLock


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["create", "reset-password", "list"])
    parser.add_argument("username", nargs="?")
    parser.add_argument("--admin", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    with InstanceLock(settings.document_storage_path):
        accounts = AccountStore(settings.document_storage_path / "accounts.sqlite3")
        if args.command == "list":
            for user in accounts.users():
                print(
                    user.username,
                    user.user_id,
                    "admin" if user.is_admin else "user",
                    "enabled" if user.enabled else "disabled",
                )
            return
        if not args.username:
            parser.error("a username is required")
        from pydantic import SecretStr

        password = SecretStr(getpass.getpass("New password (at least 15 characters): "))
        if args.command == "create":
            if not accounts.users() and not args.admin:
                parser.error("the first account must be an administrator")
            user = accounts.create(
                UserCreate(username=args.username, password=password, is_admin=args.admin)
            )
            if accounts.meta("legacy_owner") is None:
                accounts.meta("legacy_owner", str(user.user_id))
        else:
            user = next(
                (user for user in accounts.users() if user.username == args.username.casefold()),
                None,
            )
            if user is None:
                parser.error("user not found")
            accounts.update(user.user_id, UserUpdate(password=password))
        print("Account saved:", user.username, user.user_id)


if __name__ == "__main__":
    try:
        main()
    except (AppError, ValidationError, OSError) as exc:
        print(
            exc.message
            if isinstance(exc, AppError)
            else "Account operation failed. Check the username, password length and storage permissions.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
