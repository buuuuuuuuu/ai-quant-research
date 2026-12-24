from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.cli import main
from ai_quant_assistant.config import Settings
from ai_quant_assistant.providers.gold_history import GoldSourceError
from ai_quant_assistant.providers.market_heat import FeedError
from ai_quant_assistant.storage.daily_schedule import (
    DailySyncConflictError,
    DailySyncScheduleService,
    compute_next_run_at,
)
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.layout import DataLayout
from ai_quant_assistant.storage.monitoring import OperationAuditRepository
from ai_quant_assistant.storage.schema import MIGRATIONS, SCHEMA_VERSION
from ai_quant_assistant.storage.task_repository import OperationTaskRepository

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _make_database(tmp_path: Path) -> LocalDatabase:
    return LocalDatabase(
        path=tmp_path / "data" / "catalog.duckdb",
        layout=DataLayout.from_root(tmp_path / "data"),
    )


def _seed_trading_calendar(database: LocalDatabase, open_days: list[date]) -> None:
    database.initialize()
    with database.connect() as connection:
        for index, day in enumerate(open_days, 1):
            connection.execute(
                """
                INSERT INTO trading_calendar (
                    exchange, trade_date, is_open, session_no, source, source_batch_id
                ) VALUES ('SSE', ?, TRUE, ?, 'test', 'batch-cal')
                ON CONFLICT (exchange, trade_date) DO UPDATE SET is_open = TRUE, session_no = EXCLUDED.session_no
                """,
                [day, index],
            )


