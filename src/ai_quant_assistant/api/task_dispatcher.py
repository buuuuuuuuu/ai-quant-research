from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock, Thread
from typing import Any, Protocol

from ai_quant_assistant.storage.database import LocalDatabase

logger = logging.getLogger(__name__)


class DatasetTaskTarget(Protocol):
    datasets: tuple[str, ...]
    worker_name: str

    def available_capacity(self) -> int: ...

    def enqueue_task(self, task_id: str) -> bool: ...


class DailySignalTaskTarget(Protocol):
    def available_capacity(self) -> int: ...

    def enqueue_task(self, task_id: str) -> bool: ...


@dataclass
class _TickHook:
    name: str
    callback: Callable[[], None]
    interval_seconds: float
    last_run_at: float = 0.0


class UnifiedTaskDispatcher:
    """Single event-driven coordinator for persisted queued tasks.

    Replaces multiple independent polling threads with one thread that wakes
    immediately on task submission/completion and performs a single bounded
    read-only scan of ``operation_task`` per sweep.
    """

    def __init__(
        self,
        database: LocalDatabase,
        *,
        idle_interval_seconds: float = 30.0,
        retry_interval_seconds: float = 2.0,
        batch_limit: int = 64,
    ) -> None:
        self.database = database
        self.idle_interval_seconds = max(0.05, float(idle_interval_seconds))
        self.retry_interval_seconds = max(0.05, float(retry_interval_seconds))
        self.batch_limit = max(1, int(batch_limit))
        self._lock = Lock()
        self._dataset_targets: dict[str, DatasetTaskTarget] = {}
        self._daily_signal_target: DailySignalTaskTarget | None = None
        self._tick_hooks: list[_TickHook] = []
        self._stop = Event()
        self._wake = Event()
        self._retry_requested = False
        self._thread: Thread | None = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    def register_dataset_manager(self, manager: Any) -> None:
        with self._lock:
            for dataset in manager.datasets:
                if dataset in self._dataset_targets:
                    raise ValueError(f"dataset already registered with dispatcher: {dataset}")
                self._dataset_targets[dataset] = manager
        if hasattr(manager, "attach_dispatcher"):
            manager.attach_dispatcher(self)

    def register_daily_signal_manager(self, manager: Any) -> None:
        with self._lock:
            self._daily_signal_target = manager
        if hasattr(manager, "attach_dispatcher"):
            manager.attach_dispatcher(self)

    def register_tick(
        self,
        name: str,
        callback: Callable[[], None],
        *,
        interval_seconds: float = 30.0,
    ) -> None:
        with self._lock:
            self._tick_hooks.append(
                _TickHook(
                    name=name,
                    callback=callback,
                    interval_seconds=max(0.1, float(interval_seconds)),
                )
            )

    def notify(self) -> None:
        self._wake.set()

    def request_retry(self) -> None:
        with self._lock:
            self._retry_requested = True

    def _consume_retry_requested(self) -> bool:
        with self._lock:
            flag = self._retry_requested
            self._retry_requested = False
            return flag

    def _run_due_ticks(self, now: float) -> float | None:
        with self._lock:
            hooks = list(self._tick_hooks)
        next_due: float | None = None
        for hook in hooks:
            elapsed = now - hook.last_run_at
            if hook.last_run_at == 0.0 or elapsed >= hook.interval_seconds:
                hook.last_run_at = now
                try:
                    hook.callback()
                except Exception:
                    logger.exception("unified dispatcher tick failed: %s", hook.name)
                remaining = hook.interval_seconds
            else:
                remaining = hook.interval_seconds - elapsed
            if next_due is None or remaining < next_due:
                next_due = remaining
        return next_due

    def sweep(self) -> bool:
        """Scan queued tasks once and dispatch to eligible workers.

        Returns True when queued tasks remain (e.g. a worker slot is busy)
        so the coordinator retries on the short interval.
        """
        if not self.database.path.is_file() or self._stop.is_set():
            return False

        self._run_due_ticks(time.monotonic())

        with self._lock:
            dataset_targets = dict(self._dataset_targets)
            daily_target = self._daily_signal_target

        any_capacity = (daily_target is not None and daily_target.available_capacity() > 0) or any(
            target.available_capacity() > 0 for target in set(dataset_targets.values())
        )
        if not any_capacity:
            return True

        with self.database.connect(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT task_id, task_type,
                       json_extract_string(spec_json, '$.dataset') AS dataset,
                       json_extract_string(spec_json, '$.research_type') AS research_type
                FROM operation_task
                WHERE status = 'queued'
                ORDER BY created_at, task_id
                LIMIT ?
                """,
                [self.batch_limit],
            ).fetchall()

        pending_unclaimed = False
        for task_id, task_type, dataset, research_type in rows:
            if task_type == "backtest" and research_type == "daily_signal":
                if daily_target is None:
                    continue
                if daily_target.available_capacity() <= 0:
                    pending_unclaimed = True
                    continue
                if not daily_target.enqueue_task(task_id):
                    pending_unclaimed = True
                continue

            if dataset and dataset in dataset_targets:
                target = dataset_targets[dataset]
                if target.available_capacity() <= 0:
                    pending_unclaimed = True
                    continue
                if not target.enqueue_task(task_id):
                    pending_unclaimed = True

        return pending_unclaimed

    def _next_wait_seconds(self, has_pending: bool) -> float:
        wait_seconds = self.retry_interval_seconds if has_pending else self.idle_interval_seconds
        with self._lock:
            hooks = list(self._tick_hooks)
        now = time.monotonic()
        for hook in hooks:
            if hook.last_run_at == 0.0:
                return min(wait_seconds, 0.1)
            remaining = max(0.05, hook.interval_seconds - (now - hook.last_run_at))
            if remaining < wait_seconds:
                wait_seconds = remaining
        return wait_seconds

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            self._retry_requested = False

            def loop() -> None:
                while not self._stop.is_set():
                    self._wake.clear()
                    has_pending = False
                    try:
                        has_pending = self.sweep()
                    except Exception:
                        logger.exception("unified task dispatcher sweep failed")
                    if self._stop.is_set():
                        break
                    has_pending = has_pending or self._consume_retry_requested()
                    wait_seconds = self._next_wait_seconds(has_pending)
                    self._wake.wait(wait_seconds)

            self._thread = Thread(target=loop, daemon=True, name="unified-task-dispatch")
            self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3)
            self._thread = None
