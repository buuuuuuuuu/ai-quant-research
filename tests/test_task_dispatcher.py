from __future__ import annotations

import time
from threading import Event

import pytest

from ai_quant_assistant.api.managed_stock_tasks import ManagedStockTaskManager
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.layout import DataLayout
from ai_quant_assistant.storage.task_repository import OperationTaskRepository


class DispatcherService:
    def __init__(self, database: LocalDatabase, *, fail_attempts: int = 0) -> None:
        self.database = database
        self.tasks = OperationTaskRepository(database)
        self.fail_attempts = fail_attempts
        self.calls: list[str] = []
        self.called = Event()

    def run(self, task_id: str) -> dict[str, object]:
        self.calls.append(task_id)
        self.called.set()
        if self.fail_attempts:
            self.fail_attempts -= 1
            raise RuntimeError("download slot is temporarily busy")
        owner = f"fixture-owner-{len(self.calls)}"
        if self.tasks.start(task_id, owner_id=owner, message="fixture running"):
            self.tasks.succeed(task_id, owner_id=owner, message="fixture done")
        return self.tasks.get(task_id)


@pytest.fixture
def database(tmp_path) -> LocalDatabase:
    layout = DataLayout.from_root(tmp_path / "data")
    database = LocalDatabase(layout.root / "catalog.duckdb", layout)
    database.initialize()
    return database


def wait_until(predicate, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for dispatcher")


def manager(service, datasets, name) -> ManagedStockTaskManager:
    return ManagedStockTaskManager(service, datasets=datasets, worker_name=name)


def test_dispatchers_only_claim_their_configured_datasets(database) -> None:
    tasks = OperationTaskRepository(database)
    managed = tasks.create("sync", spec={"dataset": "managed_stock"})
    research = tasks.create("sync", spec={"dataset": "research_data_plan"})
    unknown = tasks.create("sync", spec={"dataset": "future_dataset"})
    managed_service = DispatcherService(database)
    research_service = DispatcherService(database)
    managed_manager = manager(
        managed_service,
        ("managed_stock", "managed_stock_gap_verification"),
        "managed-stock-test",
    )
    research_manager = manager(
        research_service,
        ("research_data_plan",),
        "research-data-test",
    )
    try:
        managed_manager.dispatch()
        research_manager.dispatch()
        wait_until(lambda: not managed_manager.inflight and not research_manager.inflight)
        assert managed_service.calls == [managed["task_id"]]
        assert research_service.calls == [research["task_id"]]
        assert tasks.get(managed["task_id"])["status"] == "succeeded"
        assert tasks.get(research["task_id"])["status"] == "succeeded"
        assert tasks.get(unknown["task_id"])["status"] == "queued"
    finally:
        managed_manager.shutdown()
        research_manager.shutdown()


def test_started_dispatcher_recovers_persisted_research_data_queue(database) -> None:
    tasks = OperationTaskRepository(database)
    queued = tasks.create("sync", spec={"dataset": "research_data_plan"})
    service = DispatcherService(database)
    dispatcher = manager(service, ("research_data_plan",), "research-data-restart-test")
    try:
        dispatcher.start()
        assert service.called.wait(3)
        wait_until(lambda: tasks.get(queued["task_id"])["status"] == "succeeded")
        assert service.calls == [queued["task_id"]]
    finally:
        dispatcher.shutdown()


def test_failed_attempt_remains_queued_and_can_be_dispatched_again(database) -> None:
    tasks = OperationTaskRepository(database)
    queued = tasks.create("sync", spec={"dataset": "research_data_plan"})
    service = DispatcherService(database, fail_attempts=1)
    dispatcher = manager(service, ("research_data_plan",), "research-data-retry-test")
    try:
        dispatcher.dispatch()
        wait_until(lambda: not dispatcher.inflight)
        assert tasks.get(queued["task_id"])["status"] == "queued"
        dispatcher.dispatch()
        wait_until(lambda: tasks.get(queued["task_id"])["status"] == "succeeded")
        assert service.calls == [queued["task_id"], queued["task_id"]]
    finally:
        dispatcher.shutdown()


def test_dispatcher_requires_explicit_dataset_scope(database) -> None:
    with pytest.raises(ValueError, match="at least one dataset"):
        manager(DispatcherService(database), (), "empty-test")


def test_unified_dispatcher_routes_multiple_datasets_in_one_scan_and_wakes_immediately(
    database, monkeypatch
) -> None:
    from ai_quant_assistant.api.task_dispatcher import UnifiedTaskDispatcher

    tasks = OperationTaskRepository(database)
    managed_service = DispatcherService(database)
    research_service = DispatcherService(database)
    managed_manager = manager(managed_service, ("managed_stock",), "managed-unified")
    research_manager = manager(research_service, ("research_data_plan",), "research-unified")

    dispatcher = UnifiedTaskDispatcher(
        database, idle_interval_seconds=30.0, retry_interval_seconds=0.1
    )
    dispatcher.register_dataset_manager(managed_manager)
    dispatcher.register_dataset_manager(research_manager)

    connect_calls = 0
    original_connect = database.connect

    def counting_connect(*args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return original_connect(*args, **kwargs)

    try:
        dispatcher.start()
        # Allow initial startup sweep to finish, then verify idle does not poll repeatedly.
        time.sleep(0.1)
        monkeypatch.setattr(database, "connect", counting_connect)
        time.sleep(0.25)
        assert connect_calls == 0

        # Restore original connect to enqueue two tasks across different managers.
        monkeypatch.setattr(database, "connect", original_connect)
        t1 = tasks.create("sync", spec={"dataset": "managed_stock"})
        t2 = tasks.create("sync", spec={"dataset": "research_data_plan"})

        # Notify should wake the single thread immediately (far sooner than 30s idle).
        started_at = time.monotonic()
        dispatcher.notify()
        wait_until(
            lambda: (
                tasks.get(t1["task_id"])["status"] == "succeeded"
                and tasks.get(t2["task_id"])["status"] == "succeeded"
            ),
            timeout=2.0,
        )
        assert time.monotonic() - started_at < 2.0
        assert managed_service.calls == [t1["task_id"]]
        assert research_service.calls == [t2["task_id"]]
    finally:
        dispatcher.shutdown()
        managed_manager.shutdown()
        research_manager.shutdown()


def test_unified_dispatcher_rejects_duplicate_dataset_registration(database) -> None:
    from ai_quant_assistant.api.task_dispatcher import UnifiedTaskDispatcher

    dispatcher = UnifiedTaskDispatcher(database)
    first = manager(DispatcherService(database), ("managed_stock",), "first")
    second = manager(DispatcherService(database), ("managed_stock",), "second")
    try:
        dispatcher.register_dataset_manager(first)
        with pytest.raises(ValueError, match="already registered"):
            dispatcher.register_dataset_manager(second)
    finally:
        dispatcher.shutdown()
        first.shutdown()
        second.shutdown()
