"""Periodic background scheduler for automatic document source synchronisation."""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from rag.sync.engine import sync_source

logger = logging.getLogger(__name__)


@dataclass
class SyncScheduler:
    """Run automatic source syncs in the background."""

    _task: asyncio.Task | None = field(default=None, init=False)
    _source_locks: dict[UUID, asyncio.Lock] = field(default_factory=dict, init=False)
    _sync_tasks: set[asyncio.Task] = field(default_factory=set, init=False)

    def source_lock(self, source_id: UUID) -> asyncio.Lock:
        """Return a per-source lock, creating it on first access."""
        if source_id not in self._source_locks:
            self._source_locks[source_id] = asyncio.Lock()
        return self._source_locks[source_id]

    async def start(self, services: Services) -> None:  # type: ignore[name-defined]  # noqa: F821
        """Start the background scheduling loop."""
        self._task = asyncio.create_task(self._loop(services), name="sync-scheduler")
        logger.info("sync_scheduler_started")

    async def stop(self) -> None:
        """Cancel the scheduling loop and wait for it to finish."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
            logger.info("sync_scheduler_stopped")
        # Drain complete syncs rather than cancelling an atomic file write that
        # is still running in a worker thread while the instance lock is released.
        await asyncio.gather(*self._sync_tasks, return_exceptions=True)
        self._sync_tasks.clear()

    async def trigger(self, source_id: UUID, services: Services) -> None:  # noqa: F821
        """Manually trigger a sync for one source (acquires per-source lock)."""

        source = services.source_store.get(source_id)
        if source is None:
            return
        if services.settings.auth_enabled:
            from pathlib import Path

            services = services.for_owner(source.owner_id)
            services.authorize_source_path(Path(source.path))
            for kb_id in source.knowledge_base_ids:
                services.require_write(services.kb_store, kb_id)
        async with self.source_lock(source_id):
            source = services.source_store.get(source_id)
            if source is None:
                return
            if services.settings.auth_enabled:
                services.authorize_source_path(Path(source.path))
            event = await sync_source(
                source,
                services.registry,
                services.sync_records,
                services.sync_history,
                services.kb_store,
                services.ollama,
                services.qdrant,
                services.settings,
            )
            updated = source.model_copy(
                update={
                    "last_synced_at": event.finished_at,
                    "last_sync_status": event.status,
                    "last_sync_error": event.error,
                    "updated_at": event.finished_at,
                }
            )
            services.source_store.save(updated)

    async def _loop(self, services: Services) -> None:  # noqa: F821
        """Check every minute whether any source is due for auto-sync."""
        while True:
            await asyncio.sleep(60)
            try:
                now = datetime.now(UTC)
                for source in services.source_store.list():
                    if not source.enabled or not source.auto_sync:
                        continue
                    if source.last_synced_at is None:
                        due = True
                    else:
                        due = now >= source.last_synced_at + timedelta(
                            minutes=source.sync_interval_minutes
                        )
                    if due and not self.source_lock(source.source_id).locked():
                        task = asyncio.create_task(
                            self.trigger(source.source_id, services),
                            name=f"auto-sync-{source.source_id}",
                        )
                        self._sync_tasks.add(task)
                        task.add_done_callback(self._sync_finished)
            except Exception as exc:
                logger.warning("sync_scheduler_error", extra={"error": str(exc)})

    def _sync_finished(self, task: asyncio.Task) -> None:
        self._sync_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning(
                "auto_sync_failed", extra={"error_type": type(task.exception()).__name__}
            )