def test_migration_v22_to_v23_creates_daily_sync_schedule_idempotently(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    database.layout.ensure()
    database.path.parent.mkdir(parents=True, exist_ok=True)
    with database.connect() as connection:
        connection.execute(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        for migration in MIGRATIONS:
            if migration.version >= 23:
                continue
            for statement in migration.statements:
                connection.execute(statement)
            if migration.handler is not None:
                migration.handler(connection)
            connection.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                [migration.version, migration.name],
            )

    first = database.initialize()
    second = database.initialize()
    assert first["schema_version"] == SCHEMA_VERSION == 23
    assert first["applied_migrations"] == [23]
    assert second["applied_migrations"] == []
    assert "daily_sync_schedule" in database.status()["relations"]


def test_compute_next_run_at_hand_verified_cases() -> None:
    # 2026-12-18 is Friday.
    before_slot = datetime(2026, 12, 18, 18, 29, 59, tzinfo=SHANGHAI)
    exact_slot = datetime(2026, 12, 18, 18, 30, 0, tzinfo=SHANGHAI)
    saturday_morning = datetime(2026, 12, 19, 9, 0, 0, tzinfo=SHANGHAI)

    # Same day before slot
    nxt = compute_next_run_at("18:30", "weekdays", after=before_slot)
    assert nxt == datetime(2026, 12, 18, 18, 30, 0, tzinfo=SHANGHAI).astimezone(UTC)

    # Friday at exact slot -> Monday 18:30 under weekdays
    nxt_weekday = compute_next_run_at("18:30", "weekdays", after=exact_slot)
    assert nxt_weekday == datetime(2026, 12, 21, 18, 30, 0, tzinfo=SHANGHAI).astimezone(UTC)

    # Saturday -> Monday under weekdays, Saturday under every_day
    assert compute_next_run_at("18:30", "weekdays", after=saturday_morning) == datetime(
        2026, 12, 21, 18, 30, 0, tzinfo=SHANGHAI
    ).astimezone(UTC)
    assert compute_next_run_at("18:30", "every_day", after=saturday_morning) == datetime(
        2026, 12, 19, 18, 30, 0, tzinfo=SHANGHAI
    ).astimezone(UTC)

    # Trading days skips holiday Monday 2026-12-21 and lands on Tuesday 2026-12-22
    open_days = [date(2026, 12, 18), date(2026, 12, 22)]

    def lookup(start_day: date) -> date | None:
        return next((d for d in open_days if d >= start_day), None)

    assert compute_next_run_at(
        "18:30", "trading_days", after=exact_slot, trading_days_lookup=lookup
    ) == datetime(2026, 12, 22, 18, 30, 0, tzinfo=SHANGHAI).astimezone(UTC)

    # Missing future trading day returns None (never guesses weekends)
    assert (
        compute_next_run_at(
            "18:30",
            "trading_days",
            after=datetime(2026, 12, 22, 19, 0, tzinfo=SHANGHAI),
            trading_days_lookup=lookup,
        )
        is None
    )


def test_read_only_get_does_not_initialize_database(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    service = DailySyncScheduleService(
        database=database,
        tasks=OperationTaskRepository(database),
    )
    payload = service.get()
    assert not database.path.exists()
    assert payload["enabled"] is False
    assert payload["run_time"] == "18:30"
    assert payload["timezone"] == "Asia/Shanghai"
    assert payload["cadence"] == "weekdays"
    assert payload["targets"] == ["incremental_sync"]
    assert payload["revision"] == 0


def test_update_validation_and_optimistic_revision_conflict(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    service = DailySyncScheduleService(
        database=database,
        tasks=OperationTaskRepository(database),
        audit=OperationAuditRepository(database),
    )
    now = datetime(2026, 12, 18, 10, 0, tzinfo=SHANGHAI)

    with pytest.raises(ValueError, match="确认"):
        service.update(
            enabled=True,
            run_time="18:30",
            cadence="weekdays",
            targets=["incremental_sync"],
            confirm=False,
            actor="admin",
            now=now,
        )

    with pytest.raises(ValueError, match="至少勾选"):
        service.update(
            enabled=True,
            run_time="18:30",
            cadence="weekdays",
            targets=[],
            confirm=True,
            actor="admin",
            now=now,
        )

    with pytest.raises(ValueError, match="格式无效"):
        service.update(
            enabled=True,
            run_time="25:99",
            cadence="weekdays",
            targets=["incremental_sync"],
            confirm=True,
            actor="admin",
            now=now,
        )

    saved = service.update(
        enabled=True,
        run_time="18:30",
        cadence="weekdays",
        targets=["gold_price", "incremental_sync", "gold_price"],
        confirm=True,
        actor="admin",
        expected_revision=0,
        now=now,
    )
    assert saved["enabled"] is True
    assert saved["targets"] == ["incremental_sync", "gold_price"]
    assert saved["revision"] == 1
    assert saved["next_run_shanghai"] == "2026-12-18 18:30"

    with pytest.raises(DailySyncConflictError):
        service.update(
            enabled=False,
            run_time="18:30",
            cadence="weekdays",
            targets=["incremental_sync"],
            confirm=True,
            actor="admin",
            expected_revision=0,
            now=now,
        )


def test_tick_triggers_once_within_grace_window_and_skips_stale_missed_slot(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    tasks = OperationTaskRepository(database)
    audit = OperationAuditRepository(database)
    service = DailySyncScheduleService(database=database, tasks=tasks, audit=audit)

    setup_time = datetime(2026, 12, 18, 10, 0, tzinfo=SHANGHAI)
    service.update(
        enabled=True,
        run_time="18:30",
        cadence="weekdays",
        targets=["incremental_sync", "gold_price"],
        confirm=True,
        actor="admin",
        now=setup_time,
    )

    # Not due yet
    assert service.tick(now=datetime(2026, 12, 18, 18, 29, tzinfo=SHANGHAI)) is None

    # Due within 15-minute grace window -> triggers once and advances to Monday
    triggered = service.tick(now=datetime(2026, 12, 18, 18, 32, tzinfo=SHANGHAI))
    assert triggered is not None
    assert triggered["action"] == "triggered"
    assert triggered["created"] is True
    assert triggered["slot_key"] == "daily-sync:2026-12-18:18:30"
    assert triggered["task"]["spec"]["dataset"] == "daily_scheduled_sync"

    # Second immediate tick must be idempotent (already advanced to Monday)
    assert service.tick(now=datetime(2026, 12, 18, 18, 33, tzinfo=SHANGHAI)) is None
    assert service.get()["next_run_shanghai"] == "2026-12-21 18:30"

    # Simulate server downtime across Monday 18:30 -> resumes Tuesday 10:00 AM
    skipped = service.tick(now=datetime(2026, 12, 22, 10, 0, tzinfo=SHANGHAI))
    assert skipped is not None
    assert skipped["action"] == "skipped"
    assert skipped["slot_key"] == "daily-sync:2026-12-21:18:30"
    state = service.get(now=datetime(2026, 12, 22, 10, 0, tzinfo=SHANGHAI))
    assert state["last_status"] == "skipped"
    assert "超过 15 分钟" in (state["last_error"] or "")
    assert state["next_run_shanghai"] == "2026-12-22 18:30"


def test_trading_days_warning_and_auto_recovery_when_calendar_synced(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    service = DailySyncScheduleService(
        database=database,
        tasks=OperationTaskRepository(database),
    )
    now = datetime(2026, 12, 18, 10, 0, tzinfo=SHANGHAI)
    saved = service.update(
        enabled=True,
        run_time="18:30",
        cadence="trading_days",
        targets=["incremental_sync"],
        confirm=True,
        actor="admin",
        now=now,
    )
    assert saved["next_run_at"] is None
    assert saved["calendar_warning"] is not None

    # After syncing calendar, tick() populates next_run_at automatically.
    _seed_trading_calendar(database, [date(2026, 12, 18), date(2026, 12, 21)])
    assert service.tick(now=now) is None
    refreshed = service.get(now=now)
    assert refreshed["next_run_shanghai"] == "2026-12-18 18:30"
    assert refreshed["calendar_warning"] is None


def test_multi_target_runner_executes_in_order_and_isolates_failures(tmp_path: Path) -> None:
    database = _make_database(tmp_path)
    tasks = OperationTaskRepository(database)
    audit = OperationAuditRepository(database)
    call_log: list[str] = []

    class FakeSyncService:
        def __init__(self, fail_lock: bool = False) -> None:
            self.fail_lock = fail_lock

        def run(self, *, as_of: date, force: bool = False) -> dict[str, Any]:
            call_log.append(f"incremental_sync:{as_of.isoformat()}")
            if self.fail_lock:
                raise RuntimeError("another synchronization, backup, or backtest is already running")
            return {"status": "succeeded", "task_id": "sub-sync-1"}

    class FakeHeatStore:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def refresh(self, report: Any) -> str:
            call_log.append("market_heat")
            report("采集测试快照")
            if self.fail:
                raise FeedError("非交易时段，暂不采集")
            return "2026-12-18"

    class FakeGoldHistory:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        def refresh(self) -> None:
            call_log.append("gold_price")
            if self.fail:
                raise GoldSourceError("上海黄金交易所暂不可用")

        def read(self) -> dict[str, Any]:
            return {"updated_at": "2026-12-18T10:30:00+00:00", "closes": {"2026-12-18": 620.5}}

    class FakeSecurityMasterService:
        def prepare(self, *, actor: str) -> tuple[dict[str, Any], bool]:
            call_log.append(f"security_master_prepare:{actor}")
            return {"task_id": "sub-sm-1", "status": "queued"}, True

        def run(self, task_id: str) -> dict[str, Any]:
            call_log.append(f"security_master_run:{task_id}")
            return {"task_id": task_id, "status": "succeeded", "message": "证券主数据更新完成"}

    # 1) All four succeed in canonical order
    service = DailySyncScheduleService(
        database=database,
        tasks=tasks,
        sync_service=FakeSyncService(),  # type: ignore[arg-type]
        heat_store=FakeHeatStore(),  # type: ignore[arg-type]
        gold_history=FakeGoldHistory(),  # type: ignore[arg-type]
        security_master_service=FakeSecurityMasterService(),  # type: ignore[arg-type]
        audit=audit,
    )
    now = datetime(2026, 12, 18, 18, 30, tzinfo=SHANGHAI)
    service.update(
        enabled=True,
        run_time="18:30",
        cadence="every_day",
        targets=["gold_price", "incremental_sync", "market_heat", "security_master"],
        confirm=True,
        actor="admin",
        now=datetime(2026, 12, 18, 10, 0, tzinfo=SHANGHAI),
    )
    triggered = service.tick(now=now)
    assert triggered is not None
    completed = service.run(triggered["task"]["task_id"])
    assert completed["status"] == "succeeded"
    assert completed["result"]["status"] == "succeeded"
    assert call_log == [
        "security_master_prepare:scheduler",
        "security_master_run:sub-sm-1",
        "incremental_sync:2026-12-18",
        "market_heat",
        "gold_price",
    ]
    assert service.get()["last_status"] == "succeeded"

    # 2) Partial failure: incremental_sync lock busy + market_heat FeedError, gold_price still succeeds
    call_log.clear()
    partial_service = DailySyncScheduleService(
        database=database,
        tasks=tasks,
        sync_service=FakeSyncService(fail_lock=True),  # type: ignore[arg-type]
        heat_store=FakeHeatStore(fail=True),  # type: ignore[arg-type]
        gold_history=FakeGoldHistory(fail=False),  # type: ignore[arg-type]
        security_master_service=FakeSecurityMasterService(),  # type: ignore[arg-type]
        audit=audit,
    )
    manual_task, _ = partial_service.request_manual_run(
        confirm=True, actor="admin", now=now, force=True
    )
    partial_done = partial_service.run(manual_task["task_id"])
    assert partial_done["status"] == "failed"
    assert partial_done["result"]["status"] == "partial"
    assert partial_done["result"]["stages"]["incremental_sync"]["status"] == "failed"
    assert "同步、备份或回测正在运行" in partial_done["result"]["stages"]["incremental_sync"]["error"]
    assert partial_done["result"]["stages"]["market_heat"]["status"] == "failed"
    assert partial_done["result"]["stages"]["gold_price"]["status"] == "succeeded"
    assert partial_done["result"]["stages"]["security_master"]["status"] == "succeeded"
    assert partial_service.get()["last_status"] == "partial"


def test_api_endpoints_and_system_page_integration(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        artifact_dir=tmp_path / "artifacts",
        cache_dir=tmp_path / "data" / "cache",
        duckdb_path=tmp_path / "data" / "catalog.duckdb",
    )
    app = create_app(settings)
    # Replace gold_history on the schedule service with a fast offline stub for run-now test
    refreshed: list[bool] = []
    app.state.daily_schedule_service.gold_history = SimpleNamespace(
        refresh=lambda: refreshed.append(True),
        read=lambda: {"updated_at": "2026-12-18T10:00:00+00:00", "closes": {"2026-12-18": 618.0}},
    )

    with TestClient(app) as client:
        # Read-only GET on fresh app returns default disabled state without writing a row
        initial = client.get("/api/v1/ops/schedule")
        assert initial.status_code == 200
        assert initial.json()["enabled"] is False
        assert initial.json()["revision"] == 0

        # System page contains daily schedule controls
        page = client.get("/system")
        assert page.status_code == 200
        assert 'id="daily-schedule-panel"' in page.text
        assert 'id="schedule-run-time"' in page.text

        # Unconfirmed PUT fails with 422
        rejected = client.put(
            "/api/v1/ops/schedule",
            json={
                "enabled": True,
                "run_time": "19:15",
                "cadence": "weekdays",
                "targets": ["gold_price"],
                "confirm": False,
            },
        )
        assert rejected.status_code == 422

        # Confirmed PUT saves schedule
        saved = client.put(
            "/api/v1/ops/schedule",
            json={
                "enabled": True,
                "run_time": "19:15",
                "cadence": "every_day",
                "targets": ["gold_price"],
                "confirm": True,
                "expected_revision": 0,
            },
        )
        assert saved.status_code == 200
        body = saved.json()
        assert body["enabled"] is True
        assert body["run_time"] == "19:15"
        assert body["targets"] == ["gold_price"]
        assert body["revision"] == 1

        # POST /api/v1/ops/schedule is also accepted (used by the web UI)
        post_saved = client.post(
            "/api/v1/ops/schedule",
            json={
                "enabled": True,
                "run_time": "19:30",
                "cadence": "every_day",
                "targets": ["gold_price"],
                "confirm": True,
                "expected_revision": 1,
            },
        )
        assert post_saved.status_code == 200
        assert post_saved.json()["run_time"] == "19:30"
        assert post_saved.json()["revision"] == 2

        # Stale expected_revision returns 409
        conflict = client.put(
            "/api/v1/ops/schedule",
            json={
                "enabled": False,
                "run_time": "19:30",
                "cadence": "every_day",
                "targets": ["gold_price"],
                "confirm": True,
                "expected_revision": 0,
            },
        )
        assert conflict.status_code == 409

        # /api/v1/ops/status embeds schedule summary
        ops_status = client.get("/api/v1/ops/status")
        assert ops_status.status_code == 200
        assert ops_status.json()["schedule"]["run_time"] == "19:30"

        # Manual run-now executes offline stub via background scheduler
        unconfirmed_run = client.post("/api/v1/ops/schedule/run-now", json={"confirm": False})
        assert unconfirmed_run.status_code == 422

        run_resp = client.post("/api/v1/ops/schedule/run-now", json={"confirm": True})
        assert run_resp.status_code == 202
        task_id = run_resp.json()["task_id"]

        deadline = time.monotonic() + 10
        task_state: dict[str, Any] = {}
        while time.monotonic() < deadline:
            task_state = client.get(f"/api/v1/ops/tasks/{task_id}").json()
            if task_state["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.1)
        assert task_state["status"] == "succeeded"
        assert refreshed == [True]


def test_cli_schedule_show_and_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys

    data_dir = tmp_path / "data"
    duckdb_path = data_dir / "catalog.duckdb"

    monkeypatch.setattr(
        sys,
        "argv",
        ["ai-quant", "ops", "schedule-show", "--data-dir", str(data_dir), "--duckdb-path", str(duckdb_path)],
    )
    main()
    initial = json.loads(capsys.readouterr().out)
    assert initial["enabled"] is False
    assert not duckdb_path.exists()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ai-quant",
            "ops",
            "schedule-set",
            "--enabled",
            "--time",
            "20:00",
            "--targets",
            "incremental_sync",
            "gold_price",
            "--data-dir",
            str(data_dir),
            "--duckdb-path",
            str(duckdb_path),
        ],
    )
    with pytest.raises(SystemExit):
        main()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ai-quant",
            "ops",
            "schedule-set",
            "--enabled",
            "--time",
            "20:00",
            "--cadence",
            "every_day",
            "--targets",
            "incremental_sync",
            "gold_price",
            "--confirm",
            "--data-dir",
            str(data_dir),
            "--duckdb-path",
            str(duckdb_path),
        ],
    )
    main()
    updated = json.loads(capsys.readouterr().out)
    assert updated["enabled"] is True
    assert updated["run_time"] == "20:00"
    assert updated["cadence"] == "every_day"
    assert updated["targets"] == ["incremental_sync", "gold_price"]


def test_daily_schedule_reports_partial_when_heat_archive_fails(tmp_path: Path) -> None:
    """MARKET-HEAT-10A P1-7: archive write failure/partial must NOT be reported as succeeded."""
    from datetime import date

    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.layout import DataLayout

    data_dir = tmp_path / "data"
    db = LocalDatabase(path=data_dir / "catalog.duckdb", layout=DataLayout.from_root(data_dir))
    db.initialize()

    class _FakeHeatStore:
        def __init__(self, arch_status: str, error: str | None = None):
            self.last_archive_result = {
                "date": "2026-12-23",
                "status": arch_status,
                "version": None if arch_status == "failed" else "v1",
                "error": error,
                "missing_fields": ["炸板池"] if arch_status == "partial" else [],
                "conflict_count": 0,
            }

        def refresh(self, report):
            return "2026-12-23"

        def collect_opinion(self, day, kind, report):
            return {"status": "ready", "error": None}

    svc_fail = DailySyncScheduleService(
        database=db,
        tasks=OperationTaskRepository(db),
        heat_store=_FakeHeatStore("failed", "disk full"),
    )
    res_fail = svc_fail._run_target(
        "market_heat", as_of=date(2026, 12, 23), actor="scheduler", report=lambda _m: None
    )
    assert res_fail["status"] == "partial"
    assert res_fail["archive_status"] == "failed"
    assert "disk full" in res_fail["error"]

    svc_partial = DailySyncScheduleService(
        database=db,
        tasks=OperationTaskRepository(db),
        heat_store=_FakeHeatStore("partial"),
    )
    res_partial = svc_partial._run_target(
        "market_heat", as_of=date(2026, 12, 23), actor="scheduler", report=lambda _m: None
    )
    assert res_partial["status"] == "partial"
    assert "炸板池" in res_partial["error"]

    # Review #4: Single-target partial run MUST aggregate overall_status='partial' and audit outcome='warning'!
    audits = OperationAuditRepository(db)
    svc_run = DailySyncScheduleService(
        database=db,
        tasks=OperationTaskRepository(db),
        audit=audits,
        heat_store=_FakeHeatStore("failed", "archive io error"),
    )
    svc_run.update(
        enabled=True,
        run_time="15:30",
        cadence="every_day",
        targets=["market_heat"],
        confirm=True,
        expected_revision=0,
    )
    task, _ = svc_run.request_manual_run(confirm=True, actor="admin")
    final_task = svc_run.run(task["task_id"])
    assert final_task["result"]["status"] == "partial"
    assert final_task["result"]["partial_targets"] == ["market_heat"]
    assert svc_run.get()["last_status"] == "partial"
    comp_audits = [
        a for a in audits.list(limit=20) if a["action"] == "daily_schedule_completed"
    ]
    assert comp_audits and comp_audits[0]["outcome"] == "warning"


def test_monitoring_quality_reports_exact_failed_partition_total_beyond_limit_50(tmp_path: Path) -> None:
    """Review #5: quality() returns true failed_partition_total and truncation flag alongside LIMIT 50 list."""
    from test_web_workbench import _settings

    from ai_quant_assistant.storage.monitoring import OperationAlertRepository, PlatformMonitor

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        for i in range(55):
            conn.execute(
                """INSERT INTO sync_partition
                   (batch_id, partition_key, security_id, adjustment, start_date, end_date, status, attempts, row_count, error)
                   VALUES ('b-1', ?, 'SSE.600000', 'qfq', DATE '2020-01-01', DATE '2020-12-31', 'failed', 1, 0, 'err')""",
                [f"p-{i}"],
            )
    q = PlatformMonitor(
        db, settings, OperationAlertRepository(db), OperationAuditRepository(db)
    ).quality()
    assert q["failed_partition_total"] == 55
    assert len(q["failed_partitions"]) == 50
    assert q["failed_partitions_truncated"] is True
    assert q["failed_partition_counts"]["daily_bar"] == 55


