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

    async def trigger(self, source_id: UUID, services: Services) -> None:  # noqa: F821
        """Manually trigger a sync for one source (acquires per-source lock)."""

        source = services.source_store.get(source_id)
        if source is None:
            return
        async with self.source_lock(source_id):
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
                        asyncio.create_task(
                            self.trigger(source.source_id, services),
                            name=f"auto-sync-{source.source_id}",
                        )
            except Exception as exc:
                logger.warning("sync_scheduler_error", extra={"error": str(exc)})
