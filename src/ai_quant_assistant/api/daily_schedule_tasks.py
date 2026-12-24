"""Bounded background scheduler for persisted daily data updates."""

from __future__ import annotations

import logging
from threading import Thread
from typing import Any

from ai_quant_assistant.api.managed_stock_tasks import ManagedStockTaskManager
from ai_quant_assistant.storage.daily_schedule import DailySyncScheduleService

logger = logging.getLogger(__name__)


class DailySyncScheduler(ManagedStockTaskManager):
    """Polls persisted daily schedule slots and dispatches queued sync tasks."""

    service: DailySyncScheduleService

    def __init__(
        self,
        service: DailySyncScheduleService,
        *,
        poll_interval_seconds: float = 15.0,
    ) -> None:
        super().__init__(service, datasets=(service.dataset,), worker_name="daily-schedule")
        self.poll_interval_seconds = max(1.0, float(poll_interval_seconds))

    def submit_manual(
        self,
        *,
        confirm: bool,
        actor: str,
        targets: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        task, _ = self.service.request_manual_run(
            confirm=confirm, actor=actor, targets=targets, force=force
        )
        if task["status"] == "queued":
            self.dispatch()
        return task

    def dispatch(self) -> None:
        if self.service.database.path.is_file() and not self.stop.is_set():
            self.service.tick()
        super().dispatch()

    def start(self) -> None:
        def poll() -> None:
            while not self.stop.is_set():
                try:
                    self.dispatch()
                except Exception:  # noqa: BLE001
                    logger.exception("%s queue dispatch failed", self.worker_name)
                self.stop.wait(self.poll_interval_seconds)

        self.thread = Thread(target=poll, daemon=True, name=f"{self.worker_name}-dispatch")
        self.thread.start()
