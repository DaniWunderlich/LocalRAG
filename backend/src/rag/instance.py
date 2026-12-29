"""An OS lock shared by the backend and offline maintenance commands."""

from pathlib import Path

import portalocker

from rag.errors import AppError


class InstanceLock:
    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.lock = portalocker.Lock(root / ".instance.lock", mode="a+b", timeout=0)

    def __enter__(self):
        try:
            self.lock.acquire()
        except portalocker.exceptions.LockException:
            raise AppError(
                "This data directory is in use. Stop the backend before maintenance.",
                409,
                "instance_in_use",
            ) from None
        return self

    def __exit__(self, *args):
        self.lock.release()
